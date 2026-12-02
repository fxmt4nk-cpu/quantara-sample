"""Unit tests for Condition Funnel diagnostics and unresolved series detection (Phase 1)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

from quantara.factory.data_feed import get_instrument_specification
from quantara.factory.hypothesis_schema import (
    ConditionRule,
    StructuredHypothesis,
    compile_structured_hypothesis_to_spec,
)
from quantara.factory.preflight import (
    compute_condition_funnel,
    evaluate_preflight_signal_density,
)
from quantara.market_data import InstrumentSpecification, NormalizedCandle, Timeframe


def _create_mock_instrument(symbol: str = "EUR/USD") -> InstrumentSpecification:
    return get_instrument_specification(symbol)


def _generate_synthetic_candles(count: int = 100, symbol: str = "EUR/USD") -> list[NormalizedCandle]:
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


def test_condition_funnel_trigger_never_fires():
    """Assert spec with trigger that never fires reports trigger=0 and combined=0."""
    symbol = "EUR/USD"
    candles = _generate_synthetic_candles(count=50, symbol=symbol)
    inst = _create_mock_instrument(symbol)

    # RSI > 200 is mathematically impossible (RSI is 0..100)
    hypo = StructuredHypothesis(
        theme="VOLATILITY_EXPANSION",
        timeframe="M15",
        title="Impossible Trigger Test",
        rationale="Testing zero trigger condition in funnel",
        entry_trigger=ConditionRule(
            feature="rsi",
            operator="gt",
            threshold=200,
        ),
        filters=[],
        session="global_24_7",
        risk_percent=1.0,
        parameters={"rsi_period": 14},
    )

    spec = compile_structured_hypothesis_to_spec(hypo, symbol=symbol, timeframe="M15", validate=False)
    funnel = compute_condition_funnel(spec=spec, candles=candles, instrument=inst)

    assert funnel.total_bars == 50
    assert funnel.session_bars == 50
    assert funnel.trigger_bars == 0
    assert funnel.combined_bars == 0
    assert funnel.trades_count == 0
    assert "trigger=0" in funnel.compact_str()
    assert "combined=0" in funnel.compact_str()


def test_condition_funnel_reports_unresolved_series():
    """Assert spec with unknown threshold series reports the unresolved series name."""
    symbol = "EUR/USD"
    candles = _generate_synthetic_candles(count=50, symbol=symbol)
    inst = _create_mock_instrument(symbol)

    hypo = StructuredHypothesis(
        theme="LONDON_OPEN_LIQUIDITY_SWEEP",
        timeframe="M15",
        title="Unresolved Series Test",
        rationale="Testing unresolved threshold series identification",
        entry_trigger=ConditionRule(
            feature="liquidity_sweep",
            operator="cross_above",
            threshold="non_existent_asian_high_series",
        ),
        filters=[
            ConditionRule(
                feature="atr",
                operator="gt",
                threshold="unmapped_atr_sma_series",
            )
        ],
        session="global_24_7",
        risk_percent=1.0,
        parameters={},
    )

    spec = compile_structured_hypothesis_to_spec(hypo, symbol=symbol, timeframe="M15", validate=False)
    funnel = compute_condition_funnel(spec=spec, candles=candles, instrument=inst)

    assert len(funnel.unresolved_series) >= 1
    assert "non_existent_asian_high_series" in funnel.unresolved_series
    assert "unmapped_atr_sma_series" in funnel.unresolved_series
    assert "unresolved=" in funnel.compact_str()


def test_preflight_signal_density_attaches_funnel():
    """Assert evaluate_preflight_signal_density attaches diagnostic funnel."""
    symbol = "EUR/USD"
    candles = _generate_synthetic_candles(count=50, symbol=symbol)
    inst = _create_mock_instrument(symbol)

    hypo = StructuredHypothesis(
        theme="VOLATILITY_EXPANSION",
        timeframe="M15",
        title="Attached Funnel Test",
        rationale="Testing funnel presence on PreflightResult",
        entry_trigger=ConditionRule(
            feature="rsi",
            operator="gt",
            threshold=99,
        ),
        filters=[],
        session="global_24_7",
        risk_percent=1.0,
        parameters={"rsi_period": 14},
    )

    spec = compile_structured_hypothesis_to_spec(hypo, symbol=symbol, timeframe="M15")
    res = evaluate_preflight_signal_density(spec=spec, candles=candles, instrument=inst)

    assert not res.passed
    assert res.funnel is not None
    assert res.funnel.total_bars == 50
    assert isinstance(res.funnel.compact_str(), str)
    assert isinstance(res.funnel.to_dict(), dict)
