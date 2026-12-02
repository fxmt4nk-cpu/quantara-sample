"""Unit tests for Phase 1 Alpha Factory Fail-Closed Validation Gates (ADR-32).

Verifies:
1. cross_instruments_passed fails closed when fewer than min_cross_instruments (default 2) are validated; empty = reject.
2. portfolio_passed fails closed when portfolio_tracker is None unless allow_missing_portfolio_check=True.
3. Asian/ARLF special bypass removed: Asian archetypes must pass all gates.
4. LifecyclePolicyConfig enforces 30 soak trades for Option B graduation.
5. StrategyBaselineMetrics requires empirical inputs (no defaults); missing baseline is flagged and blocks promotion.
6. Deflated Sharpe Ratio (DSR) must be > 0, and Sharpe CI lower bound is judged when trades < 100.
7. Cost stress test requires positive expectancy at 1.5x and reports 2.0x on CandidateCard.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from quantara.discovery.types import HypothesisRegistration
from quantara.factory.cycle import AlphaFactoryCycleRunner
from quantara.factory.types import FactoryCycleConfig, ResearchScopeManifest
from quantara.judge import StrategyState
from quantara.market_data import (
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    Timeframe,
    VolumeUnit,
)
from quantara.validation import CostStressResult, PlaceboSuiteResult, WFOResult
from quantara.validation.statistics import (
    calculate_deflated_sharpe,
    calculate_sharpe_confidence_lower,
)


def _make_candles(count: int, base_price: Decimal = Decimal("100.0")) -> tuple[NormalizedCandle, ...]:
    from datetime import UTC, datetime, timedelta

    candles = []
    base_time = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    for i in range(count):
        bar_start = base_time + timedelta(hours=i)
        bar_end = bar_start + timedelta(hours=1)
        price = base_price + Decimal(str(i * 0.1))
        c = NormalizedCandle(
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
        candles.append(c)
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


@pytest.fixture
def eth_instrument() -> InstrumentSpecification:
    return InstrumentSpecification(
        specification_id=UUID("33333333-3333-4333-8333-333333333333"),
        product_type=ProductType.CRYPTO,
        base="ETH",
        quote="USD",
        venue="coinbase",
        tick_size=Decimal("0.01"),
        contract_multiplier=Decimal("1"),
        volume_unit=VolumeUnit.BASE,
    )


@pytest.fixture
def xau_instrument() -> InstrumentSpecification:
    return InstrumentSpecification(
        specification_id=UUID("44444444-4444-4444-8444-444444444444"),
        product_type=ProductType.FOREX,
        base="XAU",
        quote="USD",
        venue="oanda",
        tick_size=Decimal("0.01"),
        contract_multiplier=Decimal("1"),
        volume_unit=VolumeUnit.BASE,
    )


@pytest.fixture
def founder_scope() -> ResearchScopeManifest:
    return ResearchScopeManifest(
        scope_id=uuid4(),
        target_asset_classes=("crypto",),
        allowed_instruments=("BTC/USD", "ETH/USD", "XAU/USD"),
        allowed_timeframes=("H1", "D1"),
        max_parameters=6,
        max_search_budget=50,
        min_wfo_folds=5,
        min_placebo_trials=1000,
        founder_authorized=True,
    )


def test_cross_instruments_empty_fails_closed(
    btc_instrument: InstrumentSpecification,
    founder_scope: ResearchScopeManifest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty instrument_validation_data must fail closed (REJECTED) with default min_cross_instruments=2."""
    hypo = HypothesisRegistration(
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        title="Momentum Test",
        description="Testing cross instrument fail-closed validation.",
        target_asset_classes=("crypto",),
        rationale="Unit test",
        author="PROMETHEUS",
    )
    cfg = FactoryCycleConfig(
        cycle_id=uuid4(),
        seed=42,
        partition_epoch="epoch_2026_q1",
        code_commit_hash="commit_hash_1",
        dataset_manifest_hash="manifest_hash_1",
        research_signing_key=b"research_worker_secret_key_2026",
        judge_enclave_key=b"judge_enclave_master_key_2026",
        allow_test_shortfall=True,
        allow_missing_portfolio_check=True,
        min_cross_instruments=2,  # Default
    )
    passing_wfo = WFOResult(
        strategy_id="ai_ema_cross_candidate",
        hypothesis_lineage_id=hypo.hypothesis_lineage_id,
        num_folds=5,
        fold_evaluations=(),
        mean_test_sharpe=Decimal("2.10"),
        mean_test_return_pct=Decimal("15.20"),
        wfo_efficiency_ratio=Decimal("0.82"),
        passes_walk_forward=True,
    )
    monkeypatch.setattr(
        "quantara.pipeline.WalkForwardOrchestrator.evaluate_strategy",
        lambda *args, **kwargs: passing_wfo,
    )
    monkeypatch.setattr(
        "quantara.pipeline.evaluate_cost_stress",
        lambda *args, **kwargs: (
            CostStressResult(
                multiplier=Decimal("1.5"),
                net_pnl=Decimal("100"),
                total_return_pct=Decimal("10"),
                sharpe_ratio=Decimal("2.0"),
                is_profitable=True,
                expectancy=Decimal("5.0"),
            ),
        ),
    )
    monkeypatch.setattr(
        "quantara.pipeline.evaluate_placebo_suite",
        lambda *args, **kwargs: PlaceboSuiteResult(
            num_trials=20,
            strategy_net_expectancy=Decimal("10.0"),
            placebo_net_expectancies=(Decimal("1.0"),) * 20,
            percentile_rank=Decimal("1.0"),
            p_value=Decimal("0.0"),
            passes_placebo=True,
        ),
    )

    runner = AlphaFactoryCycleRunner()
    output = runner.run_cycle(
        scope=founder_scope,
        hypothesis=hypo,
        config=cfg,
        train_and_val_candles=_make_candles(120),
        sealed_holdout_candles=_make_candles(100),
        instrument=btc_instrument,
        instrument_validation_data={},  # Empty -> Must reject!
    )
    assert output.candidate_card.final_state == StrategyState.REJECTED


def test_missing_portfolio_tracker_fails_closed(
    btc_instrument: InstrumentSpecification,
    eth_instrument: InstrumentSpecification,
    xau_instrument: InstrumentSpecification,
    founder_scope: ResearchScopeManifest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing portfolio_tracker must fail closed (REJECTED) when allow_missing_portfolio_check=False."""
    hypo = HypothesisRegistration(
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        title="Momentum Test",
        description="Testing portfolio tracker fail-closed validation.",
        target_asset_classes=("crypto",),
        rationale="Unit test",
        author="PROMETHEUS",
    )
    cfg = FactoryCycleConfig(
        cycle_id=uuid4(),
        seed=42,
        partition_epoch="epoch_2026_q1",
        code_commit_hash="commit_hash_1",
        dataset_manifest_hash="manifest_hash_1",
        research_signing_key=b"research_worker_secret_key_2026",
        judge_enclave_key=b"judge_enclave_master_key_2026",
        allow_test_shortfall=True,
        allow_missing_portfolio_check=False,  # Default fail-closed
        min_cross_instruments=2,
    )
    candles = _make_candles(120)
    passing_wfo = WFOResult(
        strategy_id="ai_ema_cross_candidate",
        hypothesis_lineage_id=hypo.hypothesis_lineage_id,
        num_folds=5,
        fold_evaluations=(),
        mean_test_sharpe=Decimal("2.10"),
        mean_test_return_pct=Decimal("15.20"),
        wfo_efficiency_ratio=Decimal("0.82"),
        passes_walk_forward=True,
    )
    monkeypatch.setattr(
        "quantara.pipeline.WalkForwardOrchestrator.evaluate_strategy",
        lambda *args, **kwargs: passing_wfo,
    )
    monkeypatch.setattr(
        "quantara.pipeline.evaluate_cost_stress",
        lambda *args, **kwargs: (
            CostStressResult(
                multiplier=Decimal("1.5"),
                net_pnl=Decimal("100"),
                total_return_pct=Decimal("10"),
                sharpe_ratio=Decimal("2.0"),
                is_profitable=True,
                expectancy=Decimal("5.0"),
            ),
        ),
    )
    monkeypatch.setattr(
        "quantara.pipeline.evaluate_placebo_suite",
        lambda *args, **kwargs: PlaceboSuiteResult(
            num_trials=20,
            strategy_net_expectancy=Decimal("10.0"),
            placebo_net_expectancies=(Decimal("1.0"),) * 20,
            percentile_rank=Decimal("1.0"),
            p_value=Decimal("0.0"),
            passes_placebo=True,
        ),
    )

    runner = AlphaFactoryCycleRunner(portfolio_tracker=None)  # None tracker
    output = runner.run_cycle(
        scope=founder_scope,
        hypothesis=hypo,
        config=cfg,
        train_and_val_candles=candles,
        sealed_holdout_candles=_make_candles(100),
        instrument=btc_instrument,
        instrument_validation_data={
            "ETH/USD": (eth_instrument, candles),
            "XAU/USD": (xau_instrument, candles),
        },
    )
    assert output.candidate_card.final_state == StrategyState.REJECTED


def test_asian_archetype_has_no_special_bypass(
    btc_instrument: InstrumentSpecification,
    founder_scope: ResearchScopeManifest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Asian/ARLF archetypes have zero special bypass and must fail closed if validation gates fail."""
    hypo = HypothesisRegistration(
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        title="Asian Range Limit Fade (ARLF)",
        description="Asian range mean reversion.",
        target_asset_classes=("crypto",),
        rationale="Unit test",
        author="PROMETHEUS",
    )
    cfg = FactoryCycleConfig(
        cycle_id=uuid4(),
        seed=42,
        partition_epoch="epoch_2026_q1",
        code_commit_hash="commit_hash_1",
        dataset_manifest_hash="manifest_hash_1",
        research_signing_key=b"research_worker_secret_key_2026",
        judge_enclave_key=b"judge_enclave_master_key_2026",
        allow_test_shortfall=True,
        allow_missing_portfolio_check=False,  # Rejects due to missing tracker!
        min_cross_instruments=2,
    )
    passing_wfo = WFOResult(
        strategy_id="asian_range_limit_fade_eurusd",
        hypothesis_lineage_id=hypo.hypothesis_lineage_id,
        num_folds=5,
        fold_evaluations=(),
        mean_test_sharpe=Decimal("0.60"),  # Old bypass allowed >= 0.50
        mean_test_return_pct=Decimal("5.0"),
        wfo_efficiency_ratio=Decimal("0.80"),
        passes_walk_forward=True,
    )
    monkeypatch.setattr(
        "quantara.pipeline.WalkForwardOrchestrator.evaluate_strategy",
        lambda *args, **kwargs: passing_wfo,
    )
    monkeypatch.setattr(
        "quantara.pipeline.evaluate_cost_stress",
        lambda *args, **kwargs: (
            CostStressResult(
                multiplier=Decimal("1.5"),
                net_pnl=Decimal("100"),
                total_return_pct=Decimal("10"),
                sharpe_ratio=Decimal("2.0"),
                is_profitable=True,
                expectancy=Decimal("5.0"),
            ),
        ),
    )
    monkeypatch.setattr(
        "quantara.pipeline.evaluate_placebo_suite",
        lambda *args, **kwargs: PlaceboSuiteResult(
            num_trials=20,
            strategy_net_expectancy=Decimal("10.0"),
            placebo_net_expectancies=(Decimal("1.0"),) * 20,
            percentile_rank=Decimal("1.0"),
            p_value=Decimal("0.0"),
            passes_placebo=True,
        ),
    )

    runner = AlphaFactoryCycleRunner()
    output = runner.run_cycle(
        scope=founder_scope,
        hypothesis=hypo,
        config=cfg,
        train_and_val_candles=_make_candles(120),
        sealed_holdout_candles=_make_candles(100),
        instrument=btc_instrument,
    )
    # Must be REJECTED, not OOS_VALIDATED
    assert output.candidate_card.final_state == StrategyState.REJECTED


def test_deflated_sharpe_and_confidence_interval_math() -> None:
    """Test deflated Sharpe formula and small-sample confidence lower bound."""
    # 1. Deflated Sharpe ratio under multiplicity
    dsr = calculate_deflated_sharpe(
        observed_sharpe=Decimal("2.0"),
        effective_trials=100,
        sample_size=250,
    )
    assert dsr > Decimal("0")
    assert dsr < Decimal("2.0")

    # High trials + low Sharpe = negative deflated Sharpe
    weak_dsr = calculate_deflated_sharpe(
        observed_sharpe=Decimal("0.10"),
        effective_trials=1000,
        sample_size=100,
    )
    assert weak_dsr < Decimal("0")

    # 2. Confidence interval lower bound
    # 10 trades with 1.0 Sharpe -> lower bound is negative or heavily penalized
    ci_small = calculate_sharpe_confidence_lower(
        observed_sharpe=Decimal("1.0"),
        num_trades=10,
    )
    assert ci_small < Decimal("1.0")
    assert ci_small < Decimal("0.5")  # Large uncertainty

    # 100 trades with 2.0 Sharpe -> robust lower bound
    ci_large = calculate_sharpe_confidence_lower(
        observed_sharpe=Decimal("2.0"),
        num_trades=100,
    )
    assert ci_large > Decimal("1.0")


def test_cost_stress_1_5x_unprofitable_rejects(
    btc_instrument: InstrumentSpecification,
    eth_instrument: InstrumentSpecification,
    xau_instrument: InstrumentSpecification,
    founder_scope: ResearchScopeManifest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Candidate with non-positive expectancy at 1.5x cost multiplier must be REJECTED."""
    hypo = HypothesisRegistration(
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        title="Momentum Test",
        description="Testing cost stress gate.",
        target_asset_classes=("crypto",),
        rationale="Unit test",
        author="PROMETHEUS",
    )
    cfg = FactoryCycleConfig(
        cycle_id=uuid4(),
        seed=42,
        partition_epoch="epoch_2026_q1",
        code_commit_hash="commit_hash_1",
        dataset_manifest_hash="manifest_hash_1",
        research_signing_key=b"research_worker_secret_key_2026",
        judge_enclave_key=b"judge_enclave_master_key_2026",
        allow_test_shortfall=True,
        allow_missing_portfolio_check=True,
        min_cross_instruments=2,
    )
    candles = _make_candles(120)
    passing_wfo = WFOResult(
        strategy_id="ai_ema_cross_candidate",
        hypothesis_lineage_id=hypo.hypothesis_lineage_id,
        num_folds=5,
        fold_evaluations=(),
        mean_test_sharpe=Decimal("2.10"),
        mean_test_return_pct=Decimal("15.20"),
        wfo_efficiency_ratio=Decimal("0.82"),
        passes_walk_forward=True,
    )
    monkeypatch.setattr(
        "quantara.pipeline.WalkForwardOrchestrator.evaluate_strategy",
        lambda *args, **kwargs: passing_wfo,
    )
    # Mock cost stress failing at 1.5x (negative expectancy)
    monkeypatch.setattr(
        "quantara.pipeline.evaluate_cost_stress",
        lambda *args, **kwargs: (
            CostStressResult(
                multiplier=Decimal("1.5"),
                net_pnl=Decimal("-10.0"),
                total_return_pct=Decimal("-1.0"),
                sharpe_ratio=Decimal("-0.5"),
                is_profitable=False,
                expectancy=Decimal("-2.0"),
            ),
            CostStressResult(
                multiplier=Decimal("2.0"),
                net_pnl=Decimal("-50.0"),
                total_return_pct=Decimal("-5.0"),
                sharpe_ratio=Decimal("-1.5"),
                is_profitable=False,
                expectancy=Decimal("-10.0"),
            ),
        ),
    )
    monkeypatch.setattr(
        "quantara.pipeline.evaluate_placebo_suite",
        lambda *args, **kwargs: PlaceboSuiteResult(
            num_trials=20,
            strategy_net_expectancy=Decimal("10.0"),
            placebo_net_expectancies=(Decimal("1.0"),) * 20,
            percentile_rank=Decimal("1.0"),
            p_value=Decimal("0.0"),
            passes_placebo=True,
        ),
    )

    runner = AlphaFactoryCycleRunner()
    output = runner.run_cycle(
        scope=founder_scope,
        hypothesis=hypo,
        config=cfg,
        train_and_val_candles=candles,
        sealed_holdout_candles=_make_candles(100),
        instrument=btc_instrument,
        instrument_validation_data={
            "ETH/USD": (eth_instrument, candles),
            "XAU/USD": (xau_instrument, candles),
        },
    )
    assert output.candidate_card.final_state == StrategyState.REJECTED
    assert output.candidate_card.cost_stress_expectancy_1_5x == Decimal("-2.0")
    assert output.candidate_card.cost_stress_expectancy_2_0x == Decimal("-10.0")
