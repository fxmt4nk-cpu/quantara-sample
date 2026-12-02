"""Parity verification tests proving bit-for-bit equivalence between Phase 5 and 6 (ADR-22)."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

from quantara.backtesting.engine import prepare_feature_cache
from quantara.chronos.features import BarAccumulator, RealtimeFeatureEngine
from quantara.market_data import NormalizedCandle, Timeframe, VolumeUnit
from quantara.strategies.templates import build_ema_cross_spec, build_rsi_reversion_spec


def _make_candle(i: int, price: Decimal) -> NormalizedCandle:
    return NormalizedCandle(
        instrument_id=uuid4(),
        specification_id=uuid4(),
        source_id=uuid4(),
        mapping_id=uuid4(),
        run_id=uuid4(),
        timeframe=Timeframe.H1,
        bar_start_ns=i * 3600 * 1_000_000_000,
        bar_end_ns=(i + 1) * 3600 * 1_000_000_000,
        open=price,
        high=price + Decimal("2.0"),
        low=price - Decimal("2.0"),
        close=price,
        volume=Decimal("100.0"),
        volume_unit=VolumeUnit.BASE,
        availability_time=datetime.now(UTC),
        ingestion_time=datetime.now(UTC),
    )


def test_bar_accumulator_lifecycle() -> None:
    instrument_id = uuid4()
    bar = BarAccumulator(
        instrument_id=instrument_id,
        timeframe=Timeframe.M1,
        bar_start_ns=1_000_000_000,
        bar_end_ns=2_000_000_000,
    )
    # Trades within window
    assert bar.update_trade(Decimal("100.0"), Decimal("1.5"), 1_100_000_000) is True
    assert bar.update_trade(Decimal("105.0"), Decimal("2.0"), 1_500_000_000) is True
    assert bar.update_trade(Decimal("95.0"), Decimal("0.5"), 1_800_000_000) is True
    assert bar.update_trade(Decimal("102.0"), Decimal("1.0"), 1_900_000_000) is True

    # Out of window trades rejected
    assert bar.update_trade(Decimal("103.0"), Decimal("1.0"), 2_100_000_000) is False

    candle = bar.to_candle()
    assert candle is not None
    assert candle.open == Decimal("100.0")
    assert candle.high == Decimal("105.0")
    assert candle.low == Decimal("95.0")
    assert candle.close == Decimal("102.0")
    assert candle.volume == Decimal("5.0")


def test_feature_parity_ema_crossover() -> None:
    spec = build_ema_cross_spec(
        strategy_key="test_ema_cross",
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        fast_period=5,
        slow_period=10,
    )
    prices = [
        Decimal("100.0"),
        Decimal("102.0"),
        Decimal("101.0"),
        Decimal("105.0"),
        Decimal("107.0"),
        Decimal("106.0"),
        Decimal("108.0"),
        Decimal("110.0"),
        Decimal("109.0"),
        Decimal("112.0"),
        Decimal("115.0"),
    ]
    candles = [_make_candle(i, p) for i, p in enumerate(prices)]

    # Phase 5 offline cache calculation
    phase5_cache = prepare_feature_cache(spec, candles)
    last_idx = len(candles) - 1

    # Phase 6 real-time online calculation
    rt_engine = RealtimeFeatureEngine()
    phase6_context = rt_engine.build_feature_context(spec, candles)

    # Prove bit-for-bit identity
    for key, p5_series in phase5_cache.items():
        p5_val = p5_series[last_idx]
        p6_val = phase6_context.get(key)
        assert p5_val == p6_val, f"Parity mismatch on indicator {key}: P5={p5_val} != P6={p6_val}"


def test_feature_parity_rsi_reversion() -> None:
    spec = build_rsi_reversion_spec(
        strategy_key="test_rsi_reversion",
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        rsi_period=14,
        oversold=Decimal("30"),
        overbought=Decimal("70"),
    )
    # Generate 30 candles
    prices = [Decimal(f"{100 + (i % 7) - (i % 3)}") for i in range(30)]
    candles = [_make_candle(i, p) for i, p in enumerate(prices)]

    phase5_cache = prepare_feature_cache(spec, candles)
    last_idx = len(candles) - 1

    rt_engine = RealtimeFeatureEngine()
    phase6_context = rt_engine.build_feature_context(spec, candles)

    for key, p5_series in phase5_cache.items():
        p5_val = p5_series[last_idx]
        p6_val = phase6_context.get(key)
        assert p5_val == p6_val, f"Parity mismatch on indicator {key}: P5={p5_val} != P6={p6_val}"
