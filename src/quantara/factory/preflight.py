"""Pre-Flight Fast Signal-Density Gate & Targeted Parameter Relaxation (Phase 3).

Executes closed-bar causal pre-flight validation on the training dataset before
spending compute on heavy 5-fold Walk-Forward Optimization (WFO) and placebo permutations.
Immediately rejects flat strategies as ZERO_SIGNALS or INSUFFICIENT_TRADES and attempts
targeted parameter relaxation within bounded search spaces, registering all trials in
the lineage multiplicity ledger.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from uuid import UUID

from quantara.backtesting.engine import BacktestEngine
from quantara.factory.hypothesis_schema import ParameterBound
from quantara.strategies.spec import StrategySpec, parse_strategy_spec

if TYPE_CHECKING:
    from quantara.market_data import InstrumentSpecification, NormalizedCandle
    from quantara.validation.ledger import LineageMultiplicityTracker

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class ConditionFunnel:
    """Detailed diagnostics of condition evaluation across all bars."""

    total_bars: int = 0
    session_bars: int = 0
    trigger_bars: int = 0
    filter_bars: list[int] = field(default_factory=list)
    combined_bars: int = 0
    entries_count: int = 0
    trades_count: int = 0
    wfo_test_trades: int = 0
    unresolved_series: list[str] = field(default_factory=list)
    truncated_filters_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_bars": self.total_bars,
            "session_bars": self.session_bars,
            "trigger_bars": self.trigger_bars,
            "filter_bars": list(self.filter_bars),
            "combined_bars": self.combined_bars,
            "entries_count": self.entries_count,
            "trades_count": self.trades_count,
            "wfo_test_trades": self.wfo_test_trades,
            "unresolved_series": list(self.unresolved_series),
            "truncated_filters_count": self.truncated_filters_count,
        }

    def compact_str(self) -> str:
        filter_parts = " ".join(f"f{idx+1}={cnt}" for idx, cnt in enumerate(self.filter_bars))
        parts = [f"session={self.session_bars}", f"trigger={self.trigger_bars}"]
        if filter_parts:
            parts.append(filter_parts)
        parts.append(f"combined={self.combined_bars}")
        if self.wfo_test_trades > 0:
            parts.append(f"wfo_oos={self.wfo_test_trades}")
        if self.truncated_filters_count > 0:
            parts.append(f"truncated_filters={self.truncated_filters_count}")
        if self.unresolved_series:
            parts.append(f"unresolved={','.join(self.unresolved_series)}")
        return f"[{' '.join(parts)}]"


@dataclass(slots=True)
class PreflightResult:
    """Diagnostic outcome of the fast pre-flight signal-density evaluation."""

    passed: bool
    trade_count: int
    reason: str | None
    relaxed_parameters_tried: int = 0
    final_spec: StrategySpec | None = None
    funnel: ConditionFunnel | None = None
    relaxation_history: list[str] = field(default_factory=list)


def compute_condition_funnel(
    spec: StrategySpec,
    candles: Sequence[NormalizedCandle],
    instrument: InstrumentSpecification,
    res: Any = None,
) -> ConditionFunnel:
    """Compute granular bar-by-bar condition funnel and diagnose unresolved/NaN series."""
    if not candles:
        return ConditionFunnel()

    total_bars = len(candles)
    session_bars = 0
    trigger_bars = 0
    filter_counts = [0] * len(spec.entry.filters) if (spec.entry and spec.entry.filters) else []
    combined_bars = 0

    from quantara.features.cache import prepare_feature_cache
    from quantara.strategies.context import evaluate_bar_context
    from quantara.strategies.dsl import _get_operand_value, evaluate_condition

    try:
        feature_cache = prepare_feature_cache(spec, candles)
    except Exception as exc:
        logger.debug("Failed to prepare feature cache in compute_condition_funnel: %s", exc)
        feature_cache = {}

    def _extract_ops(cond: Any) -> list[str]:
        if cond is None:
            return []
        ops = []
        if getattr(cond, "a", None):
            ops.append(str(cond.a))
        if getattr(cond, "b", None):
            ops.append(str(cond.b))
        if getattr(cond, "setup", None):
            ops.extend(_extract_ops(cond.setup))
        if getattr(cond, "trigger", None):
            ops.extend(_extract_ops(cond.trigger))
        return ops

    all_ops: list[str] = []
    if spec.entry and spec.entry.condition:
        all_ops.extend(_extract_ops(spec.entry.condition))
    if spec.entry and spec.entry.filters:
        for f in spec.entry.filters:
            all_ops.extend(_extract_ops(f))
    if spec.exit and spec.exit.signal:
        all_ops.extend(_extract_ops(spec.exit.signal))

    unresolved: list[str] = []
    for op in all_ops:
        try:
            d = Decimal(str(op))
            if d.is_finite():
                continue
        except Exception:
            pass

        has_valid_val = False
        if feature_cache:
            for idx in range(total_bars):
                val = _get_operand_value(op, feature_cache, idx)
                if val is not None and not (isinstance(val, Decimal) and val.is_nan()):
                    has_valid_val = True
                    break
        if not has_valid_val:
            unresolved.append(op)

    unresolved_series = list(dict.fromkeys(unresolved))[:3]

    base_ccy = getattr(instrument, "base", "")
    quote_ccy = getattr(instrument, "quote", "")
    instrument_ccys = tuple(c for c in (base_ccy, quote_ccy) if c)

    for i, bar in enumerate(candles):
        # 1. Session / Context check
        session_ok = evaluate_bar_context(
            dt_utc=bar.availability_time,
            context=spec.context,
            news_evaluator=None,
            instrument_currencies=instrument_ccys,
        )
        if session_ok:
            session_bars += 1

        # 2. Trigger check
        trigger_ok = False
        if spec.entry and spec.entry.condition:
            try:
                trigger_ok = bool(evaluate_condition(spec.entry.condition, feature_cache, i))
            except Exception:
                trigger_ok = False
        if trigger_ok:
            trigger_bars += 1

        # 3. Filters check
        filters_ok = True
        if spec.entry and spec.entry.filters:
            for f_idx, filt in enumerate(spec.entry.filters):
                f_pass = False
                try:
                    f_pass = bool(evaluate_condition(filt, feature_cache, i))
                except Exception:
                    f_pass = False
                if f_pass:
                    filter_counts[f_idx] += 1
                else:
                    filters_ok = False

        # 4. Combined check
        if session_ok and trigger_ok and filters_ok:
            combined_bars += 1

    trades_count = 0
    entries_count = 0
    if res is not None:
        if hasattr(res, "metrics") and hasattr(res.metrics, "total_trades"):
            trades_count = int(res.metrics.total_trades)
        elif hasattr(res, "trades"):
            trades_count = len(res.trades)
        elif hasattr(res, "trade_returns"):
            trades_count = len(res.trade_returns)

        if hasattr(res, "fills"):
            entries_count = sum(1 for f in res.fills if getattr(f, "reason", None) == "entry")

    return ConditionFunnel(
        total_bars=total_bars,
        session_bars=session_bars,
        trigger_bars=trigger_bars,
        filter_bars=filter_counts,
        combined_bars=combined_bars,
        entries_count=entries_count,
        trades_count=trades_count,
        unresolved_series=unresolved_series,
    )


def evaluate_preflight_signal_density(
    spec: StrategySpec,
    candles: Sequence[NormalizedCandle],
    instrument: InstrumentSpecification,
    min_signals_total: int = 30,
    engine: BacktestEngine | None = None,
    min_wfo_test_trades: int = 0,
) -> PreflightResult:
    """Run a fast, causal closed-bar backtest pass across training bars to evaluate signal density."""
    if not candles:
        return PreflightResult(
            passed=False,
            trade_count=0,
            reason="DATA_ERROR_EMPTY_CANDLES",
            final_spec=spec,
            funnel=ConditionFunnel(),
        )

    bt_engine = engine or BacktestEngine()
    res = None
    try:
        res = bt_engine.run(spec, candles, instrument)
        if hasattr(res, "metrics") and hasattr(res.metrics, "total_trades"):
            trade_count = int(res.metrics.total_trades)
        elif hasattr(res, "trades"):
            trade_count = len(res.trades)
        else:
            trade_count = 0
    except Exception as exc:
        logger.warning("Preflight execution encountered compilation or runtime error: %s", exc)
        funnel = compute_condition_funnel(spec, candles, instrument, res=None)
        return PreflightResult(
            passed=False,
            trade_count=0,
            reason="COMPILE_ERROR",
            final_spec=spec,
            funnel=funnel,
        )

    funnel = compute_condition_funnel(spec, candles, instrument, res=res)

    if trade_count == 0:
        return PreflightResult(
            passed=False,
            trade_count=0,
            reason="ZERO_SIGNALS",
            final_spec=spec,
            funnel=funnel,
        )

    if trade_count < min_signals_total:
        return PreflightResult(
            passed=False,
            trade_count=trade_count,
            reason="INSUFFICIENT_TRADES",
            final_spec=spec,
            funnel=funnel,
        )

    if min_wfo_test_trades > 0 and len(candles) >= 20 and hasattr(res, "fills") and res.fills:
        from quantara.validation.partitioning import generate_purged_wfo_folds

        folds = generate_purged_wfo_folds(candles=candles, num_folds=5)
        entry_fills = [f for f in res.fills if getattr(f, "reason", None) == "entry"]
        if entry_fills:
            wfo_test_trades = sum(
                1
                for f in entry_fills
                if any(fold.test_start_ns <= f.timestamp_ns <= fold.test_end_ns for fold in folds)
            )
            funnel.wfo_test_trades = wfo_test_trades
            if wfo_test_trades < min_wfo_test_trades:
                return PreflightResult(
                    passed=False,
                    trade_count=wfo_test_trades,
                    reason="INSUFFICIENT_TRADES",
                    final_spec=spec,
                    funnel=funnel,
                )

    return PreflightResult(
        passed=True,
        trade_count=trade_count,
        reason=None,
        final_spec=spec,
        funnel=funnel,
    )


def _determine_relax_direction(bound: ParameterBound, spec: StrategySpec) -> str:
    """Determine semantic relaxation direction to loosen criteria and admit more trades."""
    if bound.relax_direction in ("lower_is_looser", "higher_is_looser"):
        return bound.relax_direction

    p_name = bound.name.lower()
    # Check if this parameter corresponds to a condition threshold
    all_conds = []
    if spec.entry and spec.entry.condition:
        all_conds.append(spec.entry.condition)
    if spec.entry and spec.entry.filters:
        all_conds.extend(spec.entry.filters)

    for cond in all_conds:
        cond_b_str = str(cond.b).lower()
        if cond_b_str == p_name or p_name in cond_b_str:
            if cond.op in ("gt", "gte"):
                return "lower_is_looser"
            elif cond.op in ("lt", "lte"):
                return "higher_is_looser"

    # Default heuristic: lower lookback/thresholds increase signal sensitivity
    if any(k in p_name for k in ("period", "lookback", "window", "multiplier", "k", "std_dev")):
        return "lower_is_looser"

    return "lower_is_looser"


def attempt_preflight_with_relaxation(
    spec: StrategySpec,
    candles: Sequence[NormalizedCandle],
    instrument: InstrumentSpecification,
    parameter_bounds: list[ParameterBound],
    multiplicity_tracker: LineageMultiplicityTracker | None = None,
    lineage_id: UUID | None = None,
    min_signals_total: int = 30,
    max_relaxation_attempts: int = 3,
    min_wfo_test_trades: int = 0,
) -> PreflightResult:
    """Evaluate preflight signal density, attempting targeted parameter and filter relaxation if flat."""
    # 1. Initial fast pre-flight check
    initial_res = evaluate_preflight_signal_density(
        spec=spec,
        candles=candles,
        instrument=instrument,
        min_signals_total=min_signals_total,
        min_wfo_test_trades=min_wfo_test_trades,
    )

    if initial_res.passed:
        return initial_res

    logger.info(
        "Pre-flight failed with %s (trades=%d). Attempting targeted relaxation...",
        initial_res.reason,
        initial_res.trade_count,
    )

    current_params = dict(spec.parameters)
    relaxed_spec = spec
    attempts = 0
    relaxation_history: list[str] = []
    last_res = initial_res

    # 2. Targeted Parameter Relaxation (bounded and directional)
    if parameter_bounds:
        for bound in parameter_bounds:
            if attempts >= max_relaxation_attempts:
                break

            param_name = bound.name
            current_val = float(current_params.get(param_name, bound.default))
            direction = _determine_relax_direction(bound, relaxed_spec)

            if direction == "lower_is_looser":
                relaxed_val = max(bound.min_val, current_val - bound.step)
                if relaxed_val == current_val:
                    relaxed_val = min(bound.max_val, current_val + bound.step)
            else:
                relaxed_val = min(bound.max_val, current_val + bound.step)
                if relaxed_val == current_val:
                    relaxed_val = max(bound.min_val, current_val - bound.step)

            if relaxed_val != current_val:
                attempts += 1
                if (
                    isinstance(bound.default, int)
                    and (isinstance(bound.step, int) or float(bound.step).is_integer())
                    and float(relaxed_val).is_integer()
                ):
                    current_params[param_name] = int(relaxed_val)
                else:
                    current_params[param_name] = Decimal(str(round(relaxed_val, 6)))

                history_item = f"param:{param_name}:{current_val}->{current_params[param_name]}"
                relaxation_history.append(history_item)

                # Record attempt in multiplicity ledger
                if multiplicity_tracker is not None and lineage_id is not None:
                    multiplicity_tracker.record_run(
                        lineage_id=lineage_id,
                        strategy_id=f"{spec.strategy_key}_rx{attempts}",
                        is_success=False,
                    )

                # Recompile spec with relaxed parameter
                spec_dict = relaxed_spec.to_dict()
                spec_dict["parameters"] = current_params
                spec_dict["strategy_key"] = f"{spec.strategy_key}_rx{attempts}"
                spec_dict["relaxed"] = True
                spec_dict["relaxation_history"] = list(relaxation_history)
                relaxed_spec = parse_strategy_spec(spec_dict)

                check = evaluate_preflight_signal_density(
                    spec=relaxed_spec,
                    candles=candles,
                    instrument=instrument,
                    min_signals_total=min_signals_total,
                    min_wfo_test_trades=min_wfo_test_trades,
                )
                last_res = check
                if check.passed:
                    logger.info(
                        "Targeted parameter relaxation successful on attempt %d: trade_count=%d",
                        attempts,
                        check.trade_count,
                    )
                    if multiplicity_tracker is not None and lineage_id is not None:
                        multiplicity_tracker.record_run(
                            lineage_id=lineage_id,
                            strategy_id=relaxed_spec.strategy_key,
                            is_success=True,
                        )
                    check.relaxed_parameters_tried = attempts
                    check.final_spec = relaxed_spec
                    check.relaxation_history = list(relaxation_history)
                    return check

    # 3. Filter Relaxation (Drop the most restrictive filter if trades still < min_signals_total)
    if (
        attempts < max_relaxation_attempts
        and not last_res.passed
        and relaxed_spec.entry
        and relaxed_spec.entry.filters
    ):
        funnel = last_res.funnel or initial_res.funnel
        filter_counts = [
            funnel.filter_bars[i] if (funnel and i < len(funnel.filter_bars)) else 0
            for i in range(len(relaxed_spec.entry.filters))
        ]
        worst_filter_idx = int(min(range(len(filter_counts)), key=lambda i: filter_counts[i]))
        dropped_filter = relaxed_spec.entry.filters[worst_filter_idx]

        remaining_filters = [
            f.to_dict()
            for idx, f in enumerate(relaxed_spec.entry.filters)
            if idx != worst_filter_idx
        ]

        attempts += 1
        history_item = f"drop_filter:{worst_filter_idx}:{dropped_filter.a}_{dropped_filter.op}_{dropped_filter.b}"
        relaxation_history.append(history_item)

        if multiplicity_tracker is not None and lineage_id is not None:
            multiplicity_tracker.record_run(
                lineage_id=lineage_id,
                strategy_id=f"{spec.strategy_key}_rx{attempts}",
                is_success=False,
            )

        spec_dict = relaxed_spec.to_dict()
        spec_dict["entry"]["filters"] = remaining_filters
        spec_dict["strategy_key"] = f"{spec.strategy_key}_rx{attempts}"
        spec_dict["relaxed"] = True
        spec_dict["relaxation_history"] = list(relaxation_history)
        relaxed_spec = parse_strategy_spec(spec_dict)

        check = evaluate_preflight_signal_density(
            spec=relaxed_spec,
            candles=candles,
            instrument=instrument,
            min_signals_total=min_signals_total,
            min_wfo_test_trades=min_wfo_test_trades,
        )
        last_res = check
        if check.passed:
            logger.info(
                "Filter relaxation successful on attempt %d: dropped filter '%s %s %s', trade_count=%d",
                attempts,
                dropped_filter.a,
                dropped_filter.op,
                dropped_filter.b,
                check.trade_count,
            )
            if multiplicity_tracker is not None and lineage_id is not None:
                multiplicity_tracker.record_run(
                    lineage_id=lineage_id,
                    strategy_id=relaxed_spec.strategy_key,
                    is_success=True,
                )
            check.relaxed_parameters_tried = attempts
            check.final_spec = relaxed_spec
            check.relaxation_history = list(relaxation_history)
            return check

    last_res.relaxed_parameters_tried = attempts
    last_res.final_spec = relaxed_spec
    last_res.relaxation_history = list(relaxation_history)
    return last_res
