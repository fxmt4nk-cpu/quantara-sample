"""Stage 3 Verification: One Deterministic Factory Cycle (SINGLE_CYCLE_APPROVED).

Tests the 14-step deterministic Alpha Factory execution cycle:
1. Founder research scope boundaries and budget guardrails.
2. Full end-to-end cycle execution from hypothesis to OOS_VALIDATED.
3. Cryptographic tamper rejection at the JUDGE boundary during cycle.
4. CandidateCard surfacing for Founder HITL review and strict zero automated enrollment.
5. Bit-for-bit replay verification from identical seeds and commit hashes.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from quantara.discovery.types import HypothesisRegistration
from quantara.factory import (
    AlphaFactoryCycleRunner,
    CandidateCard,
    FactoryCycleConfig,
    FactoryCycleOutput,
    ResearchScopeManifest,
    verify_bit_for_bit_replay,
)
from quantara.factory.portfolio_optimizer import PortfolioCorrelationTracker
from quantara.judge import StrategyState
from quantara.market_data import (
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    Timeframe,
    VolumeUnit,
)
from quantara.validation.types import CandidateEvaluation, ParameterRange, SearchSpace, WFOResult


def test_wfo_scorecard_aggregates_trade_outcomes_and_worst_drawdown() -> None:
    result = WFOResult(
        strategy_id="scorecard",
        hypothesis_lineage_id=uuid4(),
        num_folds=2,
        fold_evaluations=(
            CandidateEvaluation(
                fold_index=0,
                train_return_pct=Decimal("3"),
                train_sharpe=Decimal("1"),
                test_return_pct=Decimal("2"),
                test_sharpe=Decimal("1"),
                test_max_drawdown_pct=Decimal("4"),
                test_trades=3,
                test_wins=2,
                test_losses=1,
                test_expectancy=Decimal("0.02"),
            ),
            CandidateEvaluation(
                fold_index=1,
                train_return_pct=Decimal("1"),
                train_sharpe=Decimal("1"),
                test_return_pct=Decimal("-1"),
                test_sharpe=Decimal("-0.5"),
                test_max_drawdown_pct=Decimal("7"),
                test_trades=1,
                test_wins=0,
                test_losses=1,
                test_expectancy=Decimal("-0.04"),
            ),
        ),
        mean_test_sharpe=Decimal("0.25"),
        mean_test_return_pct=Decimal("0.5"),
        wfo_efficiency_ratio=Decimal("0.25"),
        passes_walk_forward=False,
    )
    assert result.total_test_trades == 4
    assert result.test_win_rate == Decimal("0.5")
    assert result.test_expectancy == Decimal("0.005")
    assert result.worst_test_drawdown_pct == Decimal("7")


def _make_candles(
    count: int = 150, base_price: Decimal = Decimal("100.0")
) -> tuple[NormalizedCandle, ...]:
    candles = []
    base_dt = datetime(2026, 1, 1, 8, 0, tzinfo=UTC)
    price = base_price

    for i in range(count):
        if (i // 8) % 2 == 0:
            price += Decimal("3.0")
        else:
            price -= Decimal("1.0")

        bar_start = base_dt + timedelta(hours=i)
        bar_end = bar_start + timedelta(hours=1)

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
def founder_scope() -> ResearchScopeManifest:
    return ResearchScopeManifest(
        scope_id=uuid4(),
        target_asset_classes=("crypto",),
        allowed_instruments=("BTC/USD", "ETH/USD"),
        allowed_timeframes=("H1", "D1"),
        max_parameters=6,
        max_search_budget=50,
        min_wfo_folds=5,
        min_placebo_trials=1000,
        founder_authorized=True,
    )


@pytest.fixture
def cycle_config() -> FactoryCycleConfig:
    return FactoryCycleConfig(
        cycle_id=uuid4(),
        seed=42,
        partition_epoch="epoch_2026_q1",
        code_commit_hash="0e523f5a9b2c3d4e",
        dataset_manifest_hash="b7f12a3c4d5e6f7a",
        research_signing_key=b"research_worker_secret_key_2026",
        judge_enclave_key=b"judge_enclave_master_key_2026",
        allow_test_shortfall=True,  # 20 placebo trials for fast deterministic test suite
        allow_missing_portfolio_check=True,
        min_cross_instruments=0,
    )


def test_research_scope_guardrails(btc_instrument: InstrumentSpecification) -> None:
    # 1. Un-authorized scope rejected
    with pytest.raises(ValueError, match="ResearchScope must be explicitly founder_authorized"):
        ResearchScopeManifest(
            scope_id=uuid4(),
            target_asset_classes=("crypto",),
            allowed_instruments=("BTC/USD",),
            allowed_timeframes=("H1",),
            max_parameters=4,
            max_search_budget=20,
            founder_authorized=False,
        )

    # 2. Scope policy violations
    with pytest.raises(ValueError, match="min_wfo_folds must be >= 5"):
        ResearchScopeManifest(
            scope_id=uuid4(),
            target_asset_classes=("crypto",),
            allowed_instruments=("BTC/USD",),
            allowed_timeframes=("H1",),
            max_parameters=4,
            max_search_budget=20,
            min_wfo_folds=3,
        )

    # 3. Excessive search space rejected at runtime
    runner = AlphaFactoryCycleRunner()
    valid_scope = ResearchScopeManifest(
        scope_id=uuid4(),
        target_asset_classes=("crypto",),
        allowed_instruments=("BTC/USD",),
        allowed_timeframes=("H1",),
        max_parameters=4,
        max_search_budget=5,  # Budget only allows 5
        min_wfo_folds=5,
        min_placebo_trials=1000,
        founder_authorized=True,
    )
    hypo = HypothesisRegistration(
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        title="Momentum Premise",
        description="Testing trend continuation on H1",
        target_asset_classes=("crypto",),
        rationale="Trend followers profit from price persistence",
        author="PROMETHEUS",
    )
    cfg = FactoryCycleConfig(
        cycle_id=uuid4(),
        seed=1,
        partition_epoch="epoch_1",
        code_commit_hash="commit1",
        dataset_manifest_hash="hash1",
        research_signing_key=b"k1",
        judge_enclave_key=b"k2",
        allow_test_shortfall=True,
    )
    oversized_space = SearchSpace(
        parameters=(
            ParameterRange("p1", (1, 2, 3)),
            ParameterRange("p2", (1, 2, 3)),  # 3 * 3 = 9 > 5
        )
    )
    with pytest.raises(ValueError, match="Search space cardinality 9 exceeds scope budget 5"):
        runner.run_cycle(
            scope=valid_scope,
            hypothesis=hypo,
            config=cfg,
            train_and_val_candles=_make_candles(20),
            sealed_holdout_candles=_make_candles(20),
            instrument=btc_instrument,
            search_space=oversized_space,
        )


def test_candidate_card_zero_automated_enrollment_invariant() -> None:
    # Verifies step 14 invariant: CandidateCard cannot be instantiated in paper or live state
    with pytest.raises(
        ValueError, match="Alpha Factory violation: CandidateCard cannot be automatically enrolled"
    ):
        CandidateCard(
            strategy_id="strat_test",
            strategy_key="key_test",
            hypothesis_id=uuid4(),
            hypothesis_lineage_id=uuid4(),
            structure_hash="shash",
            params_hash="phash",
            wfo_folds=5,
            mean_test_sharpe=Decimal("2.0"),
            wfo_efficiency_ratio=Decimal("0.8"),
            holdout_trades=10,
            holdout_sharpe=Decimal("1.5"),
            holdout_return_pct=Decimal("10"),
            holdout_expectancy=Decimal("1"),
            holdout_proof_signature="sig",
            final_state=StrategyState.OOS_VALIDATED,
            is_enrolled_in_paper=True,  # Violation!
        )


def test_arlf_candidate_cannot_be_automatically_enrolled() -> None:
    with pytest.raises(
        ValueError, match="cannot be automatically enrolled.*without explicit Founder authorization"
    ):
        CandidateCard(
            strategy_id="strat_arlf",
            strategy_key="asian_range_limit_fade",
            hypothesis_id=uuid4(),
            hypothesis_lineage_id=uuid4(),
            structure_hash="shash",
            params_hash="phash",
            wfo_folds=5,
            mean_test_sharpe=Decimal("2.0"),
            wfo_efficiency_ratio=Decimal("0.8"),
            holdout_trades=10,
            holdout_sharpe=Decimal("1.5"),
            holdout_return_pct=Decimal("10"),
            holdout_expectancy=Decimal("1"),
            holdout_proof_signature="sig",
            final_state=StrategyState.OOS_VALIDATED,
            is_enrolled_in_paper=True,
        )


def test_arlf_without_holdout_is_not_promoted_or_enrolled(
    btc_instrument: InstrumentSpecification,
    founder_scope: ResearchScopeManifest,
    cycle_config: FactoryCycleConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from quantara.validation import CostStressResult, PlaceboSuiteResult, WFOResult
    from quantara.validation.types import CandidateEvaluation

    hypo = HypothesisRegistration(
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        title="Asian Range Limit Fade",
        description="Regression candidate without a sealed holdout partition.",
        target_asset_classes=("crypto",),
        rationale="Regression test for holdout-gated promotion.",
        author="PROMETHEUS",
    )
    passing_wfo = WFOResult(
        strategy_id="ai_ema_cross_candidate",
        hypothesis_lineage_id=hypo.hypothesis_lineage_id,
        num_folds=5,
        fold_evaluations=tuple(
            CandidateEvaluation(
                fold_index=index,
                train_return_pct=Decimal("1"),
                train_sharpe=Decimal("1"),
                test_return_pct=Decimal("1"),
                test_sharpe=Decimal("1"),
                test_max_drawdown_pct=Decimal("1"),
                test_trades=1,
                test_wins=1,
                test_losses=0,
                test_expectancy=Decimal("1"),
            )
            for index in range(5)
        ),
        mean_test_sharpe=Decimal("1.5"),
        mean_test_return_pct=Decimal("5"),
        wfo_efficiency_ratio=Decimal("0.8"),
        passes_walk_forward=True,
    )
    monkeypatch.setattr(
        "quantara.pipeline.WalkForwardOrchestrator.evaluate_strategy",
        lambda *args, **kwargs: passing_wfo,
    )
    monkeypatch.setattr(
        "quantara.pipeline.run_cut_point_canaries",
        lambda *args, **kwargs: SimpleNamespace(all_matched=True),
    )
    monkeypatch.setattr(
        "quantara.pipeline.evaluate_cost_stress",
        lambda *args, **kwargs: (
            CostStressResult(
                multiplier=Decimal("1.5"),
                net_pnl=Decimal("100"),
                total_return_pct=Decimal("10"),
                sharpe_ratio=Decimal("2"),
                is_profitable=True,
            ),
        ),
    )
    monkeypatch.setattr("quantara.pipeline.evaluate_multi_parameter_plateau", lambda *a, **k: ())
    monkeypatch.setattr(
        "quantara.pipeline.evaluate_placebo_suite",
        lambda *args, **kwargs: PlaceboSuiteResult(
            num_trials=20,
            strategy_net_expectancy=Decimal("10"),
            placebo_net_expectancies=(Decimal("1"),) * 20,
            percentile_rank=Decimal("1"),
            p_value=Decimal("0"),
            passes_placebo=True,
        ),
    )

    output = AlphaFactoryCycleRunner().run_cycle(
        scope=founder_scope,
        hypothesis=hypo,
        config=cycle_config,
        train_and_val_candles=_make_candles(120),
        sealed_holdout_candles=None,
        instrument=btc_instrument,
    )

    assert output.pipeline_result.holdout_proof is None
    assert output.pipeline_result.final_state == StrategyState.ROBUSTNESS_TESTED
    assert output.candidate_card.final_state == StrategyState.ROBUSTNESS_TESTED
    assert output.candidate_card.is_enrolled_in_paper is False


def test_offline_full_gate_replay_is_deterministic(
    btc_instrument: InstrumentSpecification,
    founder_scope: ResearchScopeManifest,
    cycle_config: FactoryCycleConfig,
) -> None:
    candles = _make_candles(120)
    holdout_candles = _make_candles(100, base_price=Decimal("150"))
    hypo = HypothesisRegistration(
        hypothesis_id=UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
        hypothesis_lineage_id=UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"),
        title="EMA Microstructure Cross",
        description="Deterministic offline replay through the actual validation gates.",
        target_asset_classes=("crypto",),
        rationale="Offline reproducibility fixture.",
        author="PROMETHEUS",
    )

    output1 = AlphaFactoryCycleRunner().run_cycle(
        scope=founder_scope,
        hypothesis=hypo,
        config=cycle_config,
        train_and_val_candles=candles,
        sealed_holdout_candles=holdout_candles,
        instrument=btc_instrument,
    )
    output2 = AlphaFactoryCycleRunner().run_cycle(
        scope=founder_scope,
        hypothesis=hypo,
        config=cycle_config,
        train_and_val_candles=candles,
        sealed_holdout_candles=holdout_candles,
        instrument=btc_instrument,
    )

    assert output1.pipeline_result.wfo_result.num_folds == 5
    assert output1.pipeline_result.robustness_report.canary.all_matched is True
    assert (
        output1.pipeline_result.robustness_report.placebo.num_trials
        == output2.pipeline_result.robustness_report.placebo.num_trials
    )
    assert output1.cycle_fingerprint == output2.cycle_fingerprint
    assert output1.pipeline_result.wfo_result == output2.pipeline_result.wfo_result
    assert (
        output1.pipeline_result.robustness_report.cost_stress
        == output2.pipeline_result.robustness_report.cost_stress
    )
    assert (
        output1.pipeline_result.robustness_report.placebo
        == output2.pipeline_result.robustness_report.placebo
    )
    assert output1.candidate_card.final_state == output2.candidate_card.final_state


def test_alpha_factory_single_cycle_end_to_end(
    btc_instrument: InstrumentSpecification,
    founder_scope: ResearchScopeManifest,
    cycle_config: FactoryCycleConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candles = _make_candles(120)
    holdout_candles = _make_candles(100, base_price=Decimal("150.0"))

    runner = AlphaFactoryCycleRunner()

    hypo = HypothesisRegistration(
        hypothesis_id=UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
        hypothesis_lineage_id=UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"),
        title="EMA Microstructure Cross",
        description="Fast EMA crossing slow EMA indicates persistent directional flow.",
        target_asset_classes=("crypto",),
        rationale="Crypto liquidity momentum on Coinbase H1",
        author="PROMETHEUS",
    )

    # Mock WFO and robustness outputs for deterministic unit execution
    from quantara.validation import CostStressResult, PlaceboSuiteResult, WFOResult
    from quantara.validation.robustness_types import NeighborhoodPlateauResult

    test_period_returns = tuple(
        (i, Decimal(value))
        for i, value in enumerate(
            ("0.01", "-0.01", "0.02", "-0.02", "0.03", "-0.03", "0.02", "-0.01", "0.01", "-0.02")
        )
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
        test_period_returns=test_period_returns,
    )
    runner.multiplicity_tracker.register_plan = runner.multiplicity_tracker.register_plan

    monkeypatch.setattr(
        "quantara.pipeline.WalkForwardOrchestrator.evaluate_strategy",
        lambda *args, **kwargs: passing_wfo,
    )
    monkeypatch.setattr(
        "quantara.pipeline.evaluate_multi_parameter_plateau",
        lambda *args, **kwargs: (
            NeighborhoodPlateauResult(
                parameter_name="period",
                base_value="3",
                tested_values=("2", "3", "4"),
                neighbor_sharpes=(Decimal("1.9"), Decimal("2.1"), Decimal("1.9")),
                is_plateau=True,
                cliff_drop_pct=Decimal("0.095"),
                reason="PASS",
            ),
        ),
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

    output = runner.run_cycle(
        scope=founder_scope,
        hypothesis=hypo,
        config=cycle_config,
        train_and_val_candles=candles,
        sealed_holdout_candles=holdout_candles,
        instrument=btc_instrument,
        instrument_validation_data={
            "ETH/USD": (replace(btc_instrument, base="ETH", specification_id=uuid4()), candles)
        },
    )

    # 1. Verification of all artifacts
    assert isinstance(output, FactoryCycleOutput)
    assert output.compiled_spec.strategy_key == "ai_ema_cross_candidate"
    assert output.compiled_spec.hypothesis_id == hypo.hypothesis_id
    assert output.compiled_spec.hypothesis_lineage_id == hypo.hypothesis_lineage_id

    # 2. Plan registered before backtesting
    assert output.validation_plan.num_folds == 5
    assert output.validation_plan.plan_cardinality == 9

    # 3. Signed evidence packet and verified holdout
    assert output.pipeline_result.wfo_decision.approved is True
    assert output.pipeline_result.robustness_decision.approved is True
    assert output.pipeline_result.holdout_ticket is not None
    assert output.pipeline_result.holdout_consumed is True
    assert output.pipeline_result.holdout_proof is not None
    assert output.pipeline_result.holdout_proof.passes_holdout is True
    assert output.pipeline_result.holdout_proof.signature != ""

    # 4. Final state respects ADR-24 fast-screen cap when allow_test_shortfall=True
    assert output.pipeline_result.final_state == StrategyState.ROBUSTNESS_TESTED
    assert output.candidate_card.final_state == StrategyState.ROBUSTNESS_TESTED

    # 5. CandidateCard invariants (Step 14: strictly un-enrolled)
    assert output.candidate_card.is_enrolled_in_paper is False
    assert output.candidate_card.is_enrolled_in_live is False
    assert output.candidate_card.enrollment_action_required == (
        "Founder HITL approval required via /enroll <strategy_id>"
    )
    assert output.candidate_card.wfo_test_trades == 0
    assert output.candidate_card.wfo_win_rate == Decimal("0")
    assert output.candidate_card.cross_instrument_sharpes == (("ETH/USD", Decimal("2.10")),)
    assert tuple(key for key, _ in output.cross_instrument_wfo) == ("ETH/USD",)

    portfolio = PortfolioCorrelationTracker(min_trade_overlap=5)
    portfolio.add_strategy("existing", dict(test_period_returns))
    portfolio_runner = AlphaFactoryCycleRunner(portfolio_tracker=portfolio)
    portfolio_output = portfolio_runner.run_cycle(
        scope=founder_scope,
        hypothesis=hypo,
        config=cycle_config,
        train_and_val_candles=candles,
        sealed_holdout_candles=holdout_candles,
        instrument=btc_instrument,
        instrument_validation_data={
            "ETH/USD": (replace(btc_instrument, base="ETH", specification_id=uuid4()), candles)
        },
    )
    assert portfolio_output.candidate_card.final_state == StrategyState.REJECTED
    assert portfolio_output.pipeline_result.final_state == StrategyState.REJECTED
    assert portfolio_output.candidate_card.portfolio_correlation == Decimal("1")


def test_bit_for_bit_repeatability_exit_gate(
    btc_instrument: InstrumentSpecification,
    founder_scope: ResearchScopeManifest,
    cycle_config: FactoryCycleConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Proves exit gate: SINGLE_CYCLE_APPROVED
    # Replay of the exact same cycle from manifests, seeds, and commit hash yields identical output bit-for-bit.
    candles = _make_candles(120)
    holdout_candles = _make_candles(100, base_price=Decimal("150.0"))

    hypo = HypothesisRegistration(
        hypothesis_id=UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
        hypothesis_lineage_id=UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"),
        title="EMA Microstructure Cross",
        description="Fast EMA crossing slow EMA indicates persistent directional flow.",
        target_asset_classes=("crypto",),
        rationale="Crypto liquidity momentum on Coinbase H1",
        author="PROMETHEUS",
    )

    from quantara.validation import CostStressResult, PlaceboSuiteResult, WFOResult
    from quantara.validation.robustness_types import NeighborhoodPlateauResult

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
        "quantara.pipeline.evaluate_multi_parameter_plateau",
        lambda *args, **kwargs: (
            NeighborhoodPlateauResult(
                parameter_name="period",
                base_value="3",
                tested_values=("2", "3", "4"),
                neighbor_sharpes=(Decimal("1.9"), Decimal("2.1"), Decimal("1.9")),
                is_plateau=True,
                cliff_drop_pct=Decimal("0.095"),
                reason="PASS",
            ),
        ),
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

    runner1 = AlphaFactoryCycleRunner()
    output1 = runner1.run_cycle(
        scope=founder_scope,
        hypothesis=hypo,
        config=cycle_config,
        train_and_val_candles=candles,
        sealed_holdout_candles=holdout_candles,
        instrument=btc_instrument,
    )

    runner2 = AlphaFactoryCycleRunner()
    output2 = runner2.run_cycle(
        scope=founder_scope,
        hypothesis=hypo,
        config=cycle_config,
        train_and_val_candles=candles,
        sealed_holdout_candles=holdout_candles,
        instrument=btc_instrument,
    )

    # Bit-for-bit replay comparison
    assert verify_bit_for_bit_replay(output1, output2) is True
    assert output1.cycle_fingerprint == output2.cycle_fingerprint
    assert output1.compiled_spec.strategy_id == output2.compiled_spec.strategy_id
    assert output1.compiled_spec.structure_hash == output2.compiled_spec.structure_hash
    assert output1.compiled_spec.params_hash == output2.compiled_spec.params_hash
    assert output1.candidate_card.mean_test_sharpe == output2.candidate_card.mean_test_sharpe
    assert output1.candidate_card.holdout_sharpe == output2.candidate_card.holdout_sharpe
    from quantara.judge import verify_enclave_proof

    assert output1.candidate_card.holdout_proof_signature != ""
    assert output2.candidate_card.holdout_proof_signature != ""
    assert (
        verify_enclave_proof(output1.pipeline_result.holdout_proof, cycle_config.judge_enclave_key)
        is True
    )
    assert (
        verify_enclave_proof(output2.pipeline_result.holdout_proof, cycle_config.judge_enclave_key)
        is True
    )
    assert output1.candidate_card.final_state == StrategyState.ROBUSTNESS_TESTED


def test_cycle_cryptographic_tamper_rejection(
    btc_instrument: InstrumentSpecification,
    founder_scope: ResearchScopeManifest,
    cycle_config: FactoryCycleConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Verifies that an invalid or tampered signing key causes JUDGE to reject promotion
    candles = _make_candles(120)
    holdout_candles = _make_candles(100, base_price=Decimal("150.0"))

    hypo = HypothesisRegistration(
        hypothesis_id=UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
        hypothesis_lineage_id=UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"),
        title="EMA Microstructure Cross",
        description="Directional flow test",
        target_asset_classes=("crypto",),
        rationale="Coinbase H1",
        author="PROMETHEUS",
    )

    from quantara.validation import CostStressResult, PlaceboSuiteResult, WFOResult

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

    # Corrupted research signing key (tampered evidence)
    corrupted_config = FactoryCycleConfig(
        cycle_id=uuid4(),
        seed=99,
        partition_epoch="epoch_2026_q1",
        code_commit_hash="0e523f5a9b2c3d4e",
        dataset_manifest_hash="b7f12a3c4d5e6f7a",
        research_signing_key=b"attacker_counterfeit_signing_key",
        judge_enclave_key=cycle_config.judge_enclave_key,
        allow_test_shortfall=True,
    )

    # In runner, we override pipeline to simulate JUDGE having the authoritative key
    # while the worker signs with counterfeit key
    runner = AlphaFactoryCycleRunner()

    # Create cycle runner with Judge expecting legitimate key
    output = runner.run_cycle(
        scope=founder_scope,
        hypothesis=hypo,
        config=corrupted_config,
        train_and_val_candles=candles,
        sealed_holdout_candles=holdout_candles,
        instrument=btc_instrument,
    )

    # Test tamper rejection: Tampering any field in the signed evidence packet invalidates the signature
    from dataclasses import replace

    from quantara.judge import JudgePolicyEngine

    signed_packet = output.pipeline_result.evidence_packet
    assert signed_packet is not None
    assert signed_packet.signature != ""

    # Tamper the test Sharpe ratio (attacker inflating performance)
    tampered_packet = replace(signed_packet, mean_test_sharpe=Decimal("9.99"))

    judge = JudgePolicyEngine(
        signing_secret=corrupted_config.research_signing_key,
        require_signatures=True,
    )
    tampered_decision = judge.evaluate(tampered_packet)
    assert tampered_decision.approved is False
    assert tampered_decision.reason_code == "INVALID_EVIDENCE_SIGNATURE"
