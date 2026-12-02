"""Tests for Milestone M6: Robustness Suite (Neighborhood, Placebo, ATR/Cost Stress, Canaries)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from quantara.market_data import (
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    Timeframe,
    VolumeUnit,
)
from quantara.strategies.templates import build_ema_cross_spec
from quantara.validation import (
    evaluate_cost_stress,
    evaluate_neighborhood_plateau,
    evaluate_placebo_suite,
    run_cut_point_canaries,
)


def _make_candles(count: int = 60) -> tuple[NormalizedCandle, ...]:
    candles = []
    base_dt = datetime(2026, 1, 1, tzinfo=UTC)
    price = Decimal("100.0")

    for i in range(count):
        if (i // 6) % 2 == 0:
            price += Decimal("2.0")
        else:
            price -= Decimal("1.8")

        bar_start = base_dt + timedelta(hours=i)
        bar_end = bar_start + timedelta(hours=1)

        candle = NormalizedCandle(
            instrument_id=UUID("11111111-1111-4111-8111-111111111111"),
            specification_id=UUID("22222222-2222-4222-8222-222222222222"),
            source_id=UUID("33333333-3333-4333-8333-333333333333"),
            mapping_id=UUID("44444444-4444-4444-8444-444444444444"),
            run_id=UUID("55555555-5555-4555-8555-555555555555"),
            timeframe=Timeframe.H1,
            bar_start_ns=int(bar_start.timestamp() * 1e9),
            bar_end_ns=int(bar_end.timestamp() * 1e9),
            open=price,
            high=price + Decimal("1.0"),
            low=price - Decimal("1.0"),
            close=price + Decimal("0.5"),
            volume=Decimal("100.0"),
            volume_unit=VolumeUnit.BASE,
            availability_time=bar_end,
            ingestion_time=bar_end,
        )
        candles.append(candle)
    return tuple(candles)


@pytest.fixture
def btc_instrument() -> InstrumentSpecification:
    return InstrumentSpecification(
        specification_id=UUID("22222222-2222-4222-8222-222222222222"),
        product_type=ProductType.CRYPTO,
        base="BTC",
        quote="USD",
        venue="coinbase",
        tick_size=Decimal("0.1"),
        contract_multiplier=Decimal("1"),
        volume_unit=VolumeUnit.BASE,
    )


def test_cut_point_look_ahead_canary_passes_on_valid_engine(
    btc_instrument: InstrumentSpecification,
) -> None:
    candles = _make_candles(40)
    spec = build_ema_cross_spec(
        "canary_strat",
        uuid4(),
        uuid4(),
        fast_period=3,
        slow_period=8,
    )

    result = run_cut_point_canaries(
        spec=spec,
        candles=candles,
        instrument=btc_instrument,
        k_cuts=5,
        seed=12345,
    )

    assert result.all_matched is True
    assert len(result.cut_timestamps_ns) == 5
    assert result.state_divergence_details is None


def test_cost_multiplier_stress_testing(btc_instrument: InstrumentSpecification) -> None:
    candles = _make_candles(50)
    spec = build_ema_cross_spec(
        "stress_strat",
        uuid4(),
        uuid4(),
        fast_period=4,
        slow_period=10,
    )

    stress_results = evaluate_cost_stress(
        spec=spec,
        candles=candles,
        instrument=btc_instrument,
        multipliers=(Decimal("1.0"), Decimal("1.5"), Decimal("2.0"), Decimal("3.0")),
    )

    assert len(stress_results) == 4
    # Multiplier monotonic increase
    assert [r.multiplier for r in stress_results] == [
        Decimal("1.0"),
        Decimal("1.5"),
        Decimal("2.0"),
        Decimal("3.0"),
    ]
    # Under higher costs, net PnL should monotonically decrease or remain equal
    for i in range(len(stress_results) - 1):
        assert stress_results[i].net_pnl >= stress_results[i + 1].net_pnl


def test_parameter_neighborhood_plateau(btc_instrument: InstrumentSpecification) -> None:
    candles = _make_candles(50)
    spec = build_ema_cross_spec(
        "plateau_strat",
        uuid4(),
        uuid4(),
        fast_period=5,
        slow_period=15,
    )

    plateau_res = evaluate_neighborhood_plateau(
        spec=spec,
        candles=candles,
        instrument=btc_instrument,
        parameter_name="period",
        deltas=(-1, 0, 1),
    )

    assert plateau_res.parameter_name == "period"
    assert plateau_res.base_value == "5"
    assert len(plateau_res.tested_values) == 3
    assert len(plateau_res.neighbor_sharpes) == 3
    assert isinstance(plateau_res.is_plateau, bool)
    assert isinstance(plateau_res.cliff_drop_pct, Decimal)


def test_placebo_suite_circular_block_shift(btc_instrument: InstrumentSpecification) -> None:
    candles = _make_candles(40)
    spec = build_ema_cross_spec(
        "placebo_strat",
        uuid4(),
        uuid4(),
        fast_period=3,
        slow_period=8,
    )

    # Run smaller trial sample in unit test for performance (e.g. 20 runs)
    placebo_res = evaluate_placebo_suite(
        spec=spec,
        candles=candles,
        instrument=btc_instrument,
        num_trials=20,
        seed=999,
    )

    assert placebo_res.num_trials == 20
    assert len(placebo_res.placebo_net_expectancies) == 20
    assert isinstance(placebo_res.percentile_rank, Decimal)
    assert isinstance(placebo_res.p_value, Decimal)
    assert placebo_res.percentile_rank + placebo_res.p_value == Decimal("1")
    assert isinstance(placebo_res.passes_placebo, bool)
