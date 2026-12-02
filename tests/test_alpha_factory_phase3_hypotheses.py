"""Unit Tests for Alpha Factory Phase 3 (Structured Hypotheses & Pre-Flight Gate).

Verifies:
1. Strict schema validation (allowed operators/features, forbidden 'and'/'or').
2. Compiler deterministic translation to StrategySpec.
3. Structural diversity: two distinct hypotheses produce distinct structure hashes.
4. Pre-flight fast signal density evaluation and short-circuiting on ZERO_SIGNALS.
5. Parameter relaxation within bounds.
6. Feedback retry loop and fallback tagging (used_fallback=True).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch
from uuid import uuid4

from quantara.factory.data_feed import get_instrument_specification
from quantara.factory.hypothesis_schema import (
    ConditionRule,
    ParameterBound,
    StructuredHypothesis,
    compile_structured_hypothesis_to_spec,
    create_fallback_structured_hypothesis,
    validate_structured_hypothesis,
)
from quantara.factory.preflight import (
    attempt_preflight_with_relaxation,
    evaluate_preflight_signal_density,
)
from quantara.market_data import InstrumentSpecification, NormalizedCandle, Timeframe
from quantara.strategies.identity import compute_structure_hash


def _create_mock_instrument(symbol: str = "EUR/USD") -> InstrumentSpecification:
    return get_instrument_specification(symbol)


def _generate_synthetic_candles(count: int = 200, symbol: str = "EUR/USD") -> list[NormalizedCandle]:
    inst = _create_mock_instrument(symbol)
    base_price = 1.1000
    inst_uuid = uuid4()
    spec_uuid = inst.specification_id
    src_uuid = uuid4()
    candles = []
    for i in range(count):
        b_start = int((datetime(2026, 1, 1, 0, 0, tzinfo=UTC).timestamp() + i * 900) * 1e9)
        b_end = b_start + 900_000_000_000
        dt_end = datetime.fromtimestamp(b_end / 1e9, tz=UTC)
        open_p = base_price + (i % 10) * 0.0005
        high_p = open_p + 0.0010
        low_p = open_p - 0.0010
        close_p = open_p + 0.0002
        candles.append(
            NormalizedCandle(
                instrument_id=inst_uuid,
                specification_id=spec_uuid,
                source_id=src_uuid,
                mapping_id=uuid4(),
                run_id=uuid4(),
                timeframe=Timeframe.M15,
                bar_start_ns=b_start,
                bar_end_ns=b_end,
                open=Decimal(str(open_p)),
                high=Decimal(str(high_p)),
                low=Decimal(str(low_p)),
                close=Decimal(str(close_p)),
                volume=Decimal("1000"),
                volume_unit=inst.volume_unit,
                availability_time=dt_end,
                ingestion_time=dt_end,
            )
        )
    return candles


def test_schema_rejects_forbidden_operators():
    """Verify that 'and', 'or', and compound logic operators are strictly rejected."""
    bad_payload = {
        "theme": "LONDON_OPEN_LIQUIDITY_SWEEP",
        "timeframe": "M15",
        "title": "Bad Compound Strategy",
        "rationale": "Invalid test",
        "entry_trigger": {
            "feature": "ema_fast",
            "operator": "and",  # Forbidden!
            "threshold": 10,
        },
    }
    is_valid, err, hypo = validate_structured_hypothesis(bad_payload)
    assert not is_valid
    assert "Forbidden operator 'and'" in str(err)
    assert hypo is None

    bad_payload2 = {
        "theme": "TREND_PULLBACK",
        "timeframe": "H1",
        "title": "Bad Operator",
        "entry_trigger": {
            "feature": "rsi",
            "operator": "approx",  # Not in allowed operators
            "threshold": 50,
        },
    }
    is_valid2, err2, hypo2 = validate_structured_hypothesis(bad_payload2)
    assert not is_valid2
    assert "Invalid operator 'approx'" in str(err2)


def test_schema_rejects_unallowed_features():
    """Verify that features outside the allowed family list are rejected."""
    bad_feature_payload = {
        "theme": "VOLATILITY_EXPANSION",
        "entry_trigger": {
            "feature": "astrology_aspect",
            "operator": "gt",
            "threshold": 0,
        },
    }
    is_valid, err, hypo = validate_structured_hypothesis(bad_feature_payload)
    assert not is_valid
    assert "not recognized" in str(err)


def test_schema_complexity_filter_limit():
    """Verify that maximum 2 filters are permitted for complexity control."""
    overfit_payload = {
        "theme": "TREND_PULLBACK",
        "entry_trigger": {"feature": "ema_fast", "operator": "gt", "threshold": "ema_slow"},
        "filters": [
            {"feature": "rsi", "operator": "gt", "threshold": 50},
            {"feature": "atr", "operator": "gt", "threshold": 0.0010},
            {"feature": "bollinger_upper", "operator": "lt", "threshold": "close"},  # 3rd filter!
        ],
    }
    is_valid, err, hypo = validate_structured_hypothesis(overfit_payload)
    assert not is_valid
    assert "Maximum 2 filters permitted" in str(err)


def test_compile_structured_hypothesis_to_spec():
    """Verify compilation of StructuredHypothesis into canonical StrategySpec."""
    hypo = StructuredHypothesis(
        theme="LONDON_OPEN_LIQUIDITY_SWEEP",
        timeframe="M15",
        title="Institutional London Sweep",
        rationale="Exploits stop runs around London open session high/low extremes.",
        entry_trigger=ConditionRule(feature="liquidity_sweep", operator="cross_above", threshold="asian_high"),
        filters=[ConditionRule(feature="ema_fast", operator="gt", threshold="ema_slow")],
        session="london_open",
        risk_percent=1.5,
        parameters={"fast_period": 9, "slow_period": 21, "atr_multiplier": 2.0},
    )

    spec = compile_structured_hypothesis_to_spec(hypo, symbol="EUR/USD", timeframe="M15")
    assert spec.universe.instruments == ("EUR/USD",)
    assert spec.universe.timeframes == ("M15",)
    assert spec.entry.condition.op == "cross_above"
    assert spec.entry.condition.a == "liquidity_sweep"
    assert len(spec.entry.filters) == 1
    assert spec.entry.filters[0].op == "gt"
    assert spec.exit.stop.k == Decimal("0.015")
    assert spec.risk_and_sizing.risk_fraction == Decimal("0.015")


def test_distinct_hypotheses_produce_distinct_structure_hashes():
    """Assert that two different structured hypothesis specifications produce distinct structure hashes."""
    hypo1 = StructuredHypothesis(
        theme="LONDON_OPEN_LIQUIDITY_SWEEP",
        timeframe="M15",
        title="London Sweep Strategy",
        rationale="Sweep high",
        entry_trigger=ConditionRule(feature="liquidity_sweep", operator="cross_above", threshold="asian_high"),
    )
    hypo2 = StructuredHypothesis(
        theme="ASIAN_RANGE_MEAN_REVERSION",
        timeframe="M15",
        title="Asian Mean Reversion",
        rationale="Fade 2-sigma band",
        entry_trigger=ConditionRule(feature="rsi", operator="lt", threshold=30),
    )

    spec1 = compile_structured_hypothesis_to_spec(hypo1, symbol="EUR/USD")
    spec2 = compile_structured_hypothesis_to_spec(hypo2, symbol="EUR/USD")

    hash1 = compute_structure_hash(spec1.to_dict())
    hash2 = compute_structure_hash(spec2.to_dict())

    assert hash1 != hash2
    assert len(hash1) == 64
    assert len(hash2) == 64


def test_fallback_creation():
    """Verify guaranteed institutional fallbacks for themes."""
    fb1 = create_fallback_structured_hypothesis("LONDON_OPEN_LIQUIDITY_SWEEP", "GBP/USD", "M5")
    assert fb1.used_fallback is True
    assert fb1.theme == "LONDON_OPEN_LIQUIDITY_SWEEP"
    assert fb1.timeframe == "M5"

    fb2 = create_fallback_structured_hypothesis("VOLATILITY_EXPANSION", "XAU/USD", "M15")
    assert fb2.used_fallback is True
    assert fb2.theme == "VOLATILITY_EXPANSION"


def test_preflight_zero_signals_short_circuit():
    """Verify pre-flight catches flat/zero-signal strategy without wasting WFO compute."""
    inst = _create_mock_instrument("EUR/USD")
    candles = _generate_synthetic_candles(count=100, symbol="EUR/USD")

    # Strategy with impossible threshold (RSI > 999.0 will never fire)
    impossible_hypo = StructuredHypothesis(
        theme="TREND_PULLBACK",
        timeframe="M15",
        title="Impossible Trigger",
        rationale="Never fires",
        entry_trigger=ConditionRule(feature="rsi", operator="gt", threshold=999.0),
    )
    spec = compile_structured_hypothesis_to_spec(impossible_hypo, symbol="EUR/USD")

    preflight = evaluate_preflight_signal_density(
        spec=spec,
        candles=candles,
        instrument=inst,
        min_signals_total=30,
    )

    assert not preflight.passed
    assert preflight.trade_count == 0
    assert preflight.reason == "ZERO_SIGNALS"


def test_preflight_relaxation():
    """Verify attempt_preflight_with_relaxation relaxes parameters within bounds."""
    inst = _create_mock_instrument("EUR/USD")
    candles = _generate_synthetic_candles(count=200, symbol="EUR/USD")

    hypo = StructuredHypothesis(
        theme="TREND_PULLBACK",
        timeframe="M15",
        title="Relaxable Strategy",
        rationale="Needs wider bound",
        entry_trigger=ConditionRule(feature="close", operator="gt", threshold=999999.0),
        parameter_bounds=[
            ParameterBound(name="fast_period", min_val=2, max_val=20, default=10, step=2),
        ],
    )
    spec = compile_structured_hypothesis_to_spec(hypo, symbol="EUR/USD")

    # Even with relaxation, impossible threshold will fail, proving attempts were tracked
    preflight = attempt_preflight_with_relaxation(
        spec=spec,
        candles=candles,
        instrument=inst,
        parameter_bounds=hypo.parameter_bounds,
        min_signals_total=30,
        max_relaxation_attempts=2,
    )
    assert not preflight.passed
    assert preflight.relaxed_parameters_tried > 0


def test_tool_bridge_preflight_short_circuit():
    """Verify tool_bridge short-circuits on ZERO_SIGNALS before invoking WFO runner."""
    from quantara.factory.tool_bridge import AlphaFactoryToolBridge

    bridge = AlphaFactoryToolBridge()
    bridge.kb = MagicMock()
    bridge.kb.record_trial.return_value = uuid4()

    mock_candles = _generate_synthetic_candles(count=100, symbol="EUR/USD")

    flat_hypo = StructuredHypothesis(
        theme="TREND_PULLBACK",
        timeframe="M15",
        title="Zero Signal Candidate",
        rationale="Will not produce signals",
        entry_trigger=ConditionRule(feature="rsi", operator="gt", threshold=999.0),
    )

    with patch("quantara.factory.data_feed.load_market_candles", return_value=(mock_candles, mock_candles)), \
         patch("quantara.factory.funnel.FactoryFunnelTracker") as mock_funnel_cls, \
         patch("quantara.factory.cycle.AlphaFactoryCycleRunner.run_cycle") as mock_run_cycle:

        mock_funnel = MagicMock()
        mock_funnel_cls.return_value = mock_funnel

        result = bridge.run_research_cycle(
            symbol="EUR/USD",
            theme_str="TREND_PULLBACK",
            timeframe="M15",
            fast_mode=True,
            structured_hypothesis=flat_hypo,
        )

        assert result.get("preflight_short_circuit") is True
        assert result.get("outcome_class") == "ZERO_SIGNALS"
        assert result.get("verdict") == "FAILED_ZERO_SIGNALS"
        mock_run_cycle.assert_not_called()


def test_llm_retry_feedback_loop():
    """Verify Hermes orchestrator retry loop corrects invalid JSON or schema errors."""
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).parent.parent))
    from scripts.run_hermes_alpha_orchestrator import HermesAlphaOrchestrator

    orchestrator = HermesAlphaOrchestrator()

    responses = [
        "not a valid json {{{{",
        json.dumps({
            "theme": "TREND_PULLBACK",
            "timeframe": "M15",
            "title": "Bad Op",
            "entry_trigger": {"feature": "rsi", "operator": "and", "threshold": 50},
        }),
        json.dumps({
            "theme": "TREND_PULLBACK",
            "timeframe": "M15",
            "title": "Valid Strategy",
            "rationale": "Valid test edge",
            "entry_trigger": {"feature": "rsi", "operator": "gt", "threshold": 50},
            "parameters": {"rsi_period": 14},
        }),
    ]

    with (
        patch.object(orchestrator, "_call_llm", side_effect=responses),
        patch.object(orchestrator.tool_bridge, "run_research_cycle", return_value={
            "status": "success",
            "strategy_id": "test_strat",
            "verdict": "FAILED_ZERO_SIGNALS",
            "outcome_class": "ZERO_SIGNALS",
            "is_promoted": False,
            "metrics": {
                "mean_test_sharpe": 0.0,
                "total_trades": 0,
                "fold_sharpes": [0.0],
            },
            "reasons": ["ZERO_SIGNALS"],
        }),
    ):
            orchestrator.bridge = MagicMock()
            orchestrator.heartbeat = MagicMock()
            orchestrator._query_macro_calendar = MagicMock(return_value={"upcoming_events": []})
            orchestrator._query_past_trials = MagicMock(return_value=[])
            orchestrator._query_distilled_rules = MagicMock(return_value=[])

            orchestrator.execute_research_sprint(sprint_idx=1, symbol="EUR/USD", fast_mode=True)
            assert orchestrator._call_llm.call_count == 3


def test_asian_mid_operand_compilation_and_execution():
    """Verify that 'asian_mid' exit threshold resolves cleanly and executes without COMPILE_ERROR."""
    hypo = StructuredHypothesis(
        theme="ASIAN_LIMIT_FADE",
        timeframe="M15",
        title="Asian Range Boundary Limit Fade",
        rationale="Fades Asian range boundary sweeps with mean reversion to the session midline.",
        entry_trigger=ConditionRule(feature="close", operator="cross_above", threshold="asian_low"),
        filters=[ConditionRule(feature="rsi", operator="lt", threshold=50)],
        exit_rule=ConditionRule(feature="close", operator="cross_above", threshold="asian_mid"),
        session="asian_session",
        risk_percent=1.0,
        parameters={"rsi_period": 14, "time_stop_bars": 30},
        parameter_bounds=[ParameterBound(name="rsi_period", min_val=7, max_val=25, default=14, step=1)],
    )

    spec = compile_structured_hypothesis_to_spec(hypo, "EUR/USD", "M15")
    assert any(inp.feature.startswith("asian_range_fade@") for inp in spec.inputs)
    assert any(inp.feature.startswith("rsi@") for inp in spec.inputs)

    mock_candles = _generate_synthetic_candles(count=200, symbol="EUR/USD")
    inst = get_instrument_specification("EUR/USD")

    res = evaluate_preflight_signal_density(spec, mock_candles, inst)
    # Must NOT fail with COMPILE_ERROR
    assert res.reason != "COMPILE_ERROR"


def test_raw_price_series_inputs_immunity():
    """Verify that raw OHLCV price series never generate 'close@1.0.0' or trigger KeyError."""
    hypo = StructuredHypothesis(
        theme="VOLATILITY_EXPANSION",
        timeframe="M5",
        title="ETH News Breakout Expansion",
        rationale="ETH/USD volatility expansion breakout.",
        entry_trigger=ConditionRule(feature="close", operator="cross_above", threshold="donchian_high"),
        filters=[ConditionRule(feature="atr", operator="gt", threshold=1.5)],
        exit_rule=ConditionRule(feature="close", operator="cross_below", threshold="donchian_low"),
        session="global_24_7",
        risk_percent=1.0,
        parameters={
            "fast_period": 9,
            "slow_period": 21,
            "atr_multiplier": "1.5",
            "time_stop_bars": 12,
            "atr_slow_period": 14,
            "donchian_period": 20,
        },
        parameter_bounds=[ParameterBound(name="donchian_period", min_val=10, max_val=40, default=20)],
    )

    spec = compile_structured_hypothesis_to_spec(hypo, "ETH/USD", "M5")
    # Verify no price series was erroneously added to inputs
    for inp in spec.inputs:
        assert not inp.feature.startswith("close@"), f"Erroneous close@ feature generated: {inp.feature}"
        assert not inp.feature.startswith("open@")
        assert not inp.feature.startswith("high@")
        assert not inp.feature.startswith("low@")
        assert not inp.feature.startswith("volume@")

    mock_candles = _generate_synthetic_candles(count=200, symbol="ETH/USD")
    inst = get_instrument_specification("ETH/USD")
    res = evaluate_preflight_signal_density(spec, mock_candles, inst)
    assert res.reason != "COMPILE_ERROR"


def test_dotted_subfield_compilation_and_execution():
    """Verify that dotted indicator subfields (e.g. liquidity_sweep.sweep_high) compile and execute cleanly."""
    hypo = StructuredHypothesis(
        theme="LONDON_OPEN_LIQUIDITY_SWEEP",
        timeframe="M15",
        title="GBP/USD London Sweep Continuation",
        rationale="London open liquidity sweep continuation test.",
        entry_trigger=ConditionRule(feature="liquidity_sweep.sweep_high", operator="eq", threshold="1"),
        filters=[ConditionRule(feature="donchian.donchian_high", operator="gt", threshold="close")],
        exit_rule=ConditionRule(feature="ema_fast", operator="cross_below", threshold="ema_slow"),
        session="london_open",
        risk_percent=1.0,
        parameters={
            "lookback": 15,
            "hold_bars": 4,
            "fast_period": 9,
            "slow_period": 21,
            "donchian_period": 20,
        },
        parameter_bounds=[],
    )

    spec = compile_structured_hypothesis_to_spec(hypo, "GBP/USD", "M15")
    input_ids = {inp.id for inp in spec.inputs}
    assert "liquidity_sweep" in input_ids
    assert "donchian" in input_ids
    assert "ema_fast" in input_ids

    mock_candles = _generate_synthetic_candles(count=200, symbol="GBP/USD")
    inst = get_instrument_specification("GBP/USD")
    res = evaluate_preflight_signal_density(spec, mock_candles, inst)
    assert res.reason != "COMPILE_ERROR"


def test_atr_slow_and_dual_indicators_compilation_and_execution():
    """Verify that dual-period indicator aliases (atr_slow, atr_fast) compile and execute cleanly."""
    hypo = StructuredHypothesis(
        theme="MTF_TREND_CONTINUATION",
        timeframe="H1",
        title="EUR/USD Multi-Timeframe Trend Continuation",
        rationale="Captures EUR/USD continuation with ATR expansion check.",
        entry_trigger=ConditionRule(feature="close", operator="cross_above", threshold="ema_fast"),
        filters=[
            ConditionRule(feature="ema_fast", operator="gt", threshold="ema_slow"),
            ConditionRule(feature="atr", operator="gt", threshold="atr_slow"),
        ],
        exit_rule=ConditionRule(feature="close", operator="cross_below", threshold="ema_slow"),
        session="global_24_7",
        risk_percent=1.0,
        parameters={
            "fast_period": 9,
            "slow_period": 21,
            "atr_slow_period": 14,
            "ema_fast_period": 9,
            "ema_slow_period": 21,
        },
        parameter_bounds=[ParameterBound(name="fast_period", min_val=5, max_val=15, default=9, step=1)],
    )

    spec = compile_structured_hypothesis_to_spec(hypo, "EUR/USD", "H1", validate=True)
    input_ids = {inp.id for inp in spec.inputs}
    assert "ema_fast" in input_ids
    assert "ema_slow" in input_ids
    assert "atr" in input_ids
    assert "atr_slow" in input_ids

    mock_candles = _generate_synthetic_candles(count=200, symbol="EUR/USD")
    inst = get_instrument_specification("EUR/USD")
    res = evaluate_preflight_signal_density(spec, mock_candles, inst)
    assert res.reason != "COMPILE_ERROR"
    if res.funnel:
        assert "atr_slow" not in res.funnel.unresolved_series


def test_parameterized_indicator_suffix_compilation_and_execution():
    """Verify that parameterized indicator aliases (atr_14, ema_50, sma_200) compile and execute cleanly."""
    hypo = StructuredHypothesis(
        theme="VOLATILITY_EXPANSION",
        timeframe="M5",
        title="EUR/USD Volatility Expansion",
        rationale="Tests atr_14 parameterized indicator threshold.",
        entry_trigger=ConditionRule(feature="close", operator="cross_above", threshold="donchian_high"),
        filters=[
            ConditionRule(feature="atr", operator="gt", threshold="atr_14"),
        ],
        exit_rule=ConditionRule(feature="close", operator="cross_below", threshold="donchian_low"),
        session="global_24_7",
        risk_percent=1.0,
        parameters={"donchian_period": 20},
        parameter_bounds=[],
    )

    spec = compile_structured_hypothesis_to_spec(hypo, "EUR/USD", "M5", validate=True)
    input_ids = {inp.id for inp in spec.inputs}
    assert "donchian" in input_ids
    assert "atr" in input_ids
    assert "atr_14" in input_ids

    mock_candles = _generate_synthetic_candles(count=200, symbol="EUR/USD")
    inst = get_instrument_specification("EUR/USD")
    res = evaluate_preflight_signal_density(spec, mock_candles, inst)
    assert res.reason != "COMPILE_ERROR"
    if res.funnel:
        assert "atr_14" not in res.funnel.unresolved_series


def test_parameter_name_in_condition_threshold_resolves():
    """Verify that using parameter name in threshold (e.g. atr_multiplier) substitutes numeric value and compiles cleanly."""
    hypo = StructuredHypothesis(
        theme="VOLATILITY_EXPANSION",
        timeframe="H1",
        title="ATR Multiplier Filter",
        rationale="Tests parameter name substitution.",
        entry_trigger=ConditionRule(feature="close", operator="cross_above", threshold="ema_fast"),
        filters=[
            ConditionRule(feature="atr", operator="gt", threshold="atr_multiplier"),
        ],
        exit_rule=ConditionRule(feature="close", operator="cross_below", threshold="ema_slow"),
        session="global_24_7",
        risk_percent=1.0,
        parameters={
            "fast_period": 9,
            "slow_period": 21,
            "atr_multiplier": 1.5,
            "atr_period": 14,
        },
        parameter_bounds=[],
    )

    spec = compile_structured_hypothesis_to_spec(hypo, "EUR/USD", "H1", validate=True)
    # Threshold in filter should be numeric "1.5"
    assert spec.entry.filters[0].b == "1.5"
    mock_candles = _generate_synthetic_candles(count=200, symbol="EUR/USD")
    inst = get_instrument_specification("EUR/USD")
    res = evaluate_preflight_signal_density(spec, mock_candles, inst)
    assert res.reason != "COMPILE_ERROR"


def test_semantic_literal_and_pseudo_percentile_healing():
    """Verify semantic strings heal cleanly while invalid pseudo-percentiles fail closed in favor of atr_percentile_rank."""
    import pytest

    from quantara.strategies.errors import CompileError

    bad_hypo = StructuredHypothesis(
        theme="MTF_TREND_CONTINUATION",
        timeframe="H1",
        title="Pseudo Percentile Rejected",
        rationale="Tests fail-closed rejection of atr_75th_percentile.",
        entry_trigger=ConditionRule(feature="mtf_bias", operator="eq", threshold="aligned"),
        filters=[
            ConditionRule(feature="atr", operator="gt", threshold="atr_75th_percentile"),
        ],
        exit_rule=ConditionRule(feature="close", operator="cross_below", threshold="ema_slow"),
        session="global_24_7",
        risk_percent=1.0,
        parameters={"fast_period": 9, "slow_period": 21, "atr_slow_period": 21},
        parameter_bounds=[],
    )
    with pytest.raises(CompileError, match="atr_percentile_rank"):
        compile_structured_hypothesis_to_spec(bad_hypo, "EUR/USD", "H1", validate=True)

    hypo = StructuredHypothesis(
        theme="MTF_TREND_CONTINUATION",
        timeframe="H1",
        title="Semantic Literal and Canonical Percentile Rank",
        rationale="Tests aligned semantic literal healing and atr_percentile_rank compilation.",
        entry_trigger=ConditionRule(feature="mtf_bias", operator="eq", threshold="aligned"),
        filters=[
            ConditionRule(feature="atr_percentile_rank", operator="gt", threshold="75"),
        ],
        exit_rule=ConditionRule(feature="close", operator="cross_below", threshold="ema_slow"),
        session="global_24_7",
        risk_percent=1.0,
        parameters={"fast_period": 9, "slow_period": 21, "atr_period": 14, "atr_rank_window": 100},
        parameter_bounds=[],
    )

    spec = compile_structured_hypothesis_to_spec(hypo, "EUR/USD", "H1", validate=True)
    assert spec.entry.condition.b == "1"
    assert spec.entry.filters[0].b == "75"
    mock_candles = _generate_synthetic_candles(count=200, symbol="EUR/USD")
    inst = get_instrument_specification("EUR/USD")
    res = evaluate_preflight_signal_density(spec, mock_candles, inst)
    assert res.reason != "COMPILE_ERROR"





