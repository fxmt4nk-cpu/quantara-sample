"""Throughput benchmark for AuthoritativeSimulator (Phase 5, Milestone M2)."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from quantara.backtesting.engine import AuthoritativeSimulator
from quantara.market_data import (
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    Timeframe,
    VolumeUnit,
)
from quantara.strategies.templates import build_ema_cross_spec


def _make_bench_candle(
    index: int,
    open_p: str,
    high_p: str,
    low_p: str,
    close_p: str,
    volume: str = "100.0",
    start_dt: datetime | None = None,
) -> NormalizedCandle:
    base_dt = start_dt or datetime(2026, 1, 1, tzinfo=UTC)
    bar_start = base_dt + timedelta(hours=index)
    bar_end = bar_start + timedelta(hours=1)
    return NormalizedCandle(
        instrument_id=UUID("11111111-1111-4111-8111-111111111111"),
        specification_id=UUID("22222222-2222-4222-8222-222222222222"),
        source_id=UUID("33333333-3333-4333-8333-333333333333"),
        mapping_id=UUID("44444444-4444-4444-8444-444444444444"),
        run_id=UUID("55555555-5555-4555-8555-555555555555"),
        timeframe=Timeframe.H1,
        bar_start_ns=int(bar_start.timestamp() * 1e9),
        bar_end_ns=int(bar_end.timestamp() * 1e9),
        open=Decimal(open_p),
        high=Decimal(high_p),
        low=Decimal(low_p),
        close=Decimal(close_p),
        volume=Decimal(volume),
        volume_unit=VolumeUnit.BASE,
        availability_time=bar_end,
        ingestion_time=bar_end,
    )


def test_authoritative_engine_throughput_benchmark() -> None:
    """Benchmark authoritative backtest engine processing speed."""
    inst = InstrumentSpecification(
        product_type=ProductType.CRYPTO,
        base="BTC",
        quote="USD",
        venue="binance",
        tick_size=Decimal("0.1"),
        contract_multiplier=Decimal("1"),
        volume_unit=VolumeUnit.BASE,
    )

    n_bars = 2_000
    base_dt = datetime(2026, 1, 1, tzinfo=UTC)
    candles = [
        _make_bench_candle(
            i,
            str(Decimal("100.0") + Decimal((i * 13) % 47)),
            str(Decimal("105.0") + Decimal((i * 13) % 47)),
            str(Decimal("95.0") + Decimal((i * 13) % 47)),
            str(Decimal("102.0") + Decimal((i * 13) % 47)),
            volume="50.0",
            start_dt=base_dt,
        )
        for i in range(n_bars)
    ]

    spec = build_ema_cross_spec(
        "btc_bench", uuid4(), uuid4(), fast_period=10, slow_period=30, atr_period=14
    )
    sim = AuthoritativeSimulator()

    start_time = time.perf_counter()
    result = sim.run(spec, candles, inst)
    elapsed = time.perf_counter() - start_time

    bars_per_sec = n_bars / elapsed
    print(
        f"\nThroughput: {bars_per_sec:.1f} bars/sec "
        f"({n_bars} bars in {elapsed:.3f}s, {len(result.fills)} fills)"
    )

    # Assert sanity and throughput: should process at least 200 bars/sec under shared vCPU load
    assert bars_per_sec >= 200.0
    assert result.metrics.total_trades > 0
