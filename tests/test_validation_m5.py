"""Tests for Purged Walk-Forward Orchestrator and Lineage Multiplicity Ledger (Milestone M5)."""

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
    LineageMultiplicityTracker,
    ParameterRange,
    SearchSpace,
    ValidationPlan,
    WalkForwardOrchestrator,
    generate_purged_wfo_folds,
    slice_candles_by_range,
)


def _make_sample_candles(count: int = 100) -> tuple[NormalizedCandle, ...]:
    candles = []
    base_dt = datetime(2026, 1, 1, tzinfo=UTC)
    price = Decimal("100.0")

    for i in range(count):
        # Create a wavy upward/downward pattern to trigger EMA crosses
        if (i // 10) % 2 == 0:
            price += Decimal("2.0")
        else:
            price -= Decimal("1.5")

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


def test_purged_wfo_fold_generation_and_temporal_invariance() -> None:
    candles = _make_sample_candles(100)
    folds = generate_purged_wfo_folds(
        candles=candles,
        num_folds=4,
        train_ratio=Decimal("0.5"),
        purge_pct=Decimal("0.02"),
        embargo_pct=Decimal("0.02"),
    )

    assert len(folds) >= 2
    for fold in folds:
        # Check strict non-overlap and monotonic ordering
        assert fold.train_start_ns < fold.train_end_ns
        assert fold.train_end_ns <= fold.purge_start_ns
        assert fold.purge_start_ns <= fold.purge_end_ns
        assert fold.purge_end_ns <= fold.test_start_ns
        assert fold.test_start_ns < fold.test_end_ns
        assert fold.test_end_ns <= fold.embargo_start_ns
        assert fold.embargo_start_ns <= fold.embargo_end_ns

        # Slicing invariance
        train_candles = slice_candles_by_range(candles, fold.train_start_ns, fold.train_end_ns)
        test_candles = slice_candles_by_range(candles, fold.test_start_ns, fold.test_end_ns)

        assert len(train_candles) > 0
        assert len(test_candles) > 0
        assert train_candles[-1].bar_end_ns <= test_candles[0].bar_start_ns


def test_lineage_multiplicity_tracker_and_search_space() -> None:
    tracker = LineageMultiplicityTracker()
    lineage_id = uuid4()
    hypo_id = uuid4()

    # Search space: 3 fast EMAs x 3 slow EMAs x 2 stop ATRs = 18 candidates
    space = SearchSpace(
        parameters=(
            ParameterRange(name="fast_period", values=(10, 15, 20)),
            ParameterRange(name="slow_period", values=(40, 50, 60)),
            ParameterRange(name="atr_k", values=(Decimal("1.5"), Decimal("2.0"))),
        )
    )
    assert space.cardinality == 18

    # Register plan
    plan1 = tracker.register_plan(
        lineage_id=lineage_id,
        hypothesis_id=hypo_id,
        search_space=space,
        num_folds=5,
    )
    assert plan1.plan_cardinality == 18

    # N_space_lineage is 18. N_eff should be max(0, 18, 50) = 50 baseline minimum
    assert tracker.calculate_n_eff(lineage_id) == 50

    # Record 10 runs
    for i in range(10):
        tracker.record_run(
            lineage_id=lineage_id,
            strategy_id=f"strat_{i}",
            plan_id=plan1.plan_id,
            is_success=True,
            sharpe_ratio=Decimal("1.2"),
        )

    ledger = tracker.get_ledger(lineage_id)
    assert ledger.n_ledger_runs == 10
    assert ledger.n_space_lineage == 18
    assert tracker.calculate_n_eff(lineage_id) == 50

    # Register a second plan under same lineage (anti-gaming cumulative penalty)
    space2 = SearchSpace(
        parameters=(
            ParameterRange(name="rsi_period", values=(7, 14, 21, 28)),
            ParameterRange(name="threshold", values=(20, 25, 30, 70, 75, 80)),
        )
    )
    assert space2.cardinality == 24

    tracker.register_plan(
        lineage_id=lineage_id,
        hypothesis_id=hypo_id,
        search_space=space2,
    )

    # Cumulative search space is 18 + 24 = 42
    ledger = tracker.get_ledger(lineage_id)
    assert ledger.n_space_lineage == 42
    assert tracker.calculate_n_eff(lineage_id) == 50

    # Add a massive sweep of 200 combinations
    big_space = SearchSpace(
        parameters=(
            ParameterRange(name="p1", values=tuple(range(10))),
            ParameterRange(name="p2", values=tuple(range(20))),
        )
    )
    assert big_space.cardinality == 200
    tracker.register_plan(
        lineage_id=lineage_id,
        hypothesis_id=hypo_id,
        search_space=big_space,
    )

    ledger = tracker.get_ledger(lineage_id)
    assert ledger.n_space_lineage == 242
    # N_eff now reflects cumulative search space: max(10, 242, 50) = 242
    assert tracker.calculate_n_eff(lineage_id) == 242

    # Cross-correlation adjustment
    # N_eff,corr = 242 * (1 - 0.5) + 0.5 = 121 + 0.5 = 122 (rounded)
    corr_n = tracker.calculate_n_eff(lineage_id, cross_correlation=Decimal("0.5"))
    assert corr_n == 122


def test_ad_hoc_unplanned_candidate_penalty() -> None:
    tracker = LineageMultiplicityTracker()
    lineage_id = uuid4()

    # Ad-hoc point candidate without pre-registered plan incurs N_eff >= 1000 penalty
    n_eff = tracker.calculate_n_eff(lineage_id, ad_hoc_penalty=True)
    assert n_eff == 1000


def test_walk_forward_orchestrator_execution(btc_instrument: InstrumentSpecification) -> None:
    candles = _make_sample_candles(120)
    hypo_id = uuid4()
    lineage_id = uuid4()
    spec = build_ema_cross_spec(
        strategy_key="test_wfo_ema",
        hypothesis_id=hypo_id,
        hypothesis_lineage_id=lineage_id,
        fast_period=5,
        slow_period=15,
        stop_atr_k=Decimal("2.0"),
    )

    plan = ValidationPlan(
        plan_id=uuid4(),
        hypothesis_lineage_id=lineage_id,
        hypothesis_id=hypo_id,
        search_space=SearchSpace(),
        num_folds=3,
        purge_pct=Decimal("0.02"),
        embargo_pct=Decimal("0.02"),
    )

    orchestrator = WalkForwardOrchestrator()
    result = orchestrator.evaluate_strategy(
        spec=spec,
        candles=candles,
        instrument=btc_instrument,
        plan=plan,
    )

    assert result.num_folds >= 2
    assert len(result.fold_evaluations) == result.num_folds
    for fold_eval in result.fold_evaluations:
        assert isinstance(fold_eval.train_sharpe, Decimal)
        assert isinstance(fold_eval.test_sharpe, Decimal)
        assert isinstance(fold_eval.test_return_pct, Decimal)
        assert fold_eval.test_trades >= 0
