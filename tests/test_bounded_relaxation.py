"""Unit tests for semantic bounded relaxation and filter dropping (Phase 4)."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest

from quantara.factory.data_feed import get_instrument_specification, load_market_candles
from quantara.factory.hypothesis_schema import (
    ConditionRule,
    ParameterBound,
    StructuredHypothesis,
    compile_structured_hypothesis_to_spec,
)
from quantara.factory.preflight import (
    _determine_relax_direction,
    attempt_preflight_with_relaxation,
    evaluate_preflight_signal_density,
)
from quantara.validation.ledger import LineageMultiplicityTracker


def test_determine_relax_direction():
    """Assert relax direction resolution correctly respects explicit settings and operators."""
    hypo = StructuredHypothesis(
        theme="TREND_PULLBACK",
        timeframe="M15",
        title="Test Direction Hypo",
        rationale="Testing relax direction resolution",
        entry_trigger=ConditionRule(feature="close", operator="cross_above", threshold="ema_fast"),
        filters=[ConditionRule(feature="rsi", operator="gt", threshold=60)],
        parameters={"fast_period": 9, "rsi_threshold": 60},
    )
    spec = compile_structured_hypothesis_to_spec(hypo, symbol="EUR/USD", timeframe="M15", validate=False)

    # 1. Explicit bound overrides
    b_explicit = ParameterBound(name="fast_period", min_val=5, max_val=20, default=9, relax_direction="higher_is_looser")
    assert _determine_relax_direction(b_explicit, spec) == "higher_is_looser"

    # 2. Derived from operator: rsi > 60 => lower threshold is looser
    b_gt = ParameterBound(name="rsi_threshold", min_val=30, max_val=70, default=60, relax_direction="auto")
    assert _determine_relax_direction(b_gt, spec) == "lower_is_looser"

    # 3. Derived from period name: period => lower is looser
    b_period = ParameterBound(name="fast_period", min_val=5, max_val=20, default=9, relax_direction="auto")
    assert _determine_relax_direction(b_period, spec) == "lower_is_looser"


def test_parameter_relaxation_rescues_strategy():
    """Assert parameter relaxation loosens restrictive parameters to reach >= 30 trades."""
    symbol = "EUR/USD"
    parquet_path = Path(__file__).resolve().parents[1] / "data/historical/eur_usd_15m.parquet"
    if not parquet_path.exists():
        pytest.skip("Historical parquet data not found")

    candles_tuple, _ = load_market_candles(symbol, count=9800, allow_stale_data=True)
    candles = list(candles_tuple)
    inst = get_instrument_specification(symbol)

    # Restrictive RSI threshold: rsi > 70 yields few signals
    hypo = StructuredHypothesis(
        theme="SWEEP_BREAK",
        timeframe="M15",
        title="Restrictive RSI Sweep",
        rationale="Testing parameter relaxation on RSI threshold",
        entry_trigger=ConditionRule(feature="close", operator="cross_above", threshold="ema_fast"),
        filters=[ConditionRule(feature="rsi", operator="gt", threshold=68)],
        exit_rule=ConditionRule(feature="close", operator="cross_below", threshold="ema_slow"),
        session="global_24_7",
        parameters={"fast_period": 9, "slow_period": 21, "ema_fast_period": 9, "ema_slow_period": 21, "rsi_period": 14, "time_stop_bars": 30},
        parameter_bounds=[
            ParameterBound(name="fast_period", min_val=5, max_val=15, default=9, step=2, relax_direction="lower_is_looser"),
        ],
    )
    spec = compile_structured_hypothesis_to_spec(hypo, symbol=symbol, timeframe="M15")

    tracker = LineageMultiplicityTracker()
    lineage_id = uuid4()

    res = attempt_preflight_with_relaxation(
        spec=spec,
        candles=candles,
        instrument=inst,
        parameter_bounds=hypo.parameter_bounds,
        multiplicity_tracker=tracker,
        lineage_id=lineage_id,
        min_signals_total=30,
        max_relaxation_attempts=3,
    )

    assert res.passed
    assert res.trade_count >= 30
    assert res.final_spec is not None
    assert res.final_spec.entry.condition.a == "close"  # Entry trigger untouched


def test_filter_dropping_rescues_strategy_when_parameters_insufficient():
    """Assert preflight drops the most restrictive filter when parameter bounds cannot reach 30 trades."""
    symbol = "EUR/USD"
    parquet_path = Path(__file__).resolve().parents[1] / "data/historical/eur_usd_15m.parquet"
    if not parquet_path.exists():
        pytest.skip("Historical parquet data not found")

    candles_tuple, _ = load_market_candles(symbol, count=9800, allow_stale_data=True)
    candles = list(candles_tuple)
    inst = get_instrument_specification(symbol)

    # Add an impossible filter: rsi > 95 will starve all signals
    hypo = StructuredHypothesis(
        theme="SWEEP_BREAK",
        timeframe="M15",
        title="Starved By Strict Filter",
        rationale="Testing filter dropping behavior",
        entry_trigger=ConditionRule(feature="close", operator="cross_above", threshold="ema_fast"),
        filters=[
            ConditionRule(feature="rsi", operator="gt", threshold=95),
            ConditionRule(feature="close", operator="gt", threshold=0),
        ],
        exit_rule=ConditionRule(feature="close", operator="cross_below", threshold="ema_slow"),
        session="global_24_7",
        parameters={"fast_period": 9, "slow_period": 21, "ema_fast_period": 9, "ema_slow_period": 21, "rsi_period": 14, "time_stop_bars": 30},
        parameter_bounds=[],  # No parameter bounds available to relax
    )
    spec = compile_structured_hypothesis_to_spec(hypo, symbol=symbol, timeframe="M15")

    # Initial check must fail with ZERO_SIGNALS
    initial_check = evaluate_preflight_signal_density(spec, candles, inst, min_signals_total=30)
    assert not initial_check.passed
    assert initial_check.trade_count == 0

    # Relaxation should identify the rsi > 95 filter and drop it
    tracker = LineageMultiplicityTracker()
    lineage_id = uuid4()

    res = attempt_preflight_with_relaxation(
        spec=spec,
        candles=candles,
        instrument=inst,
        parameter_bounds=hypo.parameter_bounds,
        multiplicity_tracker=tracker,
        lineage_id=lineage_id,
        min_signals_total=30,
        max_relaxation_attempts=3,
    )

    assert res.passed, f"Expected relaxation to pass, got: {res.reason}, funnel={res.funnel.compact_str() if res.funnel else None}"
    assert res.trade_count >= 30
    assert res.final_spec is not None
    assert res.final_spec.relaxed is True
    assert any("drop_filter" in h for h in res.relaxation_history)
    assert len(res.final_spec.entry.filters) == 1
    # Ensure entry trigger and risk sizing remain untouched
    assert res.final_spec.entry.condition.a == "close"
    assert res.final_spec.entry.condition.b == "ema_fast"
    assert res.final_spec.risk_and_sizing.risk_fraction == spec.risk_and_sizing.risk_fraction
