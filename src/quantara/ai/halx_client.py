"""HAL-X THX-02 Decision Model Client for Quantara System.

Provides ultra-low-latency (<150ms) institutional pre-trade risk evaluation,
execution sentinel gating, and Bayesian decision scoring via HAL-X THX-02.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger("quantara.ai.halx_client")

DEFAULT_HALX_URL = "https://api.hal-x.ai/v1/decide"


@dataclass
class SentinelDecision:
    """Structured decision output from HAL-X THX-02 Pre-Trade Sentinel."""

    symbol: str
    side: str
    verdict: str  # "approve_execution", "caution_reduce_size", "veto_toxic_condition"
    execution_safety: float  # Bayesian probability 0.0 to 1.0
    adverse_risk_score: float  # 0.0 (minimal) to 4.0 (toxic)
    adverse_risk_label: str  # "minimal", "low", "moderate", "high", "toxic"
    size_multiplier: float  # 1.0 (full), 0.5 (caution), 0.0 (veto)
    passed: bool
    thought: str = ""
    latency_ms: float = 0.0
    raw_response: dict[str, Any] = field(default_factory=dict)
    fallback: bool = False


class HalxDecisionClient:
    """Client for HAL-X THX-02 microsecond decision model.
    
    Can operate without an API key (up to 60 req/min free tier) or with
    a provisioned HALX_API_KEY for higher concurrency and throughput.
    """

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float = 2.5,
    ) -> None:
        if api_key is not None:
            self.api_key = api_key
        else:
            self.api_key = os.getenv("HALX_API_KEY") or os.getenv("HAL_X_API_KEY") or ""
            if not self.api_key:
                try:
                    from dotenv import load_dotenv

                    load_dotenv(".env", override=False)
                    load_dotenv(".env.research", override=False)
                    self.api_key = os.getenv("HALX_API_KEY") or os.getenv("HAL_X_API_KEY") or ""
                except Exception:
                    pass

        self.base_url = (base_url or os.getenv("HALX_BASE_URL") or DEFAULT_HALX_URL).strip()
        self.timeout = timeout

    def decide_sync(
        self,
        state: str,
        questions: dict[str, Any],
        think: str | bool = "auto",
        return_thoughts: bool = True,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Synchronously dispatch decision payload to THX-02."""
        payload: dict[str, Any] = {
            "model": "thx-02",
            "state": state,
            "think": think,
            "return_thoughts": return_thoughts,
            "questions": questions,
        }

        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "User-Agent": "Quantara-Execution-Sentinel/2.1",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(self.base_url, data=body, headers=headers, method="POST")

        call_timeout = timeout or self.timeout
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=call_timeout) as resp:
                elapsed_ms = (time.time() - t0) * 1000.0
                res = json.loads(resp.read().decode("utf-8"))
                if isinstance(res, dict):
                    res["_client_latency_ms"] = elapsed_ms
                return res
        except urllib.error.HTTPError as http_err:
            raw_err = ""
            try:
                raw_err = http_err.read().decode("utf-8")
            except Exception:
                pass
            logger.error("HAL-X API HTTP %d: %s | Body: %s", http_err.code, http_err.reason, raw_err)
            raise RuntimeError(f"HAL-X HTTP {http_err.code}: {raw_err or http_err.reason}") from http_err
        except Exception as exc:
            logger.warning("HAL-X API request failed: %s", exc)
            raise

    async def decide(
        self,
        state: str,
        questions: dict[str, Any],
        think: str | bool = "auto",
        return_thoughts: bool = True,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Asynchronously dispatch decision payload to THX-02."""
        return await asyncio.to_thread(
            self.decide_sync,
            state=state,
            questions=questions,
            think=think,
            return_thoughts=return_thoughts,
            timeout=timeout,
        )

    async def evaluate_pre_trade_sentinel(
        self,
        symbol: str,
        side: str,
        entry_price: float,
        stop_loss: float,
        take_profit: float,
        spread_pips: float,
        normal_spread_pips: float = 0.8,
        macro_summary: str = "No high-impact news in proximity",
        strategy_name: str = "Algorithmic Setup",
        recent_market_context: str = "",
        min_safety_threshold: float = 0.50,
    ) -> SentinelDecision:
        """Evaluate candidate trade through institutional pre-trade risk sentinel.
        
        Evaluates execution safety, adverse selection risk, and operational verdict.
        Guaranteed fail-safe: If API times out or errors, returns a safe fallback
        permitting execution under standard deterministic risk gates.
        """
        rr_ratio = 1.0
        try:
            sl_dist = abs(entry_price - stop_loss)
            tp_dist = abs(take_profit - entry_price)
            if sl_dist > 0:
                rr_ratio = tp_dist / sl_dist
        except Exception:
            pass

        state_text = (
            f"Pre-Trade Execution Sentinel:\n"
            f"Symbol: {symbol} | Side: {side.upper()} | Strategy: {strategy_name}\n"
            f"Entry: {entry_price:.5f} | SL: {stop_loss:.5f} | TP: {take_profit:.5f} | R:R: {rr_ratio:.2f}\n"
            f"Current Spread: {spread_pips:.2f} pips (ECN baseline: {normal_spread_pips:.2f} pips)\n"
            f"Macro Event Status: {macro_summary}\n"
        )
        if recent_market_context:
            state_text += f"Market Context: {recent_market_context}\n"

        questions = {
            "execution_safety": {
                "type": "noul",
                "instructions": "Given current spread, macro timing, and price location, is executing this market order within institutional risk parameters?",
            },
            "adverse_selection": {
                "type": "score",
                "instructions": "Evaluate the risk of immediate adverse selection, toxic slippage, or stop-hunt reversal against this entry.",
                "criteria": ["minimal", "low", "moderate", "high", "toxic"],
            },
            "verdict": {
                "type": "choice",
                "instructions": "What is the final operational execution verdict?",
                "criteria": {
                    "approve_execution": "Risk profile is clean; proceed with immediate market order dispatch.",
                    "caution_reduce_size": "Elevated uncertainty; halve risk allocation or await retest.",
                    "veto_toxic_condition": "High adverse selection risk or immediate news hazard; veto trade.",
                },
            },
        }

        t0 = time.time()
        try:
            res = await self.decide(
                state=state_text,
                questions=questions,
                think="auto",
                return_thoughts=True,
                timeout=self.timeout,
            )
            client_elapsed = (time.time() - t0) * 1000.0

            answers = res.get("answers", {})
            safety_info = answers.get("execution_safety", {})
            safety_noul = float(safety_info.get("noul", 0.75))

            adverse_info = answers.get("adverse_selection", {})
            adverse_score = float(adverse_info.get("score", 1.0))
            legend = adverse_info.get("legend", {})
            closest_idx = str(min(4, max(0, int(round(adverse_score)))))
            adverse_label = legend.get(closest_idx, "moderate")
            thought = adverse_info.get("thought") or safety_info.get("thought") or ""

            verdict_info = answers.get("verdict", {})
            verdict_choice = verdict_info.get("choice", "approve_execution")

            # Determine operational pass/fail and sizing multiplier
            if verdict_choice == "veto_toxic_condition" or safety_noul < min_safety_threshold or adverse_score >= 3.4:
                passed = False
                multiplier = 0.0
                if verdict_choice != "veto_toxic_condition":
                    verdict_choice = "veto_toxic_condition"
            elif verdict_choice == "caution_reduce_size" or safety_noul < 0.70 or adverse_score >= 2.2:
                passed = True
                multiplier = 0.50
                verdict_choice = "caution_reduce_size"
            else:
                passed = True
                multiplier = 1.0
                verdict_choice = "approve_execution"

            latency = res.get("latency_ms") or client_elapsed

            return SentinelDecision(
                symbol=symbol,
                side=side,
                verdict=verdict_choice,
                execution_safety=round(safety_noul, 4),
                adverse_risk_score=round(adverse_score, 2),
                adverse_risk_label=adverse_label,
                size_multiplier=multiplier,
                passed=passed,
                thought=thought,
                latency_ms=round(latency, 1),
                raw_response=res,
                fallback=False,
            )

        except Exception as exc:
            elapsed = (time.time() - t0) * 1000.0
            logger.warning(
                "HAL-X Sentinel evaluation failed (%s). Engaging deterministic fallback: %s",
                symbol,
                exc,
            )
            # Fail-safe fallback: allow trade to proceed under standard deterministic rules
            return SentinelDecision(
                symbol=symbol,
                side=side,
                verdict="approve_execution",
                execution_safety=0.75,
                adverse_risk_score=1.0,
                adverse_risk_label="fallback_safe",
                size_multiplier=1.0,
                passed=True,
                thought=f"Deterministic fallback (HAL-X query failed: {exc})",
                latency_ms=round(elapsed, 1),
                raw_response={},
                fallback=True,
            )
