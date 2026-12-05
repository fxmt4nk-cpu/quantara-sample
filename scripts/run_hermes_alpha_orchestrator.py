#!/usr/bin/env python3
"""Hermes Cognitive Alpha Orchestrator (ADR-10, ADR-11, ADR-13, ADR-15, ADR-18, ADR-23).

Acts as the Principal Cognitive Brain:
1. Ingests Macro News Calendar & ECN spread normalization state.
2. Queries persistent Strategy Knowledge Base for past trials and learned rules.
3. Uses deep reasoning LLMs to formulate conditioned strategy hypotheses.
4. Commands the deterministic Alpha Factory engine to execute 5-gate adversarial tests.
5. Diagnoses mathematical failure causes, distills permanent rules, and learns iteratively.
6. Formally enrolls passing Champions into live/paper execution.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import contextvars
import json
import logging
import os
import re
import signal
import sys
import time
import urllib.request
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any
from uuid import uuid4

import requests
from dotenv import load_dotenv

if os.environ.get("QUANTARA_ENV") != "test" and "quantara_test" not in os.environ.get("QUANTARA_DATABASE_URL", ""):
    res_env = Path.home() / ".config" / "quantara" / "research.env"
    if res_env.exists():
        load_dotenv(res_env, override=False)
    load_dotenv(".env.research", override=False)
    load_dotenv(".env", override=False)

from quantara.analytics.token_tracker import record_token_usage
from quantara.control.discord_bridge import get_discord_bridge
from quantara.control.discord_transport import get_discord_transport
from quantara.factory.funnel import FactoryFunnelTracker, FunnelStatus
from quantara.factory.heartbeat import FactoryHeartbeat
from quantara.factory.hermes_context import (
    build_hermes_live_context,
    format_hermes_prompt_context,
)
from quantara.factory.knowledge_base import StrategyKnowledgeBase
from quantara.factory.macro_engine import MacroNewsEngine
from quantara.factory.prometheus import _validate_symbol_allowed
from quantara.factory.tool_bridge import AlphaFactoryToolBridge
from quantara.strategies.spec import suggest_closest_operands, valid_operand_names

CURRENT_SPRINT_ID: contextvars.ContextVar[str] = contextvars.ContextVar("current_sprint_id", default="idle")


class SprintLogFilter(logging.Filter):
    """Injects current sprint identifier into every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.sprint_tag = f"sprint_id={CURRENT_SPRINT_ID.get()}"
        return True


def setup_orchestrator_logging(log_file: str = "log/hermes_alpha_orchestrator.log") -> None:
    """Configures unified logging to both stdout and rotating log file with sprint tags."""
    os.makedirs(os.path.dirname(log_file), exist_ok=True)
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] [%(sprint_tag)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    sprint_filter = SprintLogFilter()

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    root_logger.handlers.clear()

    # Console / stdout handler
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    stream_handler.addFilter(sprint_filter)
    root_logger.addHandler(stream_handler)

    # Rotating file handler
    file_handler = RotatingFileHandler(log_file, maxBytes=50_000_000, backupCount=5, encoding="utf-8")
    file_handler.setFormatter(formatter)
    file_handler.addFilter(sprint_filter)
    root_logger.addHandler(file_handler)


setup_orchestrator_logging()
logger = logging.getLogger("hermes.alpha.orchestrator")

RUNNING = True


def _handle_signal(signum: int, frame: object) -> None:
    global RUNNING
    sig_name = signal.Signals(signum).name
    logger.info("Received %s signal. Halting Hermes Alpha Orchestrator cleanly...", sig_name)
    RUNNING = False


class HermesAlphaOrchestrator:
    """The Principal Cognitive Brain commanding the Quantara Alpha Factory Lab."""

    def __init__(
        self,
        llm_base_url: str | None = None,
        llm_api_key: str | None = None,
        llm_model: str = "alpha",
    ) -> None:
        self.base_url = llm_base_url or os.getenv("LLM_BASE_URL", "http://127.0.0.1:20128/v1")
        self.api_key = llm_api_key or os.getenv("LLM_API_KEY", "")
        self.model = llm_model
        self.tool_bridge = AlphaFactoryToolBridge()
        self.kb = StrategyKnowledgeBase()
        self.funnel = FactoryFunnelTracker()
        self.heartbeat = FactoryHeartbeat()
        self.macro = MacroNewsEngine()
        self.discord = get_discord_transport()
        self.bridge = get_discord_bridge()
        from quantara.factory.learning import RuleProvenanceEngine
        from quantara.factory.watchdog import FactoryReliabilityWatchdog, HourlyDigestBuffer
        self.watchdog = FactoryReliabilityWatchdog(heartbeat=self.heartbeat)
        self.digest_buffer = HourlyDigestBuffer()
        self.rule_engine = RuleProvenanceEngine(persistence_path="data/provenance_rules.json")
        try:
            rule_counts = self.rule_engine.audit_and_tag_existing_rules()
            logger.info("Audited rules hygiene on startup: %d expressible, %d advisory", rule_counts.get("expressible", 0), rule_counts.get("advisory", 0))
        except Exception as e:
            logger.warning("Failed auditing rules on startup: %s", e)
        self._last_blocker_context: str | None = None

    def _send_telegram(self, text: str) -> None:
        """Send formatted HTML telemetry to Telegram Founder chat and Alerts channel."""
        strat_token = os.getenv("TELEGRAM_STRATEGY_BOT_TOKEN")
        admin_token = os.getenv("TELEGRAM_ADMIN_BOT_TOKEN")
        founder_id = os.getenv("TELEGRAM_FOUNDER_CHAT_ID")
        alerts_channel = os.getenv("TELEGRAM_ALERTS_CHANNEL_ID")

        if not (strat_token or admin_token):
            logger.debug("Telegram bot tokens unset, skipping telegram dispatch")
            return

        # 1. Send to Founder via StrategyBot (@quantara2_bot)
        if strat_token and founder_id:
            try:
                url = f"https://api.telegram.org/bot{strat_token}/sendMessage"
                payload = {"chat_id": founder_id, "text": text[:3900], "parse_mode": "HTML"}
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=5):
                    pass
            except Exception as e:
                logger.debug("Failed sending Telegram to founder: %s", e)

        # 2. Send to Alerts/Logs Channel via AdminBot (@quantara0_bot) with channel permissions
        target_token = admin_token or strat_token
        if target_token and alerts_channel:
            try:
                url = f"https://api.telegram.org/bot{target_token}/sendMessage"
                payload = {"chat_id": alerts_channel, "text": text[:3900], "parse_mode": "HTML"}
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=5):
                    pass
            except Exception as e:
                logger.debug("Failed sending Telegram to channel: %s", e)

    def _call_llm(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 1500,
        json_mode: bool = False,
    ) -> str:
        """Execute chat completion with reasoning model."""
        base = self.base_url or "http://127.0.0.1:20128/v1"
        url = f"{base.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "max_tokens": max_tokens,
            "temperature": 0.2,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        try:
            t0 = time.time()
            resp = requests.post(url, headers=headers, json=payload, timeout=90)  # type: ignore[arg-type]
            if resp.status_code == 400 and json_mode:
                # Fallback if server/endpoint rejects response_format
                payload.pop("response_format", None)
                resp = requests.post(url, headers=headers, json=payload, timeout=90)  # type: ignore[arg-type]
            latency = int((time.time() - t0) * 1000)
            if resp.status_code != 200:
                logger.warning("LLM API returned %d: %s", resp.status_code, resp.text[:200])
                return ""
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
            usage = data.get("usage", {})
            prompt_tok = usage.get("prompt_tokens", 500)
            comp_tok = usage.get("completion_tokens", 250)

            # Record token usage in database
            with contextlib.suppress(Exception):
                record_token_usage(
                    component="hermes_alpha_brain",
                    model=self.model,
                    prompt_tokens=prompt_tok,
                    completion_tokens=comp_tok,
                    latency_ms=latency,
                )
            self.watchdog.record_llm_call(bool(content))
            return str(content) if content else ""
        except Exception as e:
            self.watchdog.record_llm_call(False)
            logger.error("LLM call failed: %s", e)
            return ""

    def execute_research_sprint(
        self,
        symbol: str = "EUR/USD",
        sprint_idx: int = 1,
        timeframe: str | None = None,
        theme: str | None = None,
        fast_mode: bool = True,
        candle_count: int | None = None,
    ) -> dict[str, Any]:
        """Execute a complete cognitive research sprint for an instrument."""
        _validate_symbol_allowed(symbol)
        CURRENT_SPRINT_ID.set(f"#{sprint_idx}")
        self.heartbeat.sprint_started(
            sprint_id=sprint_idx,
            symbol=symbol,
            timeframe=timeframe or "M15",
            theme=theme or "INITIALIZING",
        )

        logger.info("==================================================================")
        logger.info("🧠 HERMES RESEARCH SPRINT #%d: %s (Theme: %s)", sprint_idx, symbol, theme or "DYNAMIC")
        logger.info("==================================================================")

        try:
            return self._execute_sprint_internal(
                symbol=symbol,
                sprint_idx=sprint_idx,
                timeframe=timeframe,
                theme=theme,
                fast_mode=fast_mode,
                candle_count=candle_count,
            )
        except Exception as e:
            self.heartbeat.record_error(str(e), sprint_id=sprint_idx)
            raise

    def _execute_sprint_internal(
        self,
        symbol: str,
        sprint_idx: int,
        timeframe: str | None,
        theme: str | None,
        fast_mode: bool,
        candle_count: int | None,
    ) -> dict[str, Any]:

        # 1. Macro Calendar Context & Spread Gate
        macro_intel = self.tool_bridge.get_macro_intel(symbol=symbol)
        spread_ok = macro_intel["spread_normalization_gate"]["passed"]
        logger.info(
            "Macro Intel: %d upcoming events | Spread Gate: %s",
            macro_intel["upcoming_events_count"],
            "PASS" if spread_ok else "BLOWN OUT",
        )

        # 2. Knowledge Base Query (Memory Retrieval) & Phase 7 A/B Control Check
        from quantara.factory.learning import RuleProvenanceEngine, tag_rule_expressibility

        is_control_sprint = RuleProvenanceEngine.is_control_sprint(sprint_idx, control_fraction=0.20)
        kb_data = self.tool_bridge.query_knowledge(symbol=symbol, limit=4)
        past_trials = kb_data.get("trials", [])
        if is_control_sprint:
            learned_rules = []
            logger.info("🔬 [sprint_id=#%d] Assigned to A/B Control Group: rules injection suppressed.", sprint_idx)
        else:
            supported_rules = self.rule_engine.get_injected_rules(symbol, theme or "ALL", is_control=False)
            if not supported_rules and theme:
                supported_rules = self.rule_engine.get_injected_rules(symbol, "ALL", is_control=False)
            if supported_rules:
                learned_rules = supported_rules
            else:
                learned_rules = [
                    r for r in kb_data.get("learned_rules", [])
                    if tag_rule_expressibility(r) == "expressible"
                ]

        logger.info(
            "Retrieved Memory: %d past trials | %d distilled institutional rules (A/B Control: %s)",
            len(past_trials),
            len(learned_rules),
            is_control_sprint,
        )

        # 3. AI Cognitive Reasoning: Formulate High-Conviction Hypothesis
        from quantara.factory.hypothesis_schema import (
            StructuredHypothesis,
            create_fallback_structured_hypothesis,
            validate_structured_hypothesis,
        )

        valid_operands_compact = ", ".join(valid_operand_names())

        structured_system_prompt = (
            "You are Hermes, the Principal Quant Researcher for Quantara Alpha Factory.\n"
            "Your task is to select an optimal regime theme and formulate an institutional trading hypothesis.\n"
            "You must review past trial failures and strictly adhere to distilled rules so you never repeat past mistakes.\n"
            "Output valid JSON only matching the strict schema:\n"
            "{\n"
            '  "theme": "ASIAN_RANGE_MEAN_REVERSION" | "LONDON_OPEN_LIQUIDITY_SWEEP" | "TREND_PULLBACK" | "VOLATILITY_EXPANSION" | "MTF_TREND_CONTINUATION" | "CARRY_VOL_REGIME" | "SWEEP_BREAK" | "ASIAN_LIMIT_FADE",\n'
            '  "timeframe": "M5" | "M15" | "H1",\n'
            '  "title": "<concise institutional title>",\n'
            '  "rationale": "<economic edge explanation>",\n'
            '  "entry_trigger": {"feature": "<feature_name>", "operator": "<op>", "threshold": <num_or_feature>, "lag": 0},\n'
            '  "filters": [{"feature": "<feature_name>", "operator": "<op>", "threshold": <num_or_feature>, "lag": 0}],\n'
            '  "exit_rule": {"feature": "<feature_name>", "operator": "<op>", "threshold": <num_or_feature>, "lag": 0},\n'
            '  "session": "global_24_7" | "london_open" | "asian_session",\n'
            '  "risk_percent": 1.0,\n'
            '  "parameters": {"fast_period": 9, "slow_period": 21, "atr_multiplier": 1.5},\n'
            '  "parameter_bounds": [{"name": "fast_period", "min_val": 5, "max_val": 20, "default": 9, "step": 1}]\n'
            "}\n"
            "Allowed Condition Operators: 'cross_above', 'cross_below', 'gt', 'gte', 'lt', 'lte', 'eq', 'neq', 'then'.\n"
            "FORBIDDEN OPERATORS: Never use 'and' or 'or' as condition operators. Filters are a list of condition objects.\n"
            "STRICT COMPLEXITY LIMIT: Maximum 2 filters permitted. Any hypothesis with more than 2 filters will be rejected.\n"
            "Allowed Feature Families: ema, atr, atr_percentile_rank, rsi, donchian, bollinger, fvg, liquidity_sweep, kill_zone, order_block, mtf_bias, asian_range_fade, sweep_break, carry_vol_skew, close, open, high, low, volume.\n"
            "Supported Feature Subfields: asian_high, asian_low, asian_mid (or mid), buy_l1, buy_l2, sell_l1, sell_l2, donchian_high, donchian_low, donchian_middle, bollinger_upper, bollinger_lower, bollinger_middle, ob_high, ob_low, sweep_high, sweep_low.\n"
            "Supported Dual-Period & Parameterized Indicators: ema_fast, ema_slow, atr_fast, atr_slow, sma_fast, sma_slow, rsi_fast, rsi_slow, atr_14, ema_20, ema_50, sma_50, sma_200, rsi_14.\n\n"
            "CRITICAL THRESHOLD & OPERAND GRAMMAR:\n"
            "1. Threshold must be a single clean operand: a numeric literal (e.g. 1.5, 50, 0.0020, 1, -1, 0), a defined parameter name (e.g. 'atr_multiplier'), or a registered indicator series (e.g. 'ema_slow', 'atr_slow', 'donchian_low', 'asian_mid').\n"
            "2. For volatility expansion, compare against 'atr_slow': e.g. {'feature': 'atr', 'operator': 'gt', 'threshold': 'atr_slow'} with fast_period and slow_period in parameters.\n"
            "3. For rolling percentile rank (e.g. ATR above 75th percentile), use 'atr_percentile_rank': e.g. {'feature': 'atr_percentile_rank', 'operator': 'gt', 'threshold': 75} with parameters {'atr_period': 14, 'atr_rank_window': 100}.\n"
            "4. FORBIDDEN: NEVER invent non-existent pseudo-series like 'atr_75th_percentile', 'atr_75p', 'atr_20_pct75', 'aligned', 'confirmed'. NEVER put operators or expressions into the threshold string (e.g. 'ema_fast_gt_ema_slow').\n\n"
            f"EXHAUSTIVE COMPILER OPERAND VOCABULARY (Must choose operands/thresholds from this list or numeric constants):\n"
            f"{valid_operands_compact}\n\n"
            "PROVEN INSTITUTIONAL REFERENCE EXAMPLES:\n"
            "Example 1 (London Sweep / NY Silverbullet style):\n"
            "{\n"
            '  "theme": "LONDON_OPEN_LIQUIDITY_SWEEP",\n'
            '  "timeframe": "M15",\n'
            '  "title": "Institutional London Sweep Momentum",\n'
            '  "rationale": "Exploits liquidity runs and trend continuation around London open session.",\n'
            '  "entry_trigger": {"feature": "close", "operator": "cross_above", "threshold": "ema_fast"},\n'
            '  "filters": [{"feature": "ema_fast", "operator": "gt", "threshold": "ema_slow"}],\n'
            '  "exit_rule": {"feature": "close", "operator": "cross_below", "threshold": "ema_slow"},\n'
            '  "session": "london_open",\n'
            '  "risk_percent": 1.0,\n'
            '  "parameters": {"fast_period": 9, "slow_period": 21, "ema_fast_period": 9, "ema_slow_period": 21, "time_stop_bars": 30},\n'
            '  "parameter_bounds": [{"name": "fast_period", "min_val": 5, "max_val": 20, "default": 9, "step": 1}]\n'
            "}\n"
            "Example 2 (Asian Range Limit Fade / ARLF style):\n"
            "{\n"
            '  "theme": "ASIAN_LIMIT_FADE",\n'
            '  "timeframe": "M15",\n'
            '  "title": "Asian Range Boundary Limit Fade",\n'
            '  "rationale": "Fades Asian range boundary sweeps with mean reversion to the session midline.",\n'
            '  "entry_trigger": {"feature": "close", "operator": "cross_above", "threshold": "asian_low"},\n'
            '  "filters": [{"feature": "rsi", "operator": "lt", "threshold": 50}],\n'
            '  "exit_rule": {"feature": "close", "operator": "cross_above", "threshold": "asian_mid"},\n'
            '  "session": "asian_session",\n'
            '  "risk_percent": 1.0,\n'
            '  "parameters": {"rsi_period": 14, "time_stop_bars": 30},\n'
            '  "parameter_bounds": [{"name": "rsi_period", "min_val": 7, "max_val": 25, "default": 14, "step": 1}]\n'
            "}\n"
            "Example 3 (Sweep Breakout Continuation):\n"
            "{\n"
            '  "theme": "SWEEP_BREAK",\n'
            '  "timeframe": "M15",\n'
            '  "title": "Internal Sweep Breakout Continuation",\n'
            '  "rationale": "Enters dynamic momentum continuation following an internal structure liquidity sweep.",\n'
            '  "entry_trigger": {"feature": "close", "operator": "cross_above", "threshold": "ema_fast"},\n'
            '  "filters": [{"feature": "rsi", "operator": "gt", "threshold": 48}],\n'
            '  "exit_rule": {"feature": "close", "operator": "cross_below", "threshold": "ema_slow"},\n'
            '  "session": "global_24_7",\n'
            '  "risk_percent": 1.0,\n'
            '  "parameters": {"fast_period": 9, "slow_period": 21, "ema_fast_period": 9, "ema_slow_period": 21, "rsi_period": 14, "time_stop_bars": 30},\n'
            '  "parameter_bounds": [{"name": "fast_period", "min_val": 5, "max_val": 15, "default": 9, "step": 1}]\n'
            "}"
        )

        user_prompt = (
            f"Instrument: {symbol}\n"
            f"Current Macro Events: {json.dumps(macro_intel['upcoming_events'][:2])}\n"
            f"Distilled Rules for {symbol}:\n"
            + "\n".join(f"- {r}" for r in learned_rules[:6])
            + f"\nRecent Trials on {symbol}:\n"
            + json.dumps(
                [
                    {
                        "strategy_id": t["strategy_id"],
                        "regime": t["regime_type"],
                        "verdict": t["gate_verdict"],
                        "reasons": t["reason_codes"],
                    }
                    for t in past_trials[:3]
                ],
                indent=2,
            )
            + "\nSelect the best theme from: ["
            + "'ASIAN_RANGE_MEAN_REVERSION', 'LONDON_OPEN_LIQUIDITY_SWEEP', 'TREND_PULLBACK', "
            + "'VOLATILITY_EXPANSION', 'MTF_TREND_CONTINUATION', 'CARRY_VOL_REGIME', 'SWEEP_BREAK', 'ASIAN_LIMIT_FADE']."
            + "\nOptimal Timeframes: 'M5' (Sweeps/Breakouts), 'M15' (Mean-Reversion/Order Blocks), 'H1' (Trend/Carry)."
        )
        if self._last_blocker_context:
            user_prompt += f"\nCRITICAL: Previous trial was blocked by: {self._last_blocker_context}. Avoid this specific issue."
        try:
            live_ctx = build_hermes_live_context(self.kb.engine)
            user_prompt += "\n" + format_hermes_prompt_context(live_ctx) + "\n"
        except Exception as exc:
            logger.debug("Hermes live context skipped: %s", exc)
        if theme:
            user_prompt += f"\nTarget Theme selected by Research Allocator: '{theme}'. Align hypothesis with this theme.\n"
        # Rotate structural/parameter exploration seed so LLM avoids repeating identical 9/21/1.5 defaults
        _seed_presets = [
            (7, 21, 14, "1.5"),
            (8, 26, 10, "1.8"),
            (10, 34, 14, "2.0"),
            (12, 30, 18, "1.4"),
            (6, 18, 12, "1.6"),
        ]
        _fp, _sp, _rp, _am = _seed_presets[sprint_idx % len(_seed_presets)]
        user_prompt += (
            f"\nExploration Parameter Seed (vary beyond past trials): "
            f"consider fast_period={_fp}, slow_period={_sp}, rsi_period={_rp}, atr_multiplier={_am}, or distinct entry/filter thresholds.\n"
        )

        structured_hypo: StructuredHypothesis | None = None
        current_user_prompt = user_prompt
        last_validation_error: str | None = None
        last_bad_operand: str | None = None
        last_was_truncated: bool = False
        max_attempts = 3
        attempts_made = 0
        llm_ok = False

        for attempt in range(max_attempts):
            attempts_made += 1
            llm_response = self._call_llm(structured_system_prompt, current_user_prompt, max_tokens=2048, json_mode=True)
            cleaned = llm_response.strip()
            if cleaned.startswith("```"):
                cleaned = cleaned.split("\n", 1)[1]
            if cleaned.endswith("```"):
                cleaned = cleaned.rsplit("\n", 1)[0]
            parsed = None
            try:
                parsed = json.loads(cleaned)
            except Exception as e:
                is_truncated = "unterminated string" in str(e).lower()
                last_validation_error = f"JSON parse error: {e}"
                last_was_truncated = is_truncated
                logger.warning(
                    "[sprint_id=#%d] Hypothesis JSON parse error (attempt %d/%d): %s",
                    sprint_idx,
                    attempt + 1,
                    max_attempts,
                    last_validation_error,
                )
                if is_truncated:
                    logger.warning("[sprint_id=#%d] LLM output truncated (Unterminated string). Requesting minified repair retry.", sprint_idx)
                    repair_prompt = (
                        f"Your previous JSON response was cut off / truncated with error: {e}.\n"
                        f"Please return minified JSON only conforming strictly to the schema for {symbol}, with NO explanations, markdown formatting, or extra whitespace:"
                    )
                    repair_resp = self._call_llm(structured_system_prompt, repair_prompt, max_tokens=2048, json_mode=True)
                    r_cleaned = repair_resp.strip()
                    if r_cleaned.startswith("```"):
                        r_cleaned = r_cleaned.split("\n", 1)[1]
                    if r_cleaned.endswith("```"):
                        r_cleaned = r_cleaned.rsplit("\n", 1)[0]
                    try:
                        parsed = json.loads(r_cleaned)
                        last_validation_error = None
                    except Exception as rep_err:
                        parsed = None
                        last_validation_error = f"JSON repair failed: {rep_err}"

            if parsed is not None:
                if isinstance(parsed, dict) and isinstance(parsed.get("filters"), list) and len(parsed["filters"]) > 2:
                    logger.warning(
                        "[sprint_id=#%d] LLM generated %d filters (>2 limit). Auto-truncating to first 2 filters.",
                        sprint_idx,
                        len(parsed["filters"]),
                    )
                    parsed["filters"] = parsed["filters"][:2]
                is_valid, err_msg, hypo = validate_structured_hypothesis(parsed)
                if is_valid and hypo is not None:
                    try:
                        from quantara.factory.hypothesis_schema import (
                            compile_structured_hypothesis_to_spec,
                        )
                        compiled_candidate = compile_structured_hypothesis_to_spec(
                            hypo,
                            symbol=symbol,
                            timeframe=timeframe or "M15",
                            validate=True,
                        )
                        if attempt < max_attempts - 1 and self.tool_bridge.is_duplicate_spec(compiled_candidate):
                            last_validation_error = (
                                "Duplicate strategy spec (identical structure_hash and params_hash already evaluated recently). "
                                "Vary indicator periods, thresholds, or entry/filter structure."
                            )
                            logger.info(
                                "[sprint_id=#%d] Duplicate LLM candidate rejected on attempt %d/%d; requesting diverse variation.",
                                sprint_idx,
                                attempt + 1,
                                max_attempts,
                            )
                        else:
                            structured_hypo = hypo
                            structured_hypo.validation_retries = attempt
                            llm_ok = True
                            logger.info(
                                "[sprint_id=#%d] LLM structured hypothesis validated and compiled cleanly on attempt %d.",
                                sprint_idx,
                                attempt + 1,
                            )
                            break
                    except Exception as compile_exc:
                        last_validation_error = f"Strategy compilation error: {compile_exc}"
                        bad_op_match = re.search(r"(?:Threshold operand|Feature) '([^']+)'", str(compile_exc))
                        if bad_op_match:
                            last_bad_operand = bad_op_match.group(1)
                        logger.warning(
                            "[sprint_id=#%d] Hypothesis compilation error (attempt %d/%d): %s",
                            sprint_idx,
                            attempt + 1,
                            max_attempts,
                            last_validation_error,
                        )
                else:
                    last_validation_error = err_msg or "Schema validation failed"
                    logger.warning("[sprint_id=#%d] Hypothesis validation error (attempt %d/%d): %s", sprint_idx, attempt + 1, max_attempts, last_validation_error)

            if attempt < max_attempts - 1:
                retry_sugg = ""
                if last_bad_operand:
                    suggs = suggest_closest_operands(last_bad_operand)
                    if suggs:
                        retry_sugg = f"\nUnresolvable operand '{last_bad_operand}'. Did you mean one of: {', '.join(suggs)}?"
                current_user_prompt = (
                    f"Your previous hypothesis JSON had the following validation error:\n{last_validation_error}{retry_sugg}\n"
                    f"Valid compiler operands include: {valid_operands_compact}\n"
                    f"Please correct the error and output valid JSON conforming exactly to the schema for {symbol}:"
                )

        if structured_hypo is None:
            # Fallback to institutional template using requested theme or compatible theme
            if theme:
                fallback_theme = theme
            else:
                from quantara.factory.bandit import get_compatible_themes_for_symbol
                compat = get_compatible_themes_for_symbol(symbol)
                fallback_theme = compat[0] if compat else "TREND_PULLBACK"

            target_tf = timeframe or ("M5" if "SWEEP" in fallback_theme.upper() else "M15")
            structured_hypo = create_fallback_structured_hypothesis(
                theme_str=fallback_theme,
                symbol=symbol,
                timeframe=target_tf,
            )
            structured_hypo.validation_retries = attempts_made
            structured_hypo.used_fallback = True
            logger.warning(
                "[sprint_id=#%d] LLM hypothesis failed all %d attempts. Fallback used: %s (%s). Last error: %s",
                sprint_idx,
                attempts_made,
                structured_hypo.theme,
                structured_hypo.title,
                last_validation_error,
            )
            # Record LLM_SPEC_INVALID / LLM_JSON_TRUNCATED in funnel tracker
            from quantara.factory.funnel import (
                FactoryFunnelTracker,
                FunnelEvent,
                FunnelStage,
                FunnelStatus,
            )
            tracker = FactoryFunnelTracker()
            rej_reason = "LLM_JSON_TRUNCATED" if last_was_truncated else "LLM_SPEC_INVALID"
            unique_suffix = uuid4().hex[:8]
            tracker.record_event(
                FunnelEvent(
                    cycle_id=f"sprint_{sprint_idx}_{unique_suffix}",
                    hypothesis_id=f"hypo_{uuid4()}",
                    strategy_id=f"strat_{symbol.replace('/', '_').lower()}_{sprint_idx}_{unique_suffix}",
                    theme=fallback_theme,
                    archetype="LLM_FALLBACK",
                    instrument=symbol,
                    timeframe=target_tf,
                    stage=FunnelStage.HYPOTHESIS_GENERATED,
                    status=FunnelStatus.REJECTED,
                    rejection_reason=rej_reason,
                    metrics={
                        "validation_retries": attempts_made,
                        "error": last_validation_error,
                        "bad_operand": last_bad_operand,
                    },
                )
            )

        selected_theme = structured_hypo.theme
        selected_tf = structured_hypo.timeframe
        hypothesis_title = structured_hypo.title
        rationale = structured_hypo.rationale

        self.heartbeat.sprint_started(
            sprint_id=sprint_idx,
            symbol=symbol,
            timeframe=selected_tf,
            theme=selected_theme,
        )

        logger.info("Formulated Hypothesis: %s [%s on %s] (used_fallback=%s)", hypothesis_title, selected_theme, selected_tf, structured_hypo.used_fallback)
        logger.info("Rationale: %s", rationale[:120])

        # Post hypothesis card to Discord #hypothesis-intake
        try:
            posted = self.bridge.post_hypothesis_card(
                symbol=symbol,
                theme=selected_theme,
                lineage_id=uuid4().hex[:12],
                economic_premise=f"[{selected_tf}] {rationale}",
                cycle_num=sprint_idx,
            )
            if posted:
                logger.info("📡 Dispatched hypothesis card to Discord #hypothesis-intake")
        except Exception as e:
            logger.debug("Discord post hypothesis failed: %s", e)

        # 4. Command the Alpha Factory Research Lab (5-Gate Backtest)
        logger.info("🔬 Dispatching to Alpha Factory Deterministic Lab...")
        cycle_result = self.tool_bridge.run_research_cycle(
            symbol=symbol,
            theme_str=selected_theme,
            timeframe=selected_tf,
            fast_mode=fast_mode,
            candle_count=candle_count,
            sprint_idx=sprint_idx,
            run_id=f"sprint_{sprint_idx}",
            llm_ok=llm_ok,
            structured_hypothesis=structured_hypo,
        )

        strategy_id = cycle_result.get("strategy_id", "strat_unknown")
        verdict = cycle_result.get("verdict", "REJECTED")
        outcome_class = cycle_result.get("outcome_class", "UNKNOWN")
        is_promoted = cycle_result.get("is_promoted", False)
        metrics = cycle_result.get("metrics", {})
        reasons = cycle_result.get("reasons", [cycle_result.get("rejection_reason", "REJECTED")])
        condition_funnel = cycle_result.get("condition_funnel")
        funnel_str = cycle_result.get("funnel_str", "")

        logger.info(
            "Lab Result: Strategy=%s | Verdict=%s | Class=%s | Sharpe=%.2f | Fold Sharpes=%s | Funnel=%s",
            strategy_id,
            verdict,
            outcome_class,
            metrics.get("mean_test_sharpe", 0.0),
            metrics.get("fold_sharpes", []),
            funnel_str or "[]",
        )

        # 5. Honest AI Failure Autopsy & Learned Rule Distillation
        # Skip LLM rule distillation on compilation, data feed, or zero-trade starvation
        new_rules: list[str] = []
        if outcome_class == "COMPILE_ERROR":
            ai_analysis = f"Strategy compilation error: {reasons}. Strategy was not backtested."
            self._last_blocker_context = f"COMPILE_ERROR: {reasons}"
        elif outcome_class == "DATA_ERROR":
            ai_analysis = f"Data feed error on {symbol}: {reasons}. Strategy could not be evaluated."
            self._last_blocker_context = f"DATA_ERROR on {symbol}: {reasons}"
        elif outcome_class in ("ZERO_SIGNALS", "INSUFFICIENT_TRADES"):
            blockers = []
            if condition_funnel:
                if condition_funnel.get("unresolved_series"):
                    blockers.append(f"unresolved series: {', '.join(condition_funnel['unresolved_series'])}")
                if condition_funnel.get("trigger_bars", 0) == 0:
                    blockers.append("trigger true 0 times")
                for idx, f_cnt in enumerate(condition_funnel.get("filter_bars", [])):
                    if f_cnt == 0:
                        blockers.append(f"filter {idx+1} true 0 times")
                if condition_funnel.get("combined_bars", 0) == 0 and condition_funnel.get("trigger_bars", 0) > 0:
                    blockers.append("trigger and filters never coincide (combined 0 times)")
            blocker_str = "; ".join(blockers) if blockers else "Entry triggers/filters are overly restrictive or non-triggering."
            ai_analysis = (
                f"Strategy '{strategy_id}' produced {outcome_class} (total trades = {metrics.get('total_trades', 0)}). "
                f"Root cause blocker: {blocker_str}."
            )
            self._last_blocker_context = f"{outcome_class} on {symbol} ({selected_theme}): {blocker_str}"
        else:
            self._last_blocker_context = None
            catalog_summary = "ema, atr, atr_percentile_rank, rsi, donchian, bollinger, liquidity_sweep, asian_range_fade, sweep_break, carry_vol_skew"
            analysis_prompt = (
                f"Strategy '{strategy_id}' on {symbol} ({selected_theme}) was tested across 5 ADR validation gates.\n"
                f"Verdict: {verdict}\n"
                f"Outcome Classification: {outcome_class}\n"
                f"Reasons: {reasons}\n"
                f"WFO Fold Sharpes: {metrics.get('fold_sharpes', [])}\n"
                f"Generalization Ratio: {metrics.get('generalization_ratio', 0.0):.2f}\n"
                f"Total Trades: {metrics.get('total_trades', 0)}\n\n"
                "As Hermes the Senior Quant, analyze this genuine backtested result.\n"
                "Provide:\n"
                "1. 'analysis': A concise 2-sentence institutional explanation of why the strategy passed or failed.\n"
                "2. 'learned_rules': A list of 1-2 new actionable rules/conditions for this pair to avoid repeating this failure.\n"
                f"CRITICAL RULES HYGIENE:\n"
                f"Each distilled rule in 'learned_rules' MUST be either:\n"
                f"  (a) Expressible using catalog features ({catalog_summary}). For example: 'fast ATR > slow ATR', 'atr_percentile_rank > 75', or 'RSI > 50'.\n"
                f"  (b) Marked explicitly as advisory by prefixing with '[ADVISORY]' (e.g. '[ADVISORY] Require WFO fold Sharpe stability >= 1.0').\n"
                "NEVER invent non-existent feature operands. If referencing rolling percentile rank of ATR, use catalog feature 'atr_percentile_rank'.\n"
                "Output JSON with keys: 'analysis', 'learned_rules'."
            )

            autopsy_resp = self._call_llm(
                "You are Hermes, Senior Quantitative Researcher. Output JSON only.",
                analysis_prompt,
                max_tokens=600,
            )

            ai_analysis = f"Strategy resulted in {verdict} ({outcome_class}). Requires condition refinement."
            new_rules = []
            try:
                c = autopsy_resp.strip()
                if c.startswith("```"):
                    c = c.split("\n", 1)[1]
                if c.endswith("```"):
                    c = c.rsplit("\n", 1)[0]
                p = json.loads(c)
                ai_analysis = p.get("analysis", ai_analysis)
                new_rules = p.get("learned_rules", [])
            except Exception:
                pass

        # 6. Store AI Learnings into Persistent Knowledge Base
        self.kb.update_ai_analysis(
            strategy_id=strategy_id,
            ai_failure_analysis=ai_analysis,
            ai_learned_rules=new_rules,
        )
        logger.info("Recorded AI Diagnosis: %s", ai_analysis[:100])
        if new_rules:
            logger.info("New Distilled Rules: %s", new_rules)
            for r in new_rules:
                with contextlib.suppress(Exception):
                    self.rule_engine.record_rule_observation(
                        rule_text=r,
                        trial_id=f"sprint_{sprint_idx}_{strategy_id}",
                        instrument=symbol,
                        theme=selected_theme,
                    )

        # Phase 8 Alert Filtering: Instant alerts only for champions, near-misses, and critical errors
        self.watchdog.record_success()
        gates_passed = 4 if is_promoted else (3 if metrics.get("generalization_ratio", 0.0) >= 0.60 else 2)
        should_alert, alert_reason = self.watchdog.should_send_instant_alert(
            is_promoted=is_promoted,
            outcome_class=outcome_class,
            gates_passed=gates_passed,
        )

        if should_alert:
            # 7. Post Discord Judge Verdict
            try:
                posted = self.bridge.post_judge_verdict(
                    strategy_key=strategy_id,
                    symbol=symbol,
                    passed=is_promoted,
                    train_sharpe=metrics.get("mean_test_sharpe", 0.0),
                    holdout_sharpe=metrics.get("holdout_sharpe", 0.0),
                    generalization_ratio=metrics.get("generalization_ratio", 0.0),
                    trade_count=metrics.get("total_trades", 0),
                    failed_gate=reasons[0] if reasons else None,
                    reason=ai_analysis,
                )
                if posted:
                    logger.info("📡 Dispatched [%s] verdict to Discord #judge-verdicts", alert_reason)
            except Exception as e:
                logger.debug("Discord verdict post failed: %s", e)

            # 8. Post Telegram Telemetry Report
            try:
                status_emoji = "🟩 <b>PROMOTED TO CHAMPION</b>" if is_promoted else f"🟧 <b>NEAR-MISS [{verdict}]</b>"
                rules_fmt = "\n".join(f"• <i>{r}</i>" for r in new_rules) if new_rules else "• <i>None distilled in this sprint</i>"
                tg_msg = (
                    f"🧠 <b>[Hermes Alpha Lab] Instant Alert [{alert_reason}] - Sprint #{sprint_idx}: {symbol} ({selected_tf})</b>\n\n"
                    f"<b>Theme:</b> <code>{selected_theme}</code>\n"
                    f"<b>Timeframe:</b> <code>{selected_tf}</code>\n"
                    f"<b>Strategy ID:</b> <code>{strategy_id}</code>\n"
                    f"<b>Council Verdict:</b> {status_emoji}\n"
                    f"<b>Mean Test Sharpe:</b> <code>{metrics.get('mean_test_sharpe', 0.0):.2f}</code>\n"
                    f"<b>Generalization Ratio:</b> <code>{metrics.get('generalization_ratio', 0.0):.2f}</code> | "
                    f"<b>Trades:</b> <code>{metrics.get('total_trades', 0)}</code>\n\n"
                    f"<b>AI Autopsy:</b>\n{ai_analysis}\n\n"
                    f"<b>Distilled Institutional Rules:</b>\n{rules_fmt}"
                )
                self._send_telegram(tg_msg)
                logger.info("📱 Dispatched [%s] instant alert to Telegram", alert_reason)
            except Exception as e:
                logger.debug("Telegram sprint report failed: %s", e)
        else:
            # Buffer for hourly digest
            self.digest_buffer.record_sprint(
                sprint_id=sprint_idx,
                symbol=symbol,
                timeframe=selected_tf,
                theme=selected_theme,
                verdict=verdict,
                is_promoted=is_promoted,
                sharpe=metrics.get("mean_test_sharpe", 0.0),
                trades=metrics.get("total_trades", 0),
            )
            logger.info("Sprint #%d recorded in hourly digest buffer (alert throttled)", sprint_idx)

        # Update heartbeat with successful sprint completion
        self.heartbeat.sprint_finished(
            sprint_id=sprint_idx,
            symbol=symbol,
            verdict=verdict,
            strategy_id=strategy_id,
        )

        return {
            "sprint_idx": sprint_idx,
            "symbol": symbol,
            "theme": selected_theme,
            "strategy_id": strategy_id,
            "verdict": verdict,
            "is_promoted": is_promoted,
            "ai_analysis": ai_analysis,
            "new_rules": new_rules,
            "metrics": metrics,
        }


async def _drain_stage2_queue_step(
    *,
    integrity_valid: bool,
    disk_allowed: bool,
    timeout_seconds: float,
) -> dict[str, Any] | None:
    """Drain at most one pending Stage-2 full-validation job if runtime guards permit."""
    if not integrity_valid or not disk_allowed:
        return None

    from quantara.factory.stage2_validator import Stage2Queue, run_stage2_validation_cycle

    pending = Stage2Queue().get_pending_jobs()
    if not pending:
        return None

    job = pending[0]
    logger.info(
        "🏁 Draining Stage-2 validation job %s for '%s' (%s %s)...",
        job.job_id,
        job.strategy_spec_dict.get("strategy_key", "unknown"),
        job.symbol,
        job.timeframe,
    )
    stage2_timeout = max(timeout_seconds, 1800.0)
    try:
        res = await asyncio.wait_for(
            asyncio.to_thread(run_stage2_validation_cycle, job),
            timeout=stage2_timeout,
        )
        logger.info(
            "🏆 Stage-2 job %s finished: verdict=%s promoted=%s",
            job.job_id,
            res.get("verdict"),
            res.get("is_promoted"),
        )
        return res
    except TimeoutError:
        err_msg = f"STAGE2_TIMEOUT after {stage2_timeout}s"
        logger.error("Stage-2 job %s timed out: %s", job.job_id, err_msg)
        Stage2Queue().mark_failed(job.job_id, err_msg)
    except Exception as exc:
        logger.error("Stage-2 job %s failed with error: %s", job.job_id, exc, exc_info=True)
        Stage2Queue().mark_failed(job.job_id, str(exc))
    return None


async def run_continuous_orchestrator(
    symbols: list[str],
    interval_seconds: float = 60.0,
    fast_mode: bool = True,
    candle_count: int | None = None,
    sprint_timeout_seconds: float = 600.0,
) -> None:
    """Run Hermes Cognitive Alpha Orchestrator continuously 24/7 with wall-clock timeout protection."""
    from quantara.factory.bandit import (
        CellBanditAllocator,
        ResearchCell,
        get_compatible_themes_for_symbol,
    )

    orchestrator = HermesAlphaOrchestrator()
    # Filter cells to requested symbols and their compatible themes
    valid_cells: list[ResearchCell] = []
    for s in symbols:
        themes = get_compatible_themes_for_symbol(s)
        for tf in ("15m", "1h", "5m"):
            for th in themes:
                with contextlib.suppress(ValueError):
                    valid_cells.append(ResearchCell(symbol=s, timeframe=tf, theme=th))

    bandit = CellBanditAllocator(
        cells=valid_cells if valid_cells else None,
        persistence_path="data/bandit_state.json",
    )
    sprint_idx = 0

    logger.info("🚀 Hermes Autonomous Alpha Orchestrator INITIALIZED (Adaptive Multi-Armed Bandit Allocation).")
    logger.info("Monitoring pairs: %s | Interval: %.1fs | Sprint Timeout: %.1fs", symbols, interval_seconds, sprint_timeout_seconds)

    while RUNNING:
        cell = bandit.select_cell()
        sym = cell.symbol
        tf = cell.timeframe
        target_theme = cell.theme
        sprint_idx += 1

        from quantara.factory.integrity import (
            record_integrity_heartbeat,
            send_rate_limited_integrity_alert,
            validate_integrity_config,
        )
        integrity_status = validate_integrity_config()
        record_integrity_heartbeat(integrity_status)
        effective_fast_mode = fast_mode

        # Phase 5: Disk Guard check
        from quantara.factory.disk_guard import check_disk_guard
        disk_status = check_disk_guard()
        if not disk_status.allowed:
            logger.warning(
                "⏸️ Research loop paused by Disk Guard: %s. Sleeping %.1fs...",
                disk_status.message,
                interval_seconds,
            )
            await asyncio.sleep(interval_seconds)
            continue
        if not integrity_status.is_valid:
            if not fast_mode:
                logger.warning(
                    "[INTEGRITY_BLOCKED] Skipping promotable validation sprint; switching to screening-only cycle (%s)",
                    integrity_status.reason,
                )
            effective_fast_mode = True
            send_rate_limited_integrity_alert(integrity_status)

        try:
            sprint_res = await asyncio.wait_for(
                asyncio.to_thread(
                    orchestrator.execute_research_sprint,
                    symbol=sym,
                    sprint_idx=sprint_idx,
                    timeframe=tf,
                    theme=target_theme,
                    fast_mode=effective_fast_mode,
                    candle_count=candle_count,
                ),
                timeout=sprint_timeout_seconds,
            )
            s_metrics = sprint_res.get("metrics", {})
            total_trades = int(s_metrics.get("total_trades", 0))
            is_promoted = bool(sprint_res.get("is_promoted", False))
            verdict_str = str(sprint_res.get("verdict", ""))
            wfo_passed = bool(verdict_str == "PASSED_FAST_SCREENING" or is_promoted)
            preflight_ok = sprint_res.get("preflight_passed", total_trades >= 30)
            fold_sharpes = s_metrics.get("fold_sharpes", [])
            avg_fold_sharpe = sum(fold_sharpes) / len(fold_sharpes) if fold_sharpes else 0.0
            fold_sharpe_pos = avg_fold_sharpe > 0.0

            reward = CellBanditAllocator.compute_reward(
                gates_passed=4 if wfo_passed else (2 if fold_sharpe_pos else (1 if preflight_ok else 0)),
                wfo_efficiency=float(s_metrics.get("generalization_ratio", 0.0)),
                total_trades=total_trades,
                is_promoted=is_promoted,
                preflight_passed=preflight_ok,
                fold_sharpe_positive=fold_sharpe_pos,
                wfo_passed=wfo_passed,
            )
            bandit.record_outcome(cell, reward)

            import psutil
            current_rss_mb = psutil.Process().memory_info().rss / (1024.0 * 1024.0)
            logger.info("Sprint #%d complete. Process RSS: %.1f MB", sprint_idx, current_rss_mb)
            if current_rss_mb > 750.0:
                logger.warning(
                    "HIGH_MEMORY_PRESSURE: RSS %.1f MB exceeds 750 MB ceiling, invoking explicit GC",
                    current_rss_mb,
                )
                import gc
                gc.collect()
        except TimeoutError:
            logger.error(
                "SPRINT_TIMEOUT: Sprint #%d on %s (%s) exceeded wall-clock limit of %.1fs",
                sprint_idx,
                sym,
                tf,
                sprint_timeout_seconds,
            )
            bandit.record_outcome(cell, 0.0)
            orchestrator.heartbeat.record_error(
                f"SPRINT_TIMEOUT: Sprint #{sprint_idx} timed out after {sprint_timeout_seconds}s",
                sprint_id=sprint_idx,
            )
            orchestrator.funnel.record_sprint_summary(
                cycle_id=f"timeout_{uuid4().hex[:8]}",
                hypothesis_id=f"hypo_timeout_{sprint_idx}",
                strategy_id=f"timeout_sprint_{sprint_idx}",
                instrument=sym,
                timeframe=tf,
                requested_theme=cell.theme,
                executed_theme=cell.theme,
                fast_mode=fast_mode,
                llm_ok=False,
                status=FunnelStatus.ERROR,
                rejection_reason="SPRINT_TIMEOUT",
                run_id=f"sprint_{sprint_idx}",
            )
        except Exception as e:
            logger.error("Sprint #%d failed with unhandled exception: %s", sprint_idx, e, exc_info=True)
            bandit.record_outcome(cell, 0.0)
            err_code, backoff_sec = orchestrator.watchdog.record_error_and_get_backoff(e)
            orchestrator.heartbeat.record_error(str(e), sprint_id=sprint_idx)
            orchestrator.funnel.record_sprint_summary(
                cycle_id=f"error_{uuid4().hex[:8]}",
                hypothesis_id=f"hypo_err_{sprint_idx}",
                strategy_id=f"error_sprint_{sprint_idx}",
                instrument=sym,
                timeframe=tf,
                requested_theme=cell.theme,
                executed_theme=cell.theme,
                fast_mode=fast_mode,
                llm_ok=False,
                status=FunnelStatus.ERROR,
                rejection_reason=err_code,
                run_id=f"sprint_{sprint_idx}",
            )
            logger.warning("Exponential backoff: sleeping %.1fs after consecutive errors...", backoff_sec)
            await asyncio.sleep(backoff_sec)

        # Check if periodic hourly digest is due
        with contextlib.suppress(Exception):
            if orchestrator.digest_buffer.should_dispatch() is True:
                digest_msg = orchestrator.digest_buffer.generate_digest_message()
                orchestrator._send_telegram(digest_msg)
                logger.info("Dispatched throttled hourly digest to Telegram.")

        # Check watchdog health (silence or LLM failure rate)
        with contextlib.suppress(Exception):
            health_res = orchestrator.watchdog.check_watchdog_health()
            if isinstance(health_res, tuple) and len(health_res) == 2:
                is_healthy, watchdog_alert = health_res
                if not is_healthy and watchdog_alert:
                    logger.warning(watchdog_alert)
                    orchestrator._send_telegram(f"⚠️ <b>[Hermes Alpha Lab Watchdog]</b>\n{watchdog_alert}")

        # Drain up to one queued Stage-2 full-validation candidate (fast_mode=False)
        await _drain_stage2_queue_step(
            integrity_valid=integrity_status.is_valid,
            disk_allowed=disk_status.allowed,
            timeout_seconds=sprint_timeout_seconds,
        )

        logger.info("Research sprint complete. Resting for %.1fs before next sprint...", interval_seconds)
        for _ in range(int(interval_seconds)):
            if not RUNNING:
                break
            await asyncio.sleep(1.0)


def main() -> None:
    from quantara.system.versioning import record_daemon_startup
    record_daemon_startup("hermes-orchestrator")

    from quantara.factory.integrity import (
        record_integrity_heartbeat,
        send_rate_limited_integrity_alert,
        validate_integrity_config,
    )
    init_integrity = validate_integrity_config()
    record_integrity_heartbeat(init_integrity)
    if not init_integrity.is_valid:
        logger.warning(
            "[INTEGRITY_BLOCKED] Cryptographic signing keys not configured: %s. "
            "Hermes orchestrator running in controlled screening-only mode (promotions paused).",
            init_integrity.reason,
        )
        send_rate_limited_integrity_alert(init_integrity)
    else:
        logger.info(
            "[INTEGRITY_OK] Cryptographic signing keys and judge enclave keys verified. Status: %s",
            init_integrity.status,
        )

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    parser = argparse.ArgumentParser(description="Hermes Cognitive Alpha Orchestrator")
    parser.add_argument("--symbol", default="EUR/USD", help="Target instrument symbol")
    parser.add_argument("--single-sprint", action="store_true", help="Execute single sprint and exit")
    parser.add_argument("--all-pairs", action="store_true", help="Rotate across all pairs")
    parser.add_argument("--interval", type=float, default=60.0, help="Interval between sprints in seconds")
    parser.add_argument(
        "--fast-mode",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Fast screening mode (defaults to True; pass --no-fast-mode for full validation)",
    )
    parser.add_argument(
        "--candle-count",
        type=int,
        default=None,
        help="Optional explicit bar cap (defaults to per-timeframe configured cap)",
    )
    parser.add_argument("--sprint-timeout", type=float, default=600.0, help="Wall-clock timeout per sprint in seconds")

    args = parser.parse_args()

    symbols = ["EUR/USD", "GBP/USD", "USD/JPY", "XAU/USD", "BTC/USD", "ETH/USD"] if args.all_pairs else [args.symbol]

    if args.single_sprint:
        orchestrator = HermesAlphaOrchestrator()
        orchestrator.execute_research_sprint(
            symbol=symbols[0],
            sprint_idx=1,
            fast_mode=args.fast_mode,
            candle_count=args.candle_count,
        )
    else:
        asyncio.run(
            run_continuous_orchestrator(
                symbols=symbols,
                interval_seconds=args.interval,
                fast_mode=args.fast_mode,
                candle_count=args.candle_count,
                sprint_timeout_seconds=args.sprint_timeout,
            )
        )


if __name__ == "__main__":
    main()
