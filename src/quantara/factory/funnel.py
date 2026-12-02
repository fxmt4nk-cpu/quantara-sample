"""Quantara Alpha Factory Funnel Observability & Telemetry (Phase 3).

Tracks every cycle's progression and outcomes across the full 10-stage funnel:
HYPOTHESIS_GENERATED -> COMPILED -> WFO_PASS -> PLACEBO_PASS ->
CROSS_INSTRUMENT_PASS -> PORTFOLIO_PASS -> HOLDOUT_PASS ->
OOS_VALIDATED -> FORWARD_SOAK -> GRADUATED.

Persists append-only telemetry in PostgreSQL (registry.factory_funnel_events)
and provides rolling statistics, rejection frequency, and formatting for
Discord and MCP interfaces.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from sqlalchemy import Engine, text

if TYPE_CHECKING:
    from quantara.factory.types import FactoryCycleOutput

logger = logging.getLogger(__name__)

__all__ = [
    "FactoryFunnelTracker",
    "FunnelEvent",
    "FunnelStage",
    "FunnelStatus",
    "infer_archetype",
]


def infer_archetype(theme_str: str | None, spec: Any = None) -> str:
    """Infer a canonical non-empty strategy archetype from theme name or StrategySpec inputs."""
    raw = (theme_str or "").strip().upper()
    if raw and raw not in {"COMBINATOR", "UNKNOWN", "STRUCTURED_HYPOTHESIS"}:
        if any(tok in raw for tok in ("TREND", "PULLBACK", "CONTINUATION", "EMA", "MOMENTUM")):
            return "TREND_FOLLOWING"
        if any(tok in raw for tok in ("REVERSION", "FADE", "ASIAN", "EXHAUSTION", "ARLF", "RSI")):
            return "MEAN_REVERSION"
        if any(tok in raw for tok in ("VOLATILITY", "EXPANSION", "BREAKOUT", "ORB", "DONCHIAN")):
            return "VOLATILITY_BREAKOUT"
        if any(tok in raw for tok in ("SWEEP", "LIQUIDITY")):
            return "LIQUIDITY_SWEEP"
        if "CARRY" in raw:
            return "CARRY"
        return "SYSTEMATIC"

    if spec is not None and getattr(spec, "inputs", None):
        feats = " ".join(str(getattr(inp, "feature", "")).lower() for inp in spec.inputs)
        if any(k in feats for k in ("asian_range", "bollinger", "rsi")):
            return "MEAN_REVERSION"
        if any(k in feats for k in ("donchian", "keltner", "atr")):
            return "VOLATILITY_BREAKOUT"
        if any(k in feats for k in ("ema", "sma", "macd", "adx")):
            return "TREND_FOLLOWING"
    return "SYSTEMATIC"


class FunnelStage(StrEnum):
    HYPOTHESIS_GENERATED = "HYPOTHESIS_GENERATED"
    COMPILED = "COMPILED"
    PREFLIGHT = "PREFLIGHT"
    WFO_PASS = "WFO_PASS"
    PLACEBO_PASS = "PLACEBO_PASS"
    CROSS_INSTRUMENT_PASS = "CROSS_INSTRUMENT_PASS"
    PORTFOLIO_PASS = "PORTFOLIO_PASS"
    HOLDOUT_PASS = "HOLDOUT_PASS"
    OOS_VALIDATED = "OOS_VALIDATED"
    FORWARD_SOAK = "FORWARD_SOAK"
    GRADUATED = "GRADUATED"
    RESEARCH_SPRINT = "RESEARCH_SPRINT"


class FunnelStatus(StrEnum):
    PASSED = "PASSED"
    REJECTED = "REJECTED"
    SKIPPED = "SKIPPED"
    ERROR = "ERROR"


@dataclass(slots=True)
class FunnelEvent:
    cycle_id: str
    hypothesis_id: str
    strategy_id: str
    theme: str
    archetype: str
    instrument: str
    stage: FunnelStage
    status: FunnelStatus
    timeframe: str = "M15"
    rejection_reason: str | None = None
    metrics: dict[str, Any] = field(default_factory=dict)
    event_id: UUID = field(default_factory=uuid4)
    recorded_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": str(self.event_id),
            "cycle_id": self.cycle_id,
            "hypothesis_id": self.hypothesis_id,
            "strategy_id": self.strategy_id,
            "theme": self.theme,
            "archetype": self.archetype,
            "instrument": self.instrument,
            "timeframe": self.timeframe,
            "stage": self.stage.value,
            "status": self.status.value,
            "rejection_reason": self.rejection_reason,
            "metrics": self.metrics,
            "recorded_at": self.recorded_at.isoformat(),
        }


class FactoryFunnelTracker:
    """Manages append-only persistence and aggregation of Alpha Factory funnel metrics."""

    def __init__(self, engine: Engine | None = None) -> None:
        self._engine = engine

    def _get_engine(self) -> Engine:
        if self._engine is None:
            from quantara.database import create_database_engine

            self._engine = create_database_engine()
        return self._engine

    def record_event(self, event: FunnelEvent) -> None:
        """Persist a single funnel event into registry.factory_funnel_events."""
        engine = self._get_engine()
        stmt = text(
            """
            INSERT INTO registry.factory_funnel_events (
                event_id, cycle_id, hypothesis_id, strategy_id,
                theme, archetype, instrument, timeframe,
                stage, status, rejection_reason, metrics_json, recorded_at
            ) VALUES (
                :event_id, :cycle_id, :hypothesis_id, :strategy_id,
                :theme, :archetype, :instrument, :timeframe,
                :stage, :status, :rejection_reason, :metrics_json, :recorded_at
            )
            """
        )

        def _clean_metrics(m: dict[str, Any]) -> dict[str, Any]:
            cleaned = {}
            for k, v in m.items():
                if isinstance(v, (Decimal, datetime, UUID)):
                    cleaned[k] = str(v)
                else:
                    cleaned[k] = v
            return cleaned

        try:
            with engine.begin() as conn:
                conn.execute(
                    stmt,
                    {
                        "event_id": event.event_id,
                        "cycle_id": event.cycle_id,
                        "hypothesis_id": event.hypothesis_id,
                        "strategy_id": event.strategy_id,
                        "theme": event.theme,
                        "archetype": event.archetype,
                        "instrument": event.instrument,
                        "timeframe": event.timeframe,
                        "stage": event.stage.value,
                        "status": event.status.value,
                        "rejection_reason": event.rejection_reason,
                        "metrics_json": json.dumps(_clean_metrics(event.metrics)),
                        "recorded_at": event.recorded_at,
                    },
                )
        except Exception as e:
            logger.error("Failed to record funnel event: %s", e)

    def record_cycle_events(
        self,
        output: FactoryCycleOutput,
        rejection_reason: str | None = None,
        is_fast_mode: bool | None = None,
        *,
        requested_theme: str | None = None,
        executed_theme: str | None = None,
        archetype: str | None = None,
        run_id: str | None = None,
    ) -> list[FunnelEvent]:
        """Deconstruct cycle outcome into discrete funnel events and record them."""
        events: list[FunnelEvent] = []
        cycle_id = str(output.cycle_id)
        hypo = output.hypothesis
        hypo_id = str(hypo.hypothesis_id)
        spec = output.compiled_spec
        strat_id = spec.strategy_id if spec else f"strat_{hypo_id[:8]}"
        cfg = getattr(output, "config", None)
        eff_run_id = run_id or (getattr(cfg, "run_id", None) if cfg else None) or cycle_id

        # Ground truth instrument from strategy specification universe
        inst_spec = "EUR/USD"
        if spec and hasattr(spec, "universe"):
            prim_sym = getattr(spec.universe, "primary_symbol", None)
            if isinstance(prim_sym, str) and prim_sym:
                inst_spec = prim_sym
            elif getattr(spec.universe, "instruments", None) and len(spec.universe.instruments) > 0:
                inst_spec = spec.universe.instruments[0]
        elif output.scope.allowed_instruments:
            inst_spec = output.scope.allowed_instruments[0]

        # Ground truth theme (requested vs executed) and canonical archetype (never 'combinator'/'unknown')
        req_theme = (
            requested_theme
            or (getattr(cfg, "requested_theme", None) if cfg else None)
            or (spec.parameters.get("requested_theme") if spec and isinstance(getattr(spec, "parameters", None), dict) else None)
        )
        pm = getattr(output, "prompt_manifest", None)
        pm_theme = getattr(pm, "theme", None) if pm is not None else None
        hypo_theme = getattr(hypo, "theme", None)
        theme = (
            executed_theme
            or (getattr(cfg, "executed_theme", None) if cfg else None)
            or (str(pm_theme) if pm_theme else None)
            or (
                str(spec.parameters["theme"])
                if spec and isinstance(getattr(spec, "parameters", None), dict) and spec.parameters.get("theme")
                else None
            )
            or (str(hypo_theme) if hypo_theme else None)
        )
        if not theme and isinstance(getattr(hypo, "title", None), str) and "[" in hypo.title:
            candidate_theme = hypo.title.split("[", 1)[0].strip()
            if candidate_theme:
                theme = candidate_theme
        if not theme and req_theme:
            theme = str(req_theme)
        if not theme:
            theme = "SYSTEMATIC"
        if not req_theme:
            req_theme = theme

        pm_archetype = getattr(pm, "archetype", None) if pm is not None else None
        cand_archetype = (
            archetype
            or (getattr(cfg, "archetype", None) if cfg else None)
            or (str(pm_archetype) if pm_archetype else None)
            or (
                str(spec.parameters["archetype"])
                if spec and isinstance(getattr(spec, "parameters", None), dict) and spec.parameters.get("archetype")
                else None
            )
        )
        if not cand_archetype or str(cand_archetype).strip().lower() in {"unknown", "structured_hypothesis", ""}:
            resolved_archetype = infer_archetype(theme, spec)
        else:
            resolved_archetype = str(cand_archetype)
        archetype = resolved_archetype

        base_meta = {
            "requested_theme": str(req_theme),
            "executed_theme": str(theme),
            "run_id": str(eff_run_id),
        }

        timeframe = output.scope.allowed_timeframes[0] if output.scope.allowed_timeframes else "M15"

        # Detect fast screening mode only from scope placebo budget when not explicitly passed
        if is_fast_mode is None:
            is_fast_mode = output.scope.min_placebo_trials < 1000

        # 1. Hypothesis Generated
        events.append(
            FunnelEvent(
                cycle_id=cycle_id,
                hypothesis_id=hypo_id,
                strategy_id=strat_id,
                theme=theme,
                archetype=archetype,
                instrument=inst_spec,
                timeframe=timeframe,
                stage=FunnelStage.HYPOTHESIS_GENERATED,
                status=FunnelStatus.PASSED,
                metrics=dict(base_meta),
            )
        )

        # 2. Spec Compiled
        events.append(
            FunnelEvent(
                cycle_id=cycle_id,
                hypothesis_id=hypo_id,
                strategy_id=strat_id,
                theme=theme,
                archetype=archetype,
                instrument=inst_spec,
                timeframe=timeframe,
                stage=FunnelStage.COMPILED,
                status=FunnelStatus.PASSED,
                metrics=dict(base_meta),
            )
        )

        # 3. WFO evaluation
        pipe = output.pipeline_result
        card = output.candidate_card
        wfo_passed = pipe.wfo_result.passes_walk_forward and pipe.wfo_result.mean_test_sharpe > Decimal("0")
        wfo_metrics = {
            **base_meta,
            "mean_test_sharpe": pipe.wfo_result.mean_test_sharpe,
            "wfo_efficiency_ratio": pipe.wfo_result.wfo_efficiency_ratio,
            "folds": pipe.wfo_result.num_folds,
            "total_test_trades": pipe.wfo_result.total_test_trades,
        }
        events.append(
            FunnelEvent(
                cycle_id=cycle_id,
                hypothesis_id=hypo_id,
                strategy_id=strat_id,
                theme=theme,
                archetype=archetype,
                instrument=inst_spec,
                timeframe=timeframe,
                stage=FunnelStage.WFO_PASS,
                status=FunnelStatus.PASSED if wfo_passed else FunnelStatus.REJECTED,
                rejection_reason="WFO_DECAY_FAILED" if not wfo_passed else None,
                metrics=wfo_metrics,
            )
        )

        def _finalize(evs: list[FunnelEvent]) -> list[FunnelEvent]:
            for ev in evs:
                for k, v in base_meta.items():
                    ev.metrics.setdefault(k, v)
                self.record_event(ev)
            return evs

        if not wfo_passed:
            return _finalize(events)

        # 4. Placebo Test
        placebo_passed = pipe.robustness_report.placebo.passes_placebo
        events.append(
            FunnelEvent(
                cycle_id=cycle_id,
                hypothesis_id=hypo_id,
                strategy_id=strat_id,
                theme=theme,
                archetype=archetype,
                instrument=inst_spec,
                timeframe=timeframe,
                stage=FunnelStage.PLACEBO_PASS,
                status=FunnelStatus.PASSED if placebo_passed else FunnelStatus.REJECTED,
                rejection_reason="PLACEBO_TEST_FAILED" if not placebo_passed else None,
            )
        )

        if not placebo_passed:
            return _finalize(events)

        # 5. Cross-Instrument Pass
        if is_fast_mode:
            events.append(
                FunnelEvent(
                    cycle_id=cycle_id,
                    hypothesis_id=hypo_id,
                    strategy_id=strat_id,
                    theme=theme,
                    archetype=archetype,
                    instrument=inst_spec,
                    timeframe=timeframe,
                    stage=FunnelStage.CROSS_INSTRUMENT_PASS,
                    status=FunnelStatus.SKIPPED,
                    rejection_reason=None,
                    metrics={"note": "Deferred to Stage-2 full validation"},
                )
            )
        else:
            cross_passed = len(card.cross_instrument_sharpes) >= 2 and all(
                s >= Decimal("0.5") for _, s in card.cross_instrument_sharpes
            )
            events.append(
                FunnelEvent(
                    cycle_id=cycle_id,
                    hypothesis_id=hypo_id,
                    strategy_id=strat_id,
                    theme=theme,
                    archetype=archetype,
                    instrument=inst_spec,
                    timeframe=timeframe,
                    stage=FunnelStage.CROSS_INSTRUMENT_PASS,
                    status=FunnelStatus.PASSED if cross_passed else FunnelStatus.REJECTED,
                    rejection_reason="CROSS_INSTRUMENT_FAIL_CLOSED" if not cross_passed else None,
                    metrics={"cross_sharpes": dict(card.cross_instrument_sharpes)},
                )
            )

        # 6. Portfolio Marginal Contribution
        if is_fast_mode:
            events.append(
                FunnelEvent(
                    cycle_id=cycle_id,
                    hypothesis_id=hypo_id,
                    strategy_id=strat_id,
                    theme=theme,
                    archetype=archetype,
                    instrument=inst_spec,
                    timeframe=timeframe,
                    stage=FunnelStage.PORTFOLIO_PASS,
                    status=FunnelStatus.SKIPPED,
                    rejection_reason=None,
                    metrics={"note": "Deferred to Stage-2 full validation"},
                )
            )
        else:
            port_passed = card.portfolio_correlation is not None and card.portfolio_correlation < Decimal("0.60")
            events.append(
                FunnelEvent(
                    cycle_id=cycle_id,
                    hypothesis_id=hypo_id,
                    strategy_id=strat_id,
                    theme=theme,
                    archetype=archetype,
                    instrument=inst_spec,
                    timeframe=timeframe,
                    stage=FunnelStage.PORTFOLIO_PASS,
                    status=FunnelStatus.PASSED if port_passed else FunnelStatus.REJECTED,
                    rejection_reason="PORTFOLIO_CORRELATION_TOO_HIGH" if not port_passed else None,
                    metrics={"portfolio_correlation": card.portfolio_correlation or Decimal("0")},
                )
            )

        # 7. Holdout Pass
        if is_fast_mode:
            events.append(
                FunnelEvent(
                    cycle_id=cycle_id,
                    hypothesis_id=hypo_id,
                    strategy_id=strat_id,
                    theme=theme,
                    archetype=archetype,
                    instrument=inst_spec,
                    timeframe=timeframe,
                    stage=FunnelStage.HOLDOUT_PASS,
                    status=FunnelStatus.SKIPPED,
                    rejection_reason=None,
                    metrics={"note": "Sealed holdout isolated; evaluated in Stage-2"},
                )
            )
        else:
            holdout_passed = card.holdout_trades > 0 and card.holdout_sharpe > Decimal("0")
            events.append(
                FunnelEvent(
                    cycle_id=cycle_id,
                    hypothesis_id=hypo_id,
                    strategy_id=strat_id,
                    theme=theme,
                    archetype=archetype,
                    instrument=inst_spec,
                    timeframe=timeframe,
                    stage=FunnelStage.HOLDOUT_PASS,
                    status=FunnelStatus.PASSED if holdout_passed else FunnelStatus.REJECTED,
                    rejection_reason="HOLDOUT_NOT_EVALUATED_OR_FAILED" if not holdout_passed else None,
                    metrics={"holdout_sharpe": card.holdout_sharpe, "holdout_trades": card.holdout_trades},
                )
            )

        # 8. OOS_VALIDATED
        if is_fast_mode:
            events.append(
                FunnelEvent(
                    cycle_id=cycle_id,
                    hypothesis_id=hypo_id,
                    strategy_id=strat_id,
                    theme=theme,
                    archetype=archetype,
                    instrument=inst_spec,
                    timeframe=timeframe,
                    stage=FunnelStage.OOS_VALIDATED,
                    status=FunnelStatus.SKIPPED,
                    rejection_reason=None,
                    metrics={"note": "Fast screening completed; pending Stage-2 full validation"},
                )
            )
        else:
            oos_passed = str(card.final_state).upper().endswith("OOS_VALIDATED") or str(card.final_state).upper().endswith("PROMOTED")
            events.append(
                FunnelEvent(
                    cycle_id=cycle_id,
                    hypothesis_id=hypo_id,
                    strategy_id=strat_id,
                    theme=theme,
                    archetype=archetype,
                    instrument=inst_spec,
                    timeframe=timeframe,
                    stage=FunnelStage.OOS_VALIDATED,
                    status=FunnelStatus.PASSED if oos_passed else FunnelStatus.REJECTED,
                    rejection_reason=rejection_reason if not oos_passed else None,
                    metrics={
                        "deflated_sharpe": card.deflated_sharpe,
                        "sharpe_confidence_lower": card.sharpe_confidence_lower,
                        "cost_stress_expectancy_1_5x": card.cost_stress_expectancy_1_5x,
                    },
                )
            )

        return _finalize(events)

    def record_sprint_summary(
        self,
        cycle_id: str,
        hypothesis_id: str,
        strategy_id: str,
        instrument: str,
        timeframe: str,
        requested_theme: str,
        executed_theme: str,
        fast_mode: bool,
        llm_ok: bool,
        status: FunnelStatus,
        stage_outcomes: dict[str, Any] | None = None,
        rejection_reason: str | None = None,
        metrics: dict[str, Any] | None = None,
        run_id: str | None = None,
    ) -> FunnelEvent:
        """Persist a unified research sprint summary event capturing stage outcomes and flags."""
        sprint_metrics = dict(metrics or {})
        sprint_metrics.update({
            "run_id": run_id or cycle_id,
            "requested_theme": requested_theme,
            "executed_theme": executed_theme,
            "fast_mode": fast_mode,
            "llm_ok": llm_ok,
            "stage_outcomes": stage_outcomes or {},
        })

        event = FunnelEvent(
            cycle_id=cycle_id,
            hypothesis_id=hypothesis_id,
            strategy_id=strategy_id,
            theme=executed_theme,
            archetype=infer_archetype(executed_theme),
            instrument=instrument,
            timeframe=timeframe,
            stage=FunnelStage.RESEARCH_SPRINT,
            status=status,
            rejection_reason=rejection_reason,
            metrics=sprint_metrics,
        )
        self.record_event(event)
        return event

    def get_rolling_stats(self, days: int = 30) -> dict[str, Any]:
        """Aggregate rolling pass rates, rejection counts, and trends."""
        engine = self._get_engine()
        now = datetime.now(UTC)
        window_days = max(1, days)
        since_window = now - timedelta(days=window_days)
        since_30d = now - timedelta(days=30)
        since_7d = now - timedelta(days=7)
        since_24h = now - timedelta(hours=24)

        stage_query = text(
            """
            SELECT stage, status, COUNT(*)
            FROM registry.factory_funnel_events
            WHERE recorded_at >= :since
            GROUP BY stage, status
            """
        )

        theme_query = text(
            """
            SELECT theme, stage, status, COUNT(*)
            FROM registry.factory_funnel_events
            WHERE recorded_at >= :since
            GROUP BY theme, stage, status
            """
        )

        instrument_query = text(
            """
            SELECT instrument, stage, status, COUNT(*)
            FROM registry.factory_funnel_events
            WHERE recorded_at >= :since
            GROUP BY instrument, stage, status
            """
        )

        archetype_query = text(
            """
            SELECT archetype, stage, status, COUNT(*)
            FROM registry.factory_funnel_events
            WHERE recorded_at >= :since
            GROUP BY archetype, stage, status
            """
        )

        rejection_query = text(
            """
            SELECT rejection_reason, COUNT(*) as cnt
            FROM registry.factory_funnel_events
            WHERE recorded_at >= :since AND rejection_reason IS NOT NULL AND rejection_reason != ''
            GROUP BY rejection_reason
            ORDER BY cnt DESC
            LIMIT 10
            """
        )

        cycles_count_query = text(
            """
            SELECT COUNT(DISTINCT cycle_id)
            FROM registry.factory_funnel_events
            WHERE recorded_at >= :since
            """
        )

        try:
            with engine.connect() as conn:
                stage_rows = conn.execute(stage_query, {"since": since_window}).fetchall()
                theme_rows = conn.execute(theme_query, {"since": since_window}).fetchall()
                inst_rows = conn.execute(instrument_query, {"since": since_window}).fetchall()
                arch_rows = conn.execute(archetype_query, {"since": since_window}).fetchall()
                rejection_rows = conn.execute(rejection_query, {"since": since_window}).fetchall()
                total_cycles_window = conn.execute(cycles_count_query, {"since": since_window}).scalar() or 0
                total_cycles_30d = conn.execute(cycles_count_query, {"since": since_30d}).scalar() or 0
                total_cycles_7d = conn.execute(cycles_count_query, {"since": since_7d}).scalar() or 0
                total_cycles_24h = conn.execute(cycles_count_query, {"since": since_24h}).scalar() or 0

                # Strictly enforce mathematical superset invariant: 30d >= 7d >= 24h
                total_cycles_7d = max(total_cycles_7d, total_cycles_24h)
                total_cycles_30d = max(total_cycles_30d, total_cycles_7d)
                if window_days >= 30:
                    total_cycles_window = max(total_cycles_window, total_cycles_30d)
                elif window_days >= 7:
                    total_cycles_window = max(total_cycles_window, total_cycles_7d)
                elif window_days >= 1:
                    total_cycles_window = max(total_cycles_window, total_cycles_24h)

                # 7d vs 30d OOS_VALIDATED counts
                oos_7d = conn.execute(
                    text("SELECT COUNT(*) FROM registry.factory_funnel_events WHERE stage = 'OOS_VALIDATED' AND status = 'PASSED' AND recorded_at >= :since"),
                    {"since": since_7d},
                ).scalar() or 0
                oos_30d = conn.execute(
                    text("SELECT COUNT(*) FROM registry.factory_funnel_events WHERE stage = 'OOS_VALIDATED' AND status = 'PASSED' AND recorded_at >= :since"),
                    {"since": since_30d},
                ).scalar() or 0
                oos_30d = max(oos_30d, oos_7d)
        except Exception as e:
            logger.error("Failed to query funnel statistics: %s", e)
            return {
                "days": days,
                "total_cycles": 0,
                "total_cycles_30d": 0,
                "total_cycles_7d": 0,
                "total_cycles_24h": 0,
                "oos_validated_30d": 0,
                "oos_validated_7d": 0,
                "stages": {},
                "themes": {},
                "instruments": {},
                "archetypes": {},
                "top_rejections": [],
                "pass_rate_7d": 0.0,
                "pass_rate_30d": 0.0,
            }

        # Aggregate stages (passed + rejected + skipped + error == total)
        stages: dict[str, dict[str, Any]] = {}
        for r in stage_rows:
            stg, stat, cnt = r[0], r[1], r[2]
            if stg not in stages:
                stages[stg] = {"passed": 0, "rejected": 0, "skipped": 0, "error": 0, "total": 0}
            if stat == "PASSED":
                stages[stg]["passed"] += cnt
            elif stat == "REJECTED":
                stages[stg]["rejected"] += cnt
            elif stat == "ERROR":
                stages[stg]["error"] += cnt
            else:
                stages[stg]["skipped"] += cnt
            stages[stg]["total"] += cnt

        for stg_data in stages.values():
            tot = stg_data["total"]
            evaluated = stg_data["passed"] + stg_data["rejected"]
            stg_data["evaluated"] = evaluated
            stg_data["pass_rate_pct"] = round((stg_data["passed"] / tot * 100), 1) if tot > 0 else 0.0
            stg_data["evaluated_pass_rate_pct"] = (
                round((stg_data["passed"] / evaluated * 100), 1) if evaluated > 0 else 0.0
            )

        # Aggregate themes
        themes: dict[str, dict[str, Any]] = {}
        for r in theme_rows:
            thm, stg, stat, cnt = r[0], r[1], r[2], r[3]
            if thm not in themes:
                themes[thm] = {"total_hypotheses": 0, "oos_validated": 0}
            if stg == "HYPOTHESIS_GENERATED":
                themes[thm]["total_hypotheses"] += cnt
            if stg == "OOS_VALIDATED" and stat == "PASSED":
                themes[thm]["oos_validated"] += cnt

        for thm_data in themes.values():
            tot = thm_data["total_hypotheses"]
            thm_data["pass_rate_pct"] = round((thm_data["oos_validated"] / tot * 100), 1) if tot > 0 else 0.0

        # Aggregate instruments
        instruments: dict[str, dict[str, Any]] = {}
        for r in inst_rows:
            inst, stg, stat, cnt = r[0], r[1], r[2], r[3]
            if inst not in instruments:
                instruments[inst] = {"total_hypotheses": 0, "oos_validated": 0}
            if stg == "HYPOTHESIS_GENERATED":
                instruments[inst]["total_hypotheses"] += cnt
            if stg == "OOS_VALIDATED" and stat == "PASSED":
                instruments[inst]["oos_validated"] += cnt

        for inst_data in instruments.values():
            tot = inst_data["total_hypotheses"]
            inst_data["pass_rate_pct"] = round((inst_data["oos_validated"] / tot * 100), 1) if tot > 0 else 0.0

        # Aggregate archetypes
        archetypes: dict[str, dict[str, Any]] = {}
        for r in arch_rows:
            arch, stg, stat, cnt = r[0], r[1], r[2], r[3]
            if arch not in archetypes:
                archetypes[arch] = {"total_hypotheses": 0, "oos_validated": 0}
            if stg == "HYPOTHESIS_GENERATED":
                archetypes[arch]["total_hypotheses"] += cnt
            if stg == "OOS_VALIDATED" and stat == "PASSED":
                archetypes[arch]["oos_validated"] += cnt

        for arch_data in archetypes.values():
            tot = arch_data["total_hypotheses"]
            arch_data["pass_rate_pct"] = round((arch_data["oos_validated"] / tot * 100), 1) if tot > 0 else 0.0

        # Top rejection reasons
        top_rejections = [{"reason": r[0], "count": r[1]} for r in rejection_rows]
        llm_json_truncated_count = sum(r[1] for r in rejection_rows if r[0] == "LLM_JSON_TRUNCATED")

        pass_rate_7d = round((oos_7d / total_cycles_7d * 100), 1) if total_cycles_7d > 0 else 0.0
        pass_rate_30d = round((oos_30d / total_cycles_30d * 100), 1) if total_cycles_30d > 0 else 0.0

        return {
            "days": days,
            "total_cycles": total_cycles_window,
            "total_cycles_30d": total_cycles_30d,
            "total_cycles_7d": total_cycles_7d,
            "total_cycles_24h": total_cycles_24h,
            "oos_validated_30d": oos_30d,
            "oos_validated_7d": oos_7d,
            "llm_json_truncated_count": llm_json_truncated_count,
            "pass_rate_7d": pass_rate_7d,
            "pass_rate_30d": pass_rate_30d,
            "stages": stages,
            "themes": themes,
            "instruments": instruments,
            "archetypes": archetypes,
            "top_rejections": top_rejections,
        }

    def format_funnel_summary(
        self,
        days: int = 30,
        stats: dict[str, Any] | None = None,
        stage2_stats: dict[str, Any] | None = None,
    ) -> str:
        """Render a formatted text summary with ASCII funnel chart for Discord and MCP output."""
        if stats is None:
            stats = self.get_rolling_stats(days=days)
        stages = stats.get("stages", {})

        ordered_stages = [
            FunnelStage.PREFLIGHT,
            FunnelStage.HYPOTHESIS_GENERATED,
            FunnelStage.COMPILED,
            FunnelStage.WFO_PASS,
            FunnelStage.PLACEBO_PASS,
            FunnelStage.CROSS_INSTRUMENT_PASS,
            FunnelStage.PORTFOLIO_PASS,
            FunnelStage.HOLDOUT_PASS,
            FunnelStage.OOS_VALIDATED,
        ]

        lines = [
            f"🧪 **QUANTARA ALPHA FACTORY // VALIDATION FUNNEL ({days}-DAY ROLLING)**",
            f"Total Cycles: `{stats['total_cycles_30d']}` (30d) | `{stats['total_cycles_7d']}` (7d)",
            f"OOS Validated: `{stats['oos_validated_30d']}` (Pass Rate: {stats['pass_rate_30d']}%) | 7d Trend: `{stats['pass_rate_7d']}%`",
            "```",
            f"{'STAGE':<24} {'PASSED':<7} {'REJ':<7} {'SKIP':<7} {'PASS%':<7}",
            "-" * 56,
        ]

        for stg in ordered_stages:
            data = stages.get(stg.value, {"passed": 0, "rejected": 0, "skipped": 0, "pass_rate_pct": 0.0})
            if stg == FunnelStage.PREFLIGHT and data.get("total", 0) == 0:
                continue
            stg_name = stg.value.replace("_", " ").title()
            lines.append(
                f"{stg_name:<24} {data.get('passed', 0):<7} {data.get('rejected', 0):<7} "
                f"{data.get('skipped', 0):<7} {data.get('pass_rate_pct', 0.0):<6}%"
            )

        lines.append("```")

        if stage2_stats is None:
            try:
                from quantara.factory.stage2_validator import DEFAULT_STAGE2_QUEUE_PATH, Stage2Queue

                if DEFAULT_STAGE2_QUEUE_PATH.exists():
                    stage2_stats = Stage2Queue().get_stats()
            except Exception:
                stage2_stats = None

        if stage2_stats:
            lines.append(
                "**Stage-2 Queue:** "
                f"pending=`{stage2_stats.get('pending', 0)}` | "
                f"running=`{stage2_stats.get('running', 0)}` | "
                f"awaiting_data=`{stage2_stats.get('awaiting_data', 0)}` | "
                f"completed=`{stage2_stats.get('completed', 0)}` | "
                f"rejected=`{stage2_stats.get('rejected', 0)}` | "
                f"failed=`{stage2_stats.get('failed', 0)}`"
            )

        # Top Rejections
        rejections = stats.get("top_rejections", [])
        if rejections:
            lines.append("**Top Rejection Bottlenecks:**")
            for idx, rej in enumerate(rejections[:5], 1):
                lines.append(f"{idx}. `{rej['reason']}`: **{rej['count']}** candidates")

        # Top Themes
        themes = stats.get("themes", {})
        if themes:
            lines.append("\n**Theme Performance:**")
            for thm, d in sorted(themes.items(), key=lambda x: x[1].get("oos_validated", 0), reverse=True)[:5]:
                lines.append(f"• `{thm}`: {d['oos_validated']}/{d['total_hypotheses']} validated ({d['pass_rate_pct']}%)")

        return "\n".join(lines)
