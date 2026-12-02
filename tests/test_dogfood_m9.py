"""Tests for Milestone M9: Dogfood Baseline Strategies (EMA Cross / RSI) in E2E Pipeline."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from quantara.judge import StrategyState
from quantara.market_data import (
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    Timeframe,
    VolumeUnit,
)
from quantara.pipeline import StrategyPipelineRunner
from quantara.strategies.templates import build_ema_cross_spec, build_rsi_reversion_spec
from quantara.validation import (
    ParameterRange,
    SearchSpace,
)


def _make_trending_candles(count: int = 80) -> tuple[NormalizedCandle, ...]:
    """Generate realistic synthetic crypto candles with trend and oscillations."""
    candles = []
    base_dt = datetime(2026, 1, 1, tzinfo=UTC)
    price = Decimal("100.0")

    for i in range(count):
        # 12-bar trend cycle
        if (i // 8) % 2 == 0:
            price += Decimal("2.5")
        else:
            price -= Decimal("2.0")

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
            high=price + Decimal("1.5"),
            low=price - Decimal("1.5"),
            close=price + Decimal("0.8"),
            volume=Decimal("150.0"),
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


def test_dogfood_ema_cross_baseline_pipeline_run(
    btc_instrument: InstrumentSpecification,
) -> None:
    candles = _make_trending_candles(80)
    hypo_id = uuid4()
    lineage_id = uuid4()

    ema_spec = build_ema_cross_spec(
        strategy_key="dogfood_ema_cross",
        hypothesis_id=hypo_id,
        hypothesis_lineage_id=lineage_id,
        fast_period=4,
        slow_period=10,
        stop_atr_k=Decimal("2.0"),
    )

    space = SearchSpace(
        parameters=(
            ParameterRange("fast_period", (3, 4, 5)),
            ParameterRange("slow_period", (8, 10, 12)),
        )
    )

    runner = StrategyPipelineRunner()
    result = runner.run_pipeline(
        spec=ema_spec,
        candles=candles,
        instrument=btc_instrument,
        search_space=space,
        num_folds=3,
        placebo_trials=10,
        allow_test_shortfall=True,
    )

    # Invariants verification
    assert result.strategy_spec == ema_spec
    assert result.plan.plan_cardinality == 9
    assert result.wfo_result.num_folds == 3
    assert result.robustness_report.canary.all_matched is True
    assert len(result.robustness_report.cost_stress) == 4
    assert result.wfo_decision is not None

    # Check state machine progression
    assert result.final_state in (
        StrategyState.FAILED,
        StrategyState.VALIDATED,
        StrategyState.ROBUSTNESS_TESTED,
        StrategyState.OOS_VALIDATED,
    )

    # Multiplicity ledger check
    ledger = runner.multiplicity_tracker.get_ledger(lineage_id)
    assert ledger.n_space_lineage == 9
    assert ledger.n_ledger_runs == 1


def test_dogfood_rsi_reversion_baseline_pipeline_run(
    btc_instrument: InstrumentSpecification,
) -> None:
    candles = _make_trending_candles(80)
    hypo_id = uuid4()
    lineage_id = uuid4()

    rsi_spec = build_rsi_reversion_spec(
        strategy_key="dogfood_rsi_reversion",
        hypothesis_id=hypo_id,
        hypothesis_lineage_id=lineage_id,
        rsi_period=7,
        oversold=Decimal("30"),
        overbought=Decimal("70"),
        stop_atr_k=Decimal("1.5"),
    )

    space = SearchSpace(
        parameters=(
            ParameterRange("rsi_period", (5, 7, 10)),
            ParameterRange("oversold", (25, 30, 35)),
        )
    )

    runner = StrategyPipelineRunner()
    result = runner.run_pipeline(
        spec=rsi_spec,
        candles=candles,
        instrument=btc_instrument,
        search_space=space,
        num_folds=3,
        placebo_trials=10,
        allow_test_shortfall=True,
    )

    assert result.strategy_spec == rsi_spec
    assert result.plan.plan_cardinality == 9
    assert result.robustness_report.canary.all_matched is True
    assert result.wfo_result.num_folds == 3

    ledger = runner.multiplicity_tracker.get_ledger(lineage_id)
    assert ledger.n_space_lineage == 9
    assert ledger.n_ledger_runs == 1
