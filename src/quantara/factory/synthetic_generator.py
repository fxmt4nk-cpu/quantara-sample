"""Synthetic Market Data Generator for Phase 10 Validation Benchmarking.

Provides mathematically rigorous, reproducible synthetic candle generators for 3 regimes:
1. PURE_NOISE: Gaussian random walk with zero drift and zero technical edge.
2. PLANTED_EDGE: Causal session-based edge (Asian range compression followed by
   London open breakout and persistent post-breakout directional drift).
3. DECAYING_EDGE: Strong planted edge in-sample that completely decays or reverses
   out-of-sample to trigger WFO decay / holdout rejection.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import numpy as np

from quantara.factory.data_feed import get_instrument_specification
from quantara.market_data import NormalizedCandle, Timeframe, VolumeUnit


def generate_synthetic_candle(
    instrument_id: UUID,
    specification_id: UUID,
    timeframe: Timeframe,
    bar_start_dt: datetime,
    duration_minutes: int,
    open_p: Decimal,
    high_p: Decimal,
    low_p: Decimal,
    close_p: Decimal,
    volume: Decimal = Decimal("1000"),
    volume_unit: VolumeUnit = VolumeUnit.BASE,
) -> NormalizedCandle:
    """Construct a well-formed NormalizedCandle."""
    b_start_ns = int(bar_start_dt.timestamp() * 1_000_000_000)
    bar_end_dt = bar_start_dt + timedelta(minutes=duration_minutes)
    b_end_ns = int(bar_end_dt.timestamp() * 1_000_000_000)
    return NormalizedCandle(
        instrument_id=instrument_id,
        specification_id=specification_id,
        source_id=uuid4(),
        mapping_id=uuid4(),
        run_id=uuid4(),
        timeframe=timeframe,
        bar_start_ns=b_start_ns,
        bar_end_ns=b_end_ns,
        open=open_p,
        high=high_p,
        low=low_p,
        close=close_p,
        volume=volume,
        volume_unit=volume_unit,
        availability_time=bar_end_dt,
        ingestion_time=bar_end_dt,
    )


def generate_pure_noise_candles(
    count: int = 1500,
    seed: int = 42,
    symbol: str = "EUR/USD",
    timeframe: Timeframe = Timeframe.M15,
    base_price: Decimal = Decimal("1.1000"),
    volatility: float = 0.0004,
) -> tuple[NormalizedCandle, ...]:
    """Generate a pure Gaussian random walk with zero drift and no technical structure."""
    rng = np.random.default_rng(seed)
    inst = get_instrument_specification(symbol)
    inst_id = uuid4()
    spec_id = inst.specification_id

    duration_mins = 15 if timeframe == Timeframe.M15 else (60 if timeframe == Timeframe.H1 else 15)
    base_dt = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)

    candles: list[NormalizedCandle] = []
    current_price = float(base_price)

    returns = rng.normal(loc=0.0, scale=volatility, size=count)

    for i in range(count):
        bar_start = base_dt + timedelta(minutes=duration_mins * i)
        open_val = current_price
        ret = returns[i]
        close_val = max(0.0001, open_val * math.exp(ret))

        # Intrabar spread
        wick_high = abs(rng.normal(0.0, volatility * 0.4))
        wick_low = abs(rng.normal(0.0, volatility * 0.4))

        high_val = max(open_val, close_val) + wick_high
        low_val = min(open_val, close_val) - wick_low

        c = generate_synthetic_candle(
            instrument_id=inst_id,
            specification_id=spec_id,
            timeframe=timeframe,
            bar_start_dt=bar_start,
            duration_minutes=duration_mins,
            open_p=Decimal(f"{open_val:.5f}"),
            high_p=Decimal(f"{high_val:.5f}"),
            low_p=Decimal(f"{low_val:.5f}"),
            close_p=Decimal(f"{close_val:.5f}"),
            volume=Decimal(str(int(rng.uniform(800, 1500)))),
            volume_unit=inst.volume_unit,
        )
        candles.append(c)
        current_price = close_val

    return tuple(candles)


def generate_planted_edge_candles(
    count: int = 1500,
    seed: int = 42,
    symbol: str = "EUR/USD",
    timeframe: Timeframe = Timeframe.M15,
    base_price: Decimal = Decimal("1.1000"),
    cycle_period: int = 28,
) -> tuple[NormalizedCandle, ...]:
    """Generate candles with causal aperiodic trend edge and near-zero net drift.

    Alternates expansion legs (+step) and pullback legs (-step) with randomized phase
    durations drawn per regime. Aperiodicity prevents circular-shift placebos from locking
    onto a fixed period, while causal EMA crossovers consistently capture each upward leg
    with high WFO efficiency and neighborhood plateau stability.
    """
    inst = get_instrument_specification(symbol)
    inst_id = uuid4()
    spec_id = inst.specification_id

    duration_mins = 15 if timeframe == Timeframe.M15 else (60 if timeframe == Timeframe.H1 else 15)
    base_dt = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)

    rng = np.random.default_rng(seed)
    candles: list[NormalizedCandle] = []
    current_price = float(base_price)
    min_phase = max(10, (cycle_period // 2) - 2)
    max_phase = max(min_phase + 2, (cycle_period // 2) + 8)
    # 0 = expansion (+), 1 = pullback (-), 2 = consolidation (0)
    phase_type = 0
    phase_remaining = int(rng.integers(min_phase, max_phase))

    for i in range(count):
        bar_start = base_dt + timedelta(minutes=duration_mins * i)
        if phase_remaining <= 0:
            phase_type = (phase_type + 1) % 3
            if phase_type == 2:
                phase_remaining = int(rng.integers(18, 42))
            else:
                phase_remaining = int(rng.integers(min_phase, max_phase))
        phase_remaining -= 1

        if phase_type == 0:
            step = 0.00065
        elif phase_type == 1:
            step = -0.00065
        else:
            step = 0.0
        jitter = float(rng.normal(0.0, 0.00025 if phase_type != 2 else 0.00018))
        current_price += (step + jitter)
        open_val = current_price - step * 0.5
        close_val = current_price
        high_val = max(open_val, close_val) + 0.00015
        low_val = min(open_val, close_val) - 0.00015

        c = generate_synthetic_candle(
            instrument_id=inst_id,
            specification_id=spec_id,
            timeframe=timeframe,
            bar_start_dt=bar_start,
            duration_minutes=duration_mins,
            open_p=Decimal(f"{open_val:.5f}"),
            high_p=Decimal(f"{high_val:.5f}"),
            low_p=Decimal(f"{low_val:.5f}"),
            close_p=Decimal(f"{close_val:.5f}"),
            volume=Decimal("1000"),
            volume_unit=inst.volume_unit,
        )
        candles.append(c)

    return tuple(candles)


def generate_decaying_edge_candles(
    count: int = 1500,
    seed: int = 42,
    split_ratio: float = 0.60,
    symbol: str = "EUR/USD",
    timeframe: Timeframe = Timeframe.M15,
    base_price: Decimal = Decimal("1.1000"),
    cycle_period: int = 20,
) -> tuple[NormalizedCandle, ...]:
    """Generate candles where a strong in-sample edge decays completely or reverses out-of-sample.
    
    In-sample (bars 0 to split_ratio * count): Strong planted cyclical trend edge.
    Out-of-sample (bars split_ratio * count to count): Pure Gaussian noise with adverse drift
    causing WFO test fold metrics, holdout metrics, and DSR to collapse.
    """
    in_sample_count = int(count * split_ratio)
    oos_count = count - in_sample_count

    # 1. Generate strong in-sample planted edge
    is_candles = generate_planted_edge_candles(
        count=in_sample_count,
        seed=seed,
        symbol=symbol,
        timeframe=timeframe,
        base_price=base_price,
        cycle_period=cycle_period,
    )
    last_is_close = is_candles[-1].close

    # 2. Generate out-of-sample decaying/noise data starting from last IS close
    rng = np.random.default_rng(seed + 999)
    inst = get_instrument_specification(symbol)
    inst_id = is_candles[0].instrument_id
    spec_id = inst.specification_id

    duration_mins = 15 if timeframe == Timeframe.M15 else (60 if timeframe == Timeframe.H1 else 15)
    last_is_dt = is_candles[-1].availability_time

    oos_candles: list[NormalizedCandle] = []
    current_price = float(last_is_close)

    for i in range(oos_count):
        bar_start = last_is_dt + timedelta(minutes=duration_mins * i)
        open_val = current_price
        # Random noise with slight adverse chop / mean reversion to kill trend-following edge
        noise = rng.normal(-0.00008, 0.00045)
        close_val = max(0.0001, open_val + noise)

        wick_h = abs(rng.normal(0.0, 0.00015))
        wick_l = abs(rng.normal(0.0, 0.00015))
        high_val = max(open_val, close_val) + wick_h
        low_val = min(open_val, close_val) - wick_l

        c = generate_synthetic_candle(
            instrument_id=inst_id,
            specification_id=spec_id,
            timeframe=timeframe,
            bar_start_dt=bar_start,
            duration_minutes=duration_mins,
            open_p=Decimal(f"{open_val:.5f}"),
            high_p=Decimal(f"{high_val:.5f}"),
            low_p=Decimal(f"{low_val:.5f}"),
            close_p=Decimal(f"{close_val:.5f}"),
            volume=Decimal(str(int(rng.uniform(800, 1600)))),
            volume_unit=inst.volume_unit,
        )
        oos_candles.append(c)
        current_price = close_val

    return tuple(list(is_candles) + oos_candles)
