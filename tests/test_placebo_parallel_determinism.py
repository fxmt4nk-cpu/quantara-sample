"""Verify parallel placebo execution produces bit-for-bit identical results to sequential."""

from __future__ import annotations

from quantara.factory.hypothesis_schema import (
    ConditionRule,
    ParameterBound,
    StructuredHypothesis,
    compile_structured_hypothesis_to_spec,
)
from quantara.factory.synthetic_generator import (
    generate_planted_edge_candles,
    get_instrument_specification,
)
from quantara.validation.placebo import evaluate_placebo_suite


def test_parallel_placebo_matches_sequential_bit_for_bit(monkeypatch) -> None:
    """Parallel ProcessPoolExecutor path must match sequential loop exactly."""
    hypo = StructuredHypothesis(
        theme="TREND_PULLBACK",
        timeframe="M15",
        title="Placebo Determinism",
        rationale="Verify parallel vs sequential placebo parity.",
        entry_trigger=ConditionRule(feature="ema_fast", operator="cross_above", threshold="ema_slow"),
        filters=[],
        exit_rule=ConditionRule(feature="ema_fast", operator="cross_below", threshold="ema_slow"),
        session="global_24_7",
        risk_percent=1.0,
        parameters={
            "fast_period": 3,
            "slow_period": 8,
            "ema_fast_period": 3,
            "ema_slow_period": 8,
            "time_stop_bars": 15,
        },
        parameter_bounds=[
            ParameterBound(name="fast_period", min_val=3, max_val=5, default=3),
            ParameterBound(name="slow_period", min_val=8, max_val=10, default=8),
        ],
    )
    spec = compile_structured_hypothesis_to_spec(hypo, symbol="EUR/USD", timeframe="M15")
    inst = get_instrument_specification("EUR/USD")
    candles = generate_planted_edge_candles(count=1200, seed=42, symbol="EUR/USD")

    parallel_res = evaluate_placebo_suite(spec, candles, inst, num_trials=120, seed=42)

    monkeypatch.setattr("quantara.validation.placebo.os.cpu_count", lambda: 1)
    seq_res = evaluate_placebo_suite(spec, candles, inst, num_trials=120, seed=42)

    assert parallel_res == seq_res
