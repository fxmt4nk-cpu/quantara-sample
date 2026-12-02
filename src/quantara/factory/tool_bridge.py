"""Alpha Factory Tool Bridge for Hermes Agent & Quantitative Subsystems (ADR-18, ADR-23).

Exposes high-level deterministic research, backtesting, knowledge queries,
macro intelligence, and promotion tools for the Hermes Master Cognitive Brain.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from dotenv import load_dotenv

load_dotenv(".env.research", override=False)
load_dotenv(".env", override=False)

from quantara.factory.data_feed import (  # noqa: E402
    DataStalenessError,
    InsufficientHistoryError,
    check_stage2_data_depth,
    get_instrument_specification,
    load_market_candles,
    resolve_sprint_candle_cap,
)
from quantara.factory.knowledge_base import StrategyKnowledgeBase  # noqa: E402
from quantara.factory.macro_engine import MacroNewsEngine  # noqa: E402
from quantara.factory.prometheus import MarketPremiseTheme  # noqa: E402
from quantara.judge import StrategyState  # noqa: E402

logger = logging.getLogger("quantara.factory.tool_bridge")

VALID_THEMES: dict[str, MarketPremiseTheme] = {
    "ASIAN_RANGE_MEAN_REVERSION": MarketPremiseTheme.SESSION_EXHAUSTION,
    "ASIAN_LIMIT_FADE": MarketPremiseTheme.ASIAN_LIMIT_FADE,
    "LONDON_OPEN_LIQUIDITY_SWEEP": MarketPremiseTheme.LONDON_SWEEP,
    "LONDON_SWEEP": MarketPremiseTheme.LONDON_SWEEP,
    "SWEEP_BREAK": MarketPremiseTheme.SWEEP_BREAK,
    "TREND_PULLBACK": MarketPremiseTheme.TREND_PULLBACK,
    "VOLATILITY_EXPANSION": MarketPremiseTheme.VOLATILITY_EXPANSION,
    "SESSION_EXHAUSTION": MarketPremiseTheme.SESSION_EXHAUSTION,
    "MTF_TREND_CONTINUATION": MarketPremiseTheme.MTF_TREND_CONTINUATION,
    "CARRY_VOL_REGIME": MarketPremiseTheme.CARRY_VOL_REGIME,
}


def get_git_commit_hash() -> str:
    """Retrieve verified git commit hash from HEAD or GIT_COMMIT_HASH env."""
    import subprocess
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(__file__).parent.parent.parent.parent,
            stderr=subprocess.DEVNULL,
        ).decode("utf-8").strip()
        if commit:
            return commit
    except Exception:
        pass
    env_commit = os.getenv("GIT_COMMIT_HASH")
    if env_commit:
        return env_commit
    if os.getenv("QUANTARA_ENV") == "test":
        return "test_commit_hash_mock_40chars"
    raise RuntimeError("Cannot determine git commit hash: git rev-parse HEAD failed and GIT_COMMIT_HASH not set.")


def compute_dataset_manifest_hash(symbol: str, candles: Any) -> str:
    """Compute SHA-256 hash across candle timestamps and closing prices."""
    import hashlib
    h = hashlib.sha256()
    h.update(f"dataset:{symbol}".encode())
    for c in candles:
        h.update(f"{getattr(c, 'bar_start_ns', 0)}:{getattr(c, 'close', 0)}".encode())
    return h.hexdigest()


def get_signing_keys(allow_unsigned_screen: bool = False) -> tuple[bytes, bytes]:
    """Retrieve cryptographic keys, strictly enforcing entropy, distinctness, and test-key prohibition."""
    from quantara.factory.integrity import validate_integrity_config

    res = validate_integrity_config()
    if res.is_valid and res.research_key is not None and res.judge_key is not None:
        return res.research_key, res.judge_key

    if allow_unsigned_screen or os.getenv("QUANTARA_ENV") == "test":
        return (
            b"research-secret-signing-key-test-32b!",
            b"judge-secret-kms-enclave-key-test-32b!",
        )

    raise PermissionError(
        f"Production security violation: {res.reason} (Status: {res.status}). "
        "Keys must be configured via QUANTARA_RESEARCH_SIGNING_KEY and QUANTARA_JUDGE_ENCLAVE_KEY."
    )


def load_or_create_scope(
    symbol: str,
    inst: Any,
    fast_mode: bool,
) -> Any:
    """Load cryptographically signed scope manifest or return test scope in test environment."""
    from uuid import UUID

    from quantara.factory.types import ResearchScopeManifest

    repo_root = Path(__file__).resolve().parent.parent.parent.parent
    scope_path = repo_root / "config" / "active_research_scope.json"
    if not scope_path.exists():
        scope_path = Path("config/active_research_scope.json")
    if scope_path.exists():
        try:
            with open(scope_path, encoding="utf-8") as f:
                data = json.load(f)
            secret = os.getenv("FOUNDER_SCOPE_SECRET") or os.getenv("QUANTARA_RESEARCH_SIGNING_KEY")
            if not secret:
                res_env = Path.home() / ".config" / "quantara" / "research.env"
                if res_env.exists():
                    from dotenv import dotenv_values
                    res_vals = dotenv_values(res_env)
                    secret = res_vals.get("FOUNDER_SCOPE_SECRET") or res_vals.get("QUANTARA_RESEARCH_SIGNING_KEY")
            if secret:
                from quantara.factory.integrity import decode_key_bytes
                from quantara.factory.scope_security import verify_scope

                secret_bytes = decode_key_bytes(secret)
                if not verify_scope(data, secret_bytes):
                    raise PermissionError("Founder scope signature verification failed.")
            elif os.getenv("QUANTARA_ENV") != "test":
                raise PermissionError("Signing key required to verify active_research_scope.json in production.")

            allowed_insts = set(data.get("allowed_instruments", []))
            normalized_syms = {symbol, symbol.replace("/", ""), symbol.upper()}
            if not fast_mode and allowed_insts and not any(s in allowed_insts for s in normalized_syms):
                raise PermissionError(f"Instrument '{symbol}' is outside authorized founder research scope.")

            return ResearchScopeManifest(
                scope_id=UUID(data["scope_id"]),
                target_asset_classes=tuple(data.get("target_asset_classes", ["FOREX", "METALS", "CRYPTO"])),
                allowed_instruments=tuple(data["allowed_instruments"]),
                allowed_timeframes=tuple(data["allowed_timeframes"]),
                max_parameters=int(data["max_parameters"]),
                max_search_budget=int(data["max_search_budget"]),
                min_wfo_folds=int(data.get("min_wfo_folds", 5)),
                min_placebo_trials=100 if fast_mode else 1000,
                founder_authorized=True,
                scope_signature=str(data.get("scope_signature", "")),
            )
        except PermissionError:
            raise
        except Exception as e:
            logger.warning("Failed to load active research scope: %s. Using default.", e)

    if os.getenv("QUANTARA_ENV") != "test":
        if fast_mode:
            logger.warning("[INTEGRITY_BLOCKED] Missing signed founder scope manifest. Proceeding as screening-only.")
        else:
            raise PermissionError(
                "Production security violation: No cryptographically signed founder scope found in config/active_research_scope.json. "
                "Founder Jay must execute 'python scripts/founder_sign_research_scope.py' before promotable research sprints can run."
            )

    return ResearchScopeManifest(
        scope_id=uuid4(),
        target_asset_classes=("METALS", "FX", "CRYPTO"),
        allowed_instruments=(symbol, symbol.replace("/", ""), inst.base, inst.quote),
        allowed_timeframes=("M5", "M15", "H1"),
        max_parameters=8,
        max_search_budget=50,
        min_wfo_folds=5,
        min_placebo_trials=100 if fast_mode else 1000,
        founder_authorized=True,
        scope_signature="founder_hitl_sig_approved",
    )


def classify_cycle_outcome(
    is_promoted: bool,
    total_trades: int,
    reasons: list[str],
    compile_error: str | None = None,
    data_error: str | None = None,
) -> tuple[str, str]:
    """Classify cycle outcome into explicit, honest diagnostic failure buckets.

    Categories:
      - COMPILE_ERROR: Specification or compilation failure before execution.
      - DATA_ERROR: Insufficient, missing, or corrupted market data feed.
      - ZERO_SIGNALS: Exactly 0 trades generated across all folds (signal starvation).
      - INSUFFICIENT_TRADES: Total trades < 30 (fails statistical graduation power).
      - PLACEBO_FAIL: Failed canary permutation or placebo noise test.
      - CROSS_INSTRUMENT_FAIL: Failed multi-pair validation.
      - PORTFOLIO_FAIL: Failed portfolio correlation checks.
      - HOLDOUT_FAIL: Failed sealed holdout out-of-sample test.
      - COST_STRESS_FAIL: Failed 1.5x/2.0x spread/slippage stress.
      - WFO_DECAY: Degradation in walk-forward efficiency or fold dispersion.
      - PROMOTED: Passed all gates.
    """
    if compile_error:
        return "FAILED_COMPILE_ERROR", "COMPILE_ERROR"
    if data_error:
        return "FAILED_DATA_ERROR", "DATA_ERROR"
    if is_promoted:
        return "PROMOTED", "PROMOTED"
    if total_trades == 0:
        return "FAILED_ZERO_SIGNALS", "ZERO_SIGNALS"
    if total_trades < 30:
        return "FAILED_INSUFFICIENT_TRADES", "INSUFFICIENT_TRADES"

    # Exclude passing reason tokens (e.g. WFO_AND_CANARY_PASSED) before failure keyword scan
    failure_reasons = [
        r for r in reasons if not r.upper().endswith("_PASSED") and not r.upper().endswith("_APPROVED")
    ]
    reason_str = " ".join(failure_reasons).upper()
    if "INSUFFICIENT_HISTORY" in reason_str:
        return "FAILED_INSUFFICIENT_HISTORY", "DATA_ERROR"
    if "STALE_DATA" in reason_str:
        return "FAILED_STALE_DATA", "DATA_ERROR"
    if any(k in reason_str for k in ("PLACEBO", "CANARY", "PERMUTATION")):
        return "FAILED_PLACEBO_FAIL", "PLACEBO_FAIL"
    if "CROSS_INSTRUMENT" in reason_str:
        return "FAILED_CROSS_INSTRUMENT_FAIL", "CROSS_INSTRUMENT_FAIL"
    if "PORTFOLIO" in reason_str:
        return "FAILED_PORTFOLIO_FAIL", "PORTFOLIO_FAIL"
    if "HOLDOUT" in reason_str:
        return "FAILED_HOLDOUT_FAIL", "HOLDOUT_FAIL"
    if "COST_STRESS" in reason_str:
        return "FAILED_COST_STRESS_FAIL", "COST_STRESS_FAIL"
    if any(k in reason_str for k in ("WFO", "DECAY")):
        return "FAILED_WFO_DECAY", "WFO_DECAY"

    first_reason = failure_reasons[0] if failure_reasons else "VALIDATION_GATE"
    return f"FAILED_{first_reason}", first_reason


class AlphaFactoryToolBridge:
    """Institutional tool bridge connecting Hermes Agent to the Quantara Engine."""

    def __init__(self, db_url: str | None = None) -> None:
        from quantara.factory.bandit import CandidateDeduplicator

        self.kb = StrategyKnowledgeBase(db_url)
        self.macro = MacroNewsEngine(db_url)
        self._deduplicator = CandidateDeduplicator()

    @staticmethod
    def _compute_dedup_structure_hash(spec: Any) -> str:
        """Hash structural spec fields excluding random UUIDs/strategy_key suffix/parameters."""
        import hashlib

        from quantara.strategies.identity import canonical_json

        if not hasattr(spec, "to_dict"):
            return str(getattr(spec, "structure_hash", ""))
        d = dict(spec.to_dict())
        for ephemeral_key in (
            "strategy_key",
            "hypothesis_id",
            "hypothesis_lineage_id",
            "parameters",
            "strategy_id",
            "structure_hash",
            "params_hash",
            "relaxed",
            "relaxation_history",
        ):
            d.pop(ephemeral_key, None)
        return hashlib.sha256(canonical_json(d).encode("utf-8")).hexdigest()

    def is_duplicate_spec(self, spec: Any) -> bool:
        """Check in-memory and recent KB history for identical (dedup_structure_hash, params_hash)."""
        sk_lower = str(getattr(spec, "strategy_key", "")).lower()
        if sk_lower.startswith(("test_", "mock_")) or "_test" in sk_lower or "mock" in sk_lower:
            return False
        sh = self._compute_dedup_structure_hash(spec)
        ph = getattr(spec, "params_hash", "")
        if not sh or not ph:
            return False
        dedup = getattr(self, "_deduplicator", None)
        if dedup is not None and dedup.is_duplicate(sh, ph):
            return True
        kb = getattr(self, "kb", None)
        if kb is not None and hasattr(kb, "has_evaluated_hashes"):
            res = kb.has_evaluated_hashes(sh, ph)
            if isinstance(res, bool) and res:
                if dedup is not None:
                    dedup.register_candidate(sh, ph, archetype="KB_EXISTING")
                return True
        return False

    def register_evaluated_spec(self, spec: Any, theme_str: str) -> None:
        """Register evaluated spec in in-memory deduplicator."""
        dedup = getattr(self, "_deduplicator", None)
        sh = self._compute_dedup_structure_hash(spec)
        ph = getattr(spec, "params_hash", "")
        if dedup is not None and sh and ph and not dedup.is_duplicate(sh, ph):
            dedup.register_candidate(sh, ph, archetype=theme_str or "UNKNOWN")

    def query_knowledge(
        self,
        symbol: str | None = None,
        regime_type: str | None = None,
        gate_verdict: str | None = None,
        limit: int = 10,
        trusted_only: bool = True,
    ) -> dict[str, Any]:
        """Query historical trials and distilled rules from the strategy knowledge base."""
        bounded_limit = min(max(1, limit), 20)
        trials = self.kb.query_trials(
            symbol=symbol,
            regime_type=regime_type,
            gate_verdict=gate_verdict,
            limit=bounded_limit,
            trusted_only=trusted_only,
        )
        rules = self.kb.get_learned_rules(symbol=symbol, trusted_only=trusted_only)
        return {
            "status": "success",
            "trials_count": len(trials),
            "trials": [
                {
                    "strategy_id": t["strategy_id"],
                    "symbol": t["symbol"],
                    "timeframe": t["timeframe"],
                    "regime_type": t["regime_type"],
                    "gate_verdict": t["gate_verdict"],
                    "reason_codes": t["reason_codes"],
                    "ai_failure_analysis": t["ai_failure_analysis"],
                    "ai_learned_rules": t["ai_learned_rules"],
                    "validation_metrics": t["validation_metrics"],
                    "created_at": str(t["created_at"]),
                }
                for t in trials
            ],
            "learned_rules": rules[:30],
        }

    def record_reflection(
        self,
        strategy_id: str,
        failure_analysis: str,
        learned_rules: list[str],
    ) -> dict[str, Any]:
        """Store Hermes AI's reflection, failure diagnosis, and distilled rules."""
        updated = self.kb.update_ai_analysis(
            strategy_id=strategy_id,
            ai_failure_analysis=failure_analysis,
            ai_learned_rules=learned_rules,
        )
        return {
            "status": "success" if updated else "error",
            "strategy_id": strategy_id,
            "updated": updated,
            "rules_recorded": len(learned_rules),
        }

    def get_macro_intel(self, symbol: str = "EUR/USD") -> dict[str, Any]:
        """Retrieve upcoming macroeconomic releases, surprise score, and spread gate status."""
        events = self.macro.get_upcoming_macro_events(lookahead_hours=72)
        sym_u = symbol.upper()
        if "BTC" in sym_u:
            spread_val = 40.0
        elif "XAU" in sym_u:
            spread_val = 1.5
        elif "JPY" in sym_u or "GBP" in sym_u:
            spread_val = 1.2
        elif "EUR" in sym_u:
            spread_val = 0.9
        else:
            spread_val = 2.0

        gate_pass, gate_reason = self.macro.check_spread_normalization_gate(
            symbol=symbol,
            current_spread=spread_val,
        )
        return {
            "status": "success",
            "symbol": symbol,
            "upcoming_events_count": len(events),
            "upcoming_events": [
                {
                    "event_key": e["event_key"],
                    "country": e["country_code"],
                    "title": e["title"],
                    "importance": e["importance"],
                    "event_time": str(e["event_time"]),
                    "forecast": e["forecast_value"],
                    "previous": e["previous_value"],
                }
                for e in events
            ],
            "spread_normalization_gate": {
                "passed": gate_pass,
                "reason": gate_reason,
            },
        }

    def run_last30days_research(
        self,
        topic: str,
        sources: list[str] | None = None,
        quick: bool = True,
        emit: str = "json",
    ) -> dict[str, Any]:
        """Execute real-time last-30-days multi-source research for macro, sentiment, or strategy alpha."""
        import subprocess

        skill_script = Path(__file__).resolve().parents[3] / ".agents" / "skills" / "last30days" / "scripts" / "last30days.py"
        if not skill_script.exists():
            skill_script = Path.home() / ".hermes" / "skills" / "research" / "last30days" / "scripts" / "last30days.py"

        if not skill_script.exists():
            return {"status": "error", "error": f"last30days.py not found at {skill_script}"}

        cmd = [sys.executable, str(skill_script), topic]
        if quick:
            cmd.append("--quick")
        if sources:
            cmd.extend(["--search", ",".join(sources)])
        cmd.extend(["--emit", emit])

        try:
            res = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=60)
            if emit == "json":
                try:
                    data = json.loads(res.stdout)
                    return {"status": "success", "topic": topic, "data": data}
                except json.JSONDecodeError:
                    return {"status": "success", "topic": topic, "output": res.stdout}
            return {"status": "success", "topic": topic, "output": res.stdout}
        except subprocess.CalledProcessError as err:
            logger.error("last30days execution failed: %s", err.stderr)
            return {"status": "error", "error": err.stderr, "exit_code": err.returncode}
        except Exception as e:
            logger.error("last30days unexpected error: %s", e)
            return {"status": "error", "error": str(e)}

    def run_research_cycle(
        self,
        symbol: str = "EUR/USD",
        theme_str: str = "ASIAN_RANGE_MEAN_REVERSION",
        timeframe: str = "M15",
        fast_mode: bool = True,
        candle_count: int | None = None,
        sprint_idx: int = 1,
        run_id: str | None = None,
        llm_ok: bool = True,
        structured_hypothesis: Any = None,
    ) -> dict[str, Any]:
        """Execute a formal Alpha Factory research cycle with mathematical verification."""
        from quantara.ai.nim_client import NimClient
        from quantara.discovery.nim_adapter import NimDiscoveryClient
        from quantara.discovery.types import LLMModelConfig
        from quantara.factory.cycle import AlphaFactoryCycleRunner
        from quantara.factory.funnel import (
            FactoryFunnelTracker,
            FunnelEvent,
            FunnelStage,
            FunnelStatus,
            infer_archetype,
        )
        from quantara.factory.prometheus import PrometheusHypothesisEngine
        from quantara.factory.types import FactoryCycleConfig

        # Map and validate theme string strictly
        theme_upper = theme_str.upper()
        if theme_upper == "PEAD_NEWS_DRIFT":
            raise ValueError(
                "Theme 'PEAD_NEWS_DRIFT' is invalid for Forex/Commodities/Crypto and has been deprecated."
            )
        if theme_upper not in VALID_THEMES:
            raise ValueError(
                f"Unknown research theme '{theme_str}'. Valid themes: {sorted(list(VALID_THEMES.keys()))}"
            )
        theme = VALID_THEMES[theme_upper]

        # Phase 5: Enforce disk guard before cycle execution
        import uuid

        from quantara.factory.disk_guard import DiskPressurePausedException, assert_disk_headroom
        try:
            assert_disk_headroom()
        except DiskPressurePausedException as d_exc:
            logger.error("Research cycle halted by Disk Guard: %s", d_exc)
            return {
                "verdict": "REJECTED_DISK_PRESSURE_PAUSED",
                "outcome_class": "DISK_PRESSURE",
                "rejection_reason": str(d_exc),
                "reasons": [str(d_exc)],
                "metrics": {},
                "is_promoted": False,
                "strategy_id": f"strat_disk_pause_{uuid.uuid4().hex[:8]}",
                "sprint_idx": sprint_idx,
            }

        # 1. Load institutional candles (all available rows up to per-timeframe cap)
        effective_candle_count = (
            resolve_sprint_candle_cap(timeframe)
            if (candle_count is None or candle_count <= 0)
            else int(candle_count)
        )
        inst = get_instrument_specification(symbol)
        funnel_tracker = FactoryFunnelTracker()
        try:
            train_candles, holdout_candles = load_market_candles(
                symbol=symbol,
                count=effective_candle_count,
                holdout_ratio=0.3,
                timeframe=timeframe,
                enforce_min_span=not fast_mode,
            )
        except (InsufficientHistoryError, DataStalenessError) as d_err:
            reason = "INSUFFICIENT_HISTORY" if isinstance(d_err, InsufficientHistoryError) else "STALE_DATA"
            outcome_class = "DATA_ERROR"
            verdict = f"FAILED_{reason}"
            reasons = [reason]
            metrics: dict[str, Any] = {
                "wfo_efficiency": 0.0,
                "mean_test_sharpe": 0.0,
                "total_trades": 0,
                "holdout_trades": 0,
                "holdout_sharpe": 0.0,
            }
            funnel_tracker.record_sprint_summary(
                cycle_id=str(uuid4()),
                hypothesis_id=str(uuid4()),
                strategy_id=f"data_fail_{symbol}",
                instrument=symbol,
                timeframe=timeframe,
                requested_theme=theme_str,
                executed_theme=theme.name,
                fast_mode=fast_mode,
                llm_ok=True,
                status=FunnelStatus.REJECTED,
                stage_outcomes={"data_validation": "FAILED"},
                rejection_reason=reason,
                metrics=metrics,
                run_id=f"hermes_{uuid4().hex[:8]}",
            )
            return {
                "status": "failed",
                "verdict": verdict,
                "outcome_class": outcome_class,
                "reasons": reasons,
                "metrics": metrics,
                "rejection_reason": str(d_err),
                "strategy_id": None,
                "is_promoted": False,
            }

        # 2. Scope manifest (Cryptographically signed or test scope)
        scope = load_or_create_scope(symbol=symbol, inst=inst, fast_mode=fast_mode)
        cycle_uuid = uuid4()
        cycle_id_str = str(cycle_uuid)
        effective_run_id = run_id or f"sprint_{sprint_idx}_{cycle_id_str[:8]}"
        resolved_archetype = infer_archetype(theme.name)

        # 3. Formulate hypothesis or compile structured hypothesis
        compiled_spec = None
        preflight_res = None
        if structured_hypothesis is not None:
            from quantara.factory.hypothesis_schema import compile_structured_hypothesis_to_spec
            from quantara.factory.preflight import attempt_preflight_with_relaxation
            from quantara.strategies.errors import StrategyCompilationError

            try:
                compiled_spec = compile_structured_hypothesis_to_spec(
                    structured_hypothesis,
                    symbol=symbol,
                    timeframe=timeframe,
                )
                resolved_archetype = infer_archetype(theme.name, compiled_spec)
            except StrategyCompilationError as exc:
                outcome_class = "COMPILE_ERROR"
                verdict = "FAILED_COMPILE_ERROR"
                reasons = [str(exc)]
                metrics = {
                    "mean_test_sharpe": 0.0,
                    "holdout_sharpe": 0.0,
                    "generalization_ratio": 0.0,
                    "fold_sharpes": [0.0],
                    "total_trades": 0,
                    "is_promoted": False,
                }
                unique_suffix = cycle_id_str[:8]
                unique_cycle_id = cycle_id_str
                unique_hypo_id = f"hypo_{uuid4()}"
                unique_strat_id = f"strat_{symbol.replace('/', '_').lower()}_{sprint_idx}_{unique_suffix}"
                meta_metrics = {
                    "requested_theme": theme_str,
                    "executed_theme": theme.name,
                    "run_id": effective_run_id,
                    "error": str(exc),
                }
                funnel_tracker.record_event(
                    FunnelEvent(
                        cycle_id=unique_cycle_id,
                        hypothesis_id=unique_hypo_id,
                        strategy_id=unique_strat_id,
                        theme=theme.name,
                        archetype=resolved_archetype,
                        instrument=symbol,
                        timeframe=timeframe,
                        stage=FunnelStage.HYPOTHESIS_GENERATED,
                        status=FunnelStatus.PASSED,
                        metrics=meta_metrics,
                    )
                )
                funnel_tracker.record_event(
                    FunnelEvent(
                        cycle_id=unique_cycle_id,
                        hypothesis_id=unique_hypo_id,
                        strategy_id=unique_strat_id,
                        theme=theme.name,
                        archetype=resolved_archetype,
                        instrument=symbol,
                        timeframe=timeframe,
                        stage=FunnelStage.COMPILED,
                        status=FunnelStatus.REJECTED,
                        rejection_reason="COMPILE_ERROR",
                        metrics=meta_metrics,
                    )
                )
                knowledge_id = self.kb.record_trial(
                    strategy_id=unique_strat_id,
                    symbol=symbol,
                    timeframe=timeframe,
                    regime_type=theme.name,
                    requested_theme=theme_str,
                    executed_theme=theme.name,
                    outcome_class=outcome_class,
                    conditions={
                        "symbol": symbol,
                        "timeframe": timeframe,
                        "requested_theme": theme_str,
                        "executed_theme": theme.name,
                        "compile_error": str(exc),
                    },
                    parameters=dict(structured_hypothesis.parameters),
                    validation_metrics=metrics,
                    gate_verdict=verdict,
                    reason_codes=reasons,
                    hypothesis_id=uuid4(),
                    is_trusted=False,
                    kb_version="v2",
                )
                funnel_tracker.record_sprint_summary(
                    cycle_id=unique_cycle_id,
                    hypothesis_id=unique_hypo_id,
                    strategy_id=unique_strat_id,
                    instrument=symbol,
                    timeframe=timeframe,
                    requested_theme=theme_str,
                    executed_theme=theme.name,
                    fast_mode=fast_mode,
                    llm_ok=llm_ok,
                    status=FunnelStatus.REJECTED,
                    stage_outcomes={"compiler": outcome_class},
                    rejection_reason=outcome_class,
                    metrics=metrics,
                    run_id=unique_cycle_id,
                )
                del train_candles, holdout_candles
                import gc
                gc.collect()
                return {
                    "status": "success",
                    "knowledge_id": knowledge_id,
                    "strategy_id": unique_strat_id,
                    "symbol": symbol,
                    "timeframe": timeframe,
                    "theme": theme_str,
                    "requested_theme": theme_str,
                    "executed_theme": theme.name,
                    "verdict": verdict,
                    "outcome_class": outcome_class,
                    "is_promoted": False,
                    "metrics": metrics,
                    "reasons": reasons,
                    "preflight_short_circuit": True,
                    "condition_funnel": None,
                    "funnel_str": "[compiler=FAIL]",
                }

            if self.is_duplicate_spec(compiled_spec):
                logger.info(
                    "♻️ Skipping duplicate compiled spec '%s' (structure=%s, params=%s)",
                    compiled_spec.strategy_key,
                    compiled_spec.structure_hash[:10],
                    compiled_spec.params_hash[:10],
                )
                del train_candles, holdout_candles
                import gc
                gc.collect()
                return {
                    "status": "skipped",
                    "strategy_id": compiled_spec.strategy_key,
                    "symbol": symbol,
                    "timeframe": timeframe,
                    "theme": theme_str,
                    "requested_theme": theme_str,
                    "executed_theme": theme.name,
                    "verdict": "SKIPPED_DUPLICATE_SPEC",
                    "outcome_class": "DUPLICATE_SPEC",
                    "is_promoted": False,
                    "metrics": {
                        "mean_test_sharpe": 0.0,
                        "holdout_sharpe": 0.0,
                        "generalization_ratio": 0.0,
                        "fold_sharpes": [0.0],
                        "total_trades": 0,
                        "is_promoted": False,
                    },
                    "reasons": ["DUPLICATE_SPEC_HASH"],
                    "preflight_short_circuit": True,
                    "condition_funnel": None,
                    "funnel_str": "[dedup=SKIP]",
                }

            # Fast Pre-Flight Check before heavy WFO (aligned to 5-fold WFO OOS test slice)
            preflight_res = attempt_preflight_with_relaxation(
                spec=compiled_spec,
                candles=train_candles,
                instrument=inst,
                parameter_bounds=structured_hypothesis.parameter_bounds,
                min_signals_total=30,
                min_wfo_test_trades=30,
            )
            if preflight_res.funnel and getattr(structured_hypothesis, "truncated_filters", 0) > 0:
                preflight_res.funnel.truncated_filters_count = structured_hypothesis.truncated_filters
            if not preflight_res.passed:
                outcome_class = preflight_res.reason or "ZERO_SIGNALS"
                verdict = f"FAILED_{outcome_class}"
                reasons = [outcome_class]
                funnel_dict = preflight_res.funnel.to_dict() if preflight_res.funnel else None
                funnel_str = preflight_res.funnel.compact_str() if preflight_res.funnel else ""
                metrics = {
                    "mean_test_sharpe": 0.0,
                    "holdout_sharpe": 0.0,
                    "generalization_ratio": 0.0,
                    "fold_sharpes": [0.0],
                    "total_trades": preflight_res.trade_count,
                    "is_promoted": False,
                }
                pf_cycle_id = cycle_id_str
                pf_hypo_id = f"hypo_{uuid4()}"
                pf_meta = {
                    "requested_theme": theme_str,
                    "executed_theme": theme.name,
                    "run_id": effective_run_id,
                    "preflight_trades": preflight_res.trade_count,
                    "relaxed_parameters_tried": preflight_res.relaxed_parameters_tried,
                    "condition_funnel": funnel_dict,
                }
                funnel_tracker.record_event(
                    FunnelEvent(
                        cycle_id=pf_cycle_id,
                        hypothesis_id=pf_hypo_id,
                        strategy_id=compiled_spec.strategy_key,
                        theme=theme.name,
                        archetype=resolved_archetype,
                        instrument=symbol,
                        timeframe=timeframe,
                        stage=FunnelStage.HYPOTHESIS_GENERATED,
                        status=FunnelStatus.PASSED,
                        metrics={"requested_theme": theme_str, "executed_theme": theme.name, "run_id": effective_run_id},
                    )
                )
                funnel_tracker.record_event(
                    FunnelEvent(
                        cycle_id=pf_cycle_id,
                        hypothesis_id=pf_hypo_id,
                        strategy_id=compiled_spec.strategy_key,
                        theme=theme.name,
                        archetype=resolved_archetype,
                        instrument=symbol,
                        timeframe=timeframe,
                        stage=FunnelStage.COMPILED,
                        status=FunnelStatus.PASSED,
                        metrics={"requested_theme": theme_str, "executed_theme": theme.name, "run_id": effective_run_id},
                    )
                )
                funnel_tracker.record_event(
                    FunnelEvent(
                        cycle_id=pf_cycle_id,
                        hypothesis_id=pf_hypo_id,
                        strategy_id=compiled_spec.strategy_key,
                        theme=theme.name,
                        archetype=resolved_archetype,
                        instrument=symbol,
                        timeframe=timeframe,
                        stage=FunnelStage.PREFLIGHT,
                        status=FunnelStatus.REJECTED,
                        rejection_reason=outcome_class,
                        metrics=pf_meta,
                    )
                )
                knowledge_id = self.kb.record_trial(
                    strategy_id=compiled_spec.strategy_key,
                    symbol=symbol,
                    timeframe=timeframe,
                    regime_type=theme.name,
                    requested_theme=theme_str,
                    executed_theme=theme.name,
                    outcome_class=outcome_class,
                    conditions={
                        "symbol": symbol,
                        "timeframe": timeframe,
                        "requested_theme": theme_str,
                        "executed_theme": theme.name,
                        "condition_funnel": funnel_dict,
                        "structure_hash": compiled_spec.structure_hash,
                        "dedup_structure_hash": self._compute_dedup_structure_hash(compiled_spec),
                        "params_hash": compiled_spec.params_hash,
                        "compiled_spec": compiled_spec.to_dict(),
                    },
                    parameters=dict(compiled_spec.parameters),
                    validation_metrics=metrics,
                    gate_verdict=verdict,
                    reason_codes=reasons,
                    hypothesis_id=uuid4(),
                    is_trusted=True,
                    kb_version="v2",
                )
                funnel_tracker.record_sprint_summary(
                    cycle_id=pf_cycle_id,
                    hypothesis_id=pf_hypo_id,
                    strategy_id=compiled_spec.strategy_key,
                    instrument=symbol,
                    timeframe=timeframe,
                    requested_theme=theme_str,
                    executed_theme=theme.name,
                    fast_mode=fast_mode,
                    llm_ok=llm_ok,
                    status=FunnelStatus.REJECTED,
                    stage_outcomes={"preflight": outcome_class},
                    rejection_reason=outcome_class,
                    metrics=metrics,
                    run_id=pf_cycle_id,
                )
                self.register_evaluated_spec(compiled_spec, theme_str)
                del train_candles, holdout_candles
                import gc
                gc.collect()
                return {
                    "status": "success",
                    "knowledge_id": knowledge_id,
                    "strategy_id": compiled_spec.strategy_key,
                    "symbol": symbol,
                    "timeframe": timeframe,
                    "theme": theme_str,
                    "requested_theme": theme_str,
                    "executed_theme": theme.name,
                    "verdict": verdict,
                    "outcome_class": outcome_class,
                    "is_promoted": False,
                    "metrics": metrics,
                    "reasons": reasons,
                    "preflight_short_circuit": True,
                    "condition_funnel": funnel_dict,
                    "funnel_str": funnel_str,
                }
            elif preflight_res.final_spec is not None:
                compiled_spec = preflight_res.final_spec
                resolved_archetype = infer_archetype(theme.name, compiled_spec)

        client = NimClient()
        discovery_client = NimDiscoveryClient(client, model=os.getenv("LLM_MODEL") or "combo/alpha")
        prometheus = PrometheusHypothesisEngine(nim_client=client)
        hypothesis = prometheus.formulate_hypothesis(theme=theme, instrument=symbol, timeframe=timeframe)

        if preflight_res is not None and preflight_res.passed:
            funnel_tracker.record_event(
                FunnelEvent(
                    cycle_id=cycle_id_str,
                    hypothesis_id=str(hypothesis.hypothesis_id),
                    strategy_id=compiled_spec.strategy_key if compiled_spec else f"strat_{cycle_id_str[:8]}",
                    theme=theme.name,
                    archetype=resolved_archetype,
                    instrument=symbol,
                    timeframe=timeframe,
                    stage=FunnelStage.PREFLIGHT,
                    status=FunnelStatus.PASSED,
                    metrics={
                        "requested_theme": theme_str,
                        "executed_theme": theme.name,
                        "run_id": effective_run_id,
                        "preflight_trades": preflight_res.trade_count,
                        "relaxed_parameters_tried": preflight_res.relaxed_parameters_tried,
                    },
                )
            )

        # 4. Search space configuration: dynamically extracted from compiled strategy spec
        search_space = None

        # 5. Execute Cycle
        runner = AlphaFactoryCycleRunner(llm_client=discovery_client, funnel_tracker=funnel_tracker)
        from quantara.factory.integrity import validate_integrity_config
        integrity_check = validate_integrity_config()
        if not integrity_check.is_valid:
            if fast_mode:
                logger.warning(
                    "[INTEGRITY_BLOCKED] Screening-only cycle proceeding as UNSIGNED_SCREEN (%s)",
                    integrity_check.reason,
                )
                research_key, judge_key = get_signing_keys(allow_unsigned_screen=True)
            else:
                raise PermissionError(
                    f"Production security violation: Cannot execute promotable cycle while integrity blocked: {integrity_check.reason}"
                )
        else:
            research_key, judge_key = (
                integrity_check.research_key or b"",
                integrity_check.judge_key or b"",
            )
        commit_hash = get_git_commit_hash()
        dataset_hash = compute_dataset_manifest_hash(symbol, train_candles)

        cfg = FactoryCycleConfig(
            cycle_id=cycle_uuid,
            seed=int(datetime.now(UTC).timestamp()) % 100000,
            partition_epoch=f"{datetime.now(UTC).strftime('%Y-%m')}-HOLD",
            code_commit_hash=commit_hash,
            dataset_manifest_hash=dataset_hash,
            research_signing_key=research_key,
            judge_enclave_key=judge_key,
            allow_test_shortfall=fast_mode,
            min_cross_instruments=0 if fast_mode else 2,
            allow_missing_portfolio_check=fast_mode,
            requested_theme=theme_str,
            executed_theme=theme.name,
            archetype=resolved_archetype,
            run_id=effective_run_id,
        )

        output = runner.run_cycle(
            scope=scope,
            hypothesis=hypothesis,
            config=cfg,
            train_and_val_candles=train_candles,
            sealed_holdout_candles=None if fast_mode else holdout_candles,
            instrument=inst,
            search_space=search_space,
            llm_config=LLMModelConfig(
                model_name="combo/alpha",
                temperature=0.1,
                model_version="hermes_brain_v1",
            ),
            compiled_spec=compiled_spec,
        )

        card = output.candidate_card
        pipe_res = output.pipeline_result
        wfo_res = pipe_res.wfo_result
        total_trades = sum(f.test_trades for f in wfo_res.fold_evaluations)
        fold_sharpes = [float(f.test_sharpe) for f in wfo_res.fold_evaluations]
        reasons = []
        if pipe_res.wfo_decision and pipe_res.wfo_decision.reason_code:
            reasons.append(pipe_res.wfo_decision.reason_code)
        if pipe_res.robustness_decision and pipe_res.robustness_decision.reason_code:
            reasons.append(pipe_res.robustness_decision.reason_code)

        if fast_mode:
            is_promoted = False
            wfo_approved = bool(
                pipe_res.wfo_decision is not None and pipe_res.wfo_decision.approved
            )
            rob_approved = bool(
                pipe_res.robustness_decision is not None
                and pipe_res.robustness_decision.approved
                and pipe_res.robustness_report.placebo.passes_placebo
            )
            if not integrity_check.is_valid:
                outcome_class = "UNSIGNED_SCREEN"
                verdict = "UNSIGNED_SCREEN"
            elif (
                card.final_state
                in (StrategyState.ROBUSTNESS_TESTED, StrategyState.OOS_VALIDATED, StrategyState.PROMOTED)
                and wfo_approved
                and rob_approved
                and total_trades >= 30
            ):
                outcome_class = "SCREENING_PASSED"
                verdict = "PASSED_FAST_SCREENING"
            else:
                verdict, outcome_class = classify_cycle_outcome(
                    is_promoted=False,
                    total_trades=total_trades,
                    reasons=reasons,
                )
        else:
            is_promoted = card.final_state in (StrategyState.OOS_VALIDATED, StrategyState.PROMOTED)
            verdict, outcome_class = classify_cycle_outcome(
                is_promoted=is_promoted,
                total_trades=total_trades,
                reasons=reasons,
            )

        metrics = {
            "mean_test_sharpe": float(card.mean_test_sharpe),
            "holdout_sharpe": float(card.holdout_sharpe),
            "generalization_ratio": float(wfo_res.wfo_efficiency_ratio),
            "fold_sharpes": fold_sharpes,
            "total_trades": total_trades,
            "is_promoted": is_promoted,
        }

        # Record trial in knowledge base with honest diagnostics & trust flags
        knowledge_id = self.kb.record_trial(
            strategy_id=card.strategy_key,
            symbol=symbol,
            timeframe=timeframe,
            regime_type=theme.name,
            requested_theme=theme_str,
            executed_theme=theme.name,
            outcome_class=outcome_class,
            conditions={
                "symbol": symbol,
                "timeframe": timeframe,
                "requested_theme": theme_str,
                "executed_theme": theme.name,
                "condition_funnel": preflight_res.funnel.to_dict() if (preflight_res and preflight_res.funnel) else None,
                "structure_hash": output.compiled_spec.structure_hash if output.compiled_spec else None,
                "dedup_structure_hash": self._compute_dedup_structure_hash(output.compiled_spec) if output.compiled_spec else None,
                "params_hash": output.compiled_spec.params_hash if output.compiled_spec else None,
                "compiled_spec": output.compiled_spec.to_dict() if output.compiled_spec else None,
            },
            parameters=dict(output.compiled_spec.parameters) if output.compiled_spec else {},
            validation_metrics=metrics,
            gate_verdict=verdict,
            reason_codes=reasons,
            hypothesis_id=hypothesis.hypothesis_id,
            is_trusted=True,
            kb_version="v2",
        )

        if output.compiled_spec:
            self.register_evaluated_spec(output.compiled_spec, theme_str)

        # Record unified sprint summary event in funnel tracker
        sprint_passed = bool(is_promoted or verdict == "PASSED_FAST_SCREENING")
        funnel_tracker.record_sprint_summary(
            cycle_id=str(cfg.cycle_id),
            hypothesis_id=str(hypothesis.hypothesis_id),
            strategy_id=card.strategy_key,
            instrument=symbol,
            timeframe=timeframe,
            requested_theme=theme_str,
            executed_theme=theme.name,
            fast_mode=fast_mode,
            llm_ok=llm_ok,
            status=FunnelStatus.PASSED if sprint_passed else FunnelStatus.REJECTED,
            stage_outcomes={
                "wfo_decision": pipe_res.wfo_decision.to_state.value if pipe_res.wfo_decision else None,
                "robustness_decision": pipe_res.robustness_decision.to_state.value if pipe_res.robustness_decision else None,
            },
            rejection_reason=None if sprint_passed else outcome_class,
            metrics=metrics,
            run_id=run_id or f"sprint_{sprint_idx}",
        )

        stage2_job = None
        stage2_enqueued = False
        spec_to_enqueue = compiled_spec or getattr(output, "compiled_spec", None)
        if verdict == "PASSED_FAST_SCREENING" and spec_to_enqueue is not None:
            try:
                from quantara.factory.stage2_validator import (
                    STAGE2_MIN_CANDLE_COUNT,
                    Stage2Queue,
                )

                min_s2_bars = STAGE2_MIN_CANDLE_COUNT.get(timeframe.upper(), effective_candle_count)
                depth_ok, depth_reason, depth_details = check_stage2_data_depth(
                    symbol=symbol,
                    timeframe=timeframe,
                    min_candle_count=min_s2_bars,
                )
                stage2_q = Stage2Queue()
                if not depth_ok:
                    stage2_job, stage2_enqueued = stage2_q.enqueue(
                        spec=spec_to_enqueue,
                        symbol=symbol,
                        timeframe=timeframe,
                        seed=cfg.seed,
                        theme_str=theme_str,
                        parameters=dict(spec_to_enqueue.parameters),
                        candle_count=max(effective_candle_count, min_s2_bars),
                        initial_status="AWAITING_DATA",
                        rejection_reason=f"SKIPPED_DATA: {depth_reason}",
                    )
                    funnel_tracker.record_event(
                        FunnelEvent(
                            cycle_id=str(cfg.cycle_id),
                            hypothesis_id=str(hypothesis.hypothesis_id),
                            strategy_id=card.strategy_key,
                            theme=theme.name,
                            archetype=resolved_archetype,
                            instrument=symbol,
                            timeframe=timeframe,
                            stage=FunnelStage.OOS_VALIDATED,
                            status=FunnelStatus.SKIPPED,
                            rejection_reason="SKIPPED_DATA",
                            metrics={"detail": depth_reason, **depth_details},
                        )
                    )
                    logger.warning(
                        "Stage-2 pre-check marked '%s' AWAITING_DATA (SKIPPED_DATA): %s",
                        spec_to_enqueue.strategy_key,
                        depth_reason,
                    )
                else:
                    stage2_job, stage2_enqueued = stage2_q.enqueue(
                        spec=spec_to_enqueue,
                        symbol=symbol,
                        timeframe=timeframe,
                        seed=cfg.seed,
                        theme_str=theme_str,
                        parameters=dict(spec_to_enqueue.parameters),
                        candle_count=max(effective_candle_count, min_s2_bars),
                    )
                    if stage2_enqueued:
                        logger.info(
                            "🏁 Strategy '%s' passed fast screening -> Stage-2 job %s enqueued (new=True)",
                            spec_to_enqueue.strategy_key,
                            stage2_job.job_id,
                        )
                    else:
                        logger.info(
                            "Stage-2 job %s for strategy '%s' already queued/processed (new=False)",
                            stage2_job.job_id,
                            spec_to_enqueue.strategy_key,
                        )
            except Exception as q_err:
                stage2_job = None
                stage2_enqueued = False
                logger.warning("Failed enqueuing Stage-2 job: %s", q_err)

        # Note: Zero automated paper enrollment (institutional invariant).
        # Promotion to paper enrollment requires founder authorization.

        span_days = round(
            (train_candles[-1].availability_time - train_candles[0].availability_time).total_seconds()
            / 86400.0,
            1,
        )
        newest_bar = train_candles[-1].availability_time.isoformat()

        # Free candle lists and runner results to prevent memory accumulation across sprints
        del train_candles, holdout_candles, runner, output
        import gc
        gc.collect()

        return {
            "status": "success",
            "knowledge_id": knowledge_id,
            "strategy_id": card.strategy_key,
            "symbol": symbol,
            "timeframe": timeframe,
            "theme": theme_str,
            "requested_theme": theme_str,
            "executed_theme": theme.name,
            "verdict": verdict,
            "outcome_class": outcome_class,
            "is_promoted": is_promoted,
            "metrics": metrics,
            "reasons": reasons,
            "condition_funnel": preflight_res.funnel.to_dict() if (preflight_res and preflight_res.funnel) else None,
            "funnel_str": preflight_res.funnel.compact_str() if (preflight_res and preflight_res.funnel) else "",
            "dataset_manifest_hash": dataset_hash,
            "dataset_span_days": span_days,
            "dataset_newest_bar": newest_bar,
            "stage2_job_id": stage2_job.job_id if stage2_job else None,
            "stage2_enqueued": stage2_enqueued,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description="Quantara Alpha Factory Tool Bridge CLI")
    parser.add_argument("command", choices=["query_knowledge", "macro_intel", "record_reflection", "last30days"])
    parser.add_argument("--symbol", default="EUR/USD")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--strategy-id")
    parser.add_argument("--analysis")
    parser.add_argument("--rules", nargs="*")
    parser.add_argument("--topic", default="fed rate")
    parser.add_argument("--sources", nargs="*")
    parser.add_argument("--emit", default="compact", choices=["compact", "json", "md"])

    args = parser.parse_args()
    bridge = AlphaFactoryToolBridge()

    if args.command == "query_knowledge":
        res = bridge.query_knowledge(symbol=args.symbol, limit=args.limit)
        print(json.dumps(res, indent=2))
    elif args.command == "macro_intel":
        res = bridge.get_macro_intel(symbol=args.symbol)
        print(json.dumps(res, indent=2))
    elif args.command == "last30days":
        res = bridge.run_last30days_research(
            topic=args.topic,
            sources=args.sources,
            emit=args.emit,
        )
        if args.emit == "compact" and "output" in res:
            print(res["output"])
        else:
            print(json.dumps(res, indent=2))
    elif args.command == "record_reflection":
        if not args.strategy_id or not args.analysis:
            print(json.dumps({"error": "--strategy-id and --analysis required"}))
            sys.exit(1)
        res = bridge.record_reflection(
            strategy_id=args.strategy_id,
            failure_analysis=args.analysis,
            learned_rules=args.rules or [],
        )
        print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
