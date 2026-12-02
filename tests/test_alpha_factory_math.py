"""Comprehensive Mathematical and Data Contract Verification for Alpha Factory (Stage 1).

Tests all deterministic offline contracts:
1. Contextual Strategy Specification (`strategy-spec/2`) & Backward Compatibility.
2. Bi-Temporal Point-in-Time Causality & Delay Buffer.
3. Historical Macro News & Session Context Filtering.
4. Two-Stage Alpha vs Sizing Separation (Sizing cannot rescue failed alpha).
5. Real Nested Walk-Forward Optimizer (Candidate selection, parameter freezing, OOS evaluation).
6. Cumulative Lineage Multiplicity Ledger & Mandatory Ad-Hoc Penalty.
7. Deflated Sharpe Ratio (DSR) & Combinatorially Symmetric Cross-Validation (CSCV/PBO).
8. 1,000-Trial Circular Block Shift Placebo Engine.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from quantara.backtesting.engine import AuthoritativeSimulator
from quantara.market_data import (
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    Timeframe,
    VolumeUnit,
)
from quantara.research.asof import (
    PointInTimeRecord,
    PointInTimeViolationError,
    query_pit_records,
)
from quantara.strategies.context import (
    HistoricalNewsEvaluator,
    HistoricalNewsEvent,
    SessionEvaluator,
)
from quantara.strategies.errors import ForbiddenFieldError, SchemaValidationError
from quantara.strategies.spec import (
    ContextFilterSpec,
    NewsFilterSpec,
    RegimeFilterSpec,
    SessionFilterSpec,
    StrategySpec,
    parse_strategy_spec,
)
from quantara.strategies.templates import build_ema_cross_spec
from quantara.validation import (
    LineageMultiplicityTracker,
    ParameterRange,
    SearchSpace,
    ValidationPlan,
    WalkForwardOrchestrator,
    calculate_cscv_pbo,
    calculate_dsr,
    evaluate_placebo_suite,
)


def _make_test_candles(count: int = 120) -> tuple[NormalizedCandle, ...]:
    candles = []
    base_dt = datetime(2026, 1, 1, 8, 0, tzinfo=UTC)
    price = Decimal("100.0")

    for i in range(count):
        # Oscillating wave to generate trade signals
        if (i // 10) % 2 == 0:
            price += Decimal("2.0")
        else:
            price -= Decimal("1.8")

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
def crypto_instrument() -> InstrumentSpecification:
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


# ==============================================================================
# 1. Strategy Specification (`strategy-spec/2`) Tests
# ==============================================================================


def test_strategy_spec_v2_contextual_fields_and_backward_compatibility() -> None:
    hypo_id = uuid4()
    lineage_id = uuid4()

    # Base v1 spec without context
    spec_v1 = build_ema_cross_spec("test_v1", hypo_id, lineage_id, fast_period=5, slow_period=15)
    assert spec_v1.schema_version == "strategy-spec/1"
    assert spec_v1.context is None

    # Serialization preserves v1 structure without context key
    dict_v1 = spec_v1.to_dict()
    assert "context" not in dict_v1
    parsed_v1 = parse_strategy_spec(dict_v1)
    assert parsed_v1.context is None
    assert parsed_v1.structure_hash == spec_v1.structure_hash

    # v2 spec with context filters
    context = ContextFilterSpec(
        session=SessionFilterSpec(
            allowed_sessions=("LONDON", "NEW_YORK"),
            exit_on_session_close=True,
        ),
        news=NewsFilterSpec(
            blackout_pre_event_minutes=30,
            blackout_post_event_minutes=30,
            impact_levels=("HIGH",),
            currencies=("USD", "EUR"),
        ),
        regime=RegimeFilterSpec(
            allowed_trend_regimes=("TRENDING_UP",),
            allowed_volatility_regimes=("NORMAL", "HIGH"),
        ),
    )

    spec_v2 = StrategySpec(
        schema_version="strategy-spec/2",
        strategy_key="test_v2",
        hypothesis_id=hypo_id,
        hypothesis_lineage_id=lineage_id,
        universe=spec_v1.universe,
        inputs=spec_v1.inputs,
        entry=spec_v1.entry,
        exit=spec_v1.exit,
        execution=spec_v1.execution,
        risk_and_sizing=spec_v1.risk_and_sizing,
        parameters=spec_v1.parameters,
        context=context,
    )

    dict_v2 = spec_v2.to_dict()
    assert "context" in dict_v2
    assert dict_v2["context"]["session"]["exit_on_session_close"] is True

    parsed_v2 = parse_strategy_spec(dict_v2)
    assert parsed_v2.context is not None
    assert parsed_v2.context.session.allowed_sessions == ("LONDON", "NEW_YORK")
    assert parsed_v2.context.news.blackout_pre_event_minutes == 30
    assert parsed_v2.structure_hash == spec_v2.structure_hash

    # Context alters structure hash
    assert spec_v2.structure_hash != spec_v1.structure_hash

    # Prohibited code injection rejection in context
    malicious_dict = dict(dict_v2)
    malicious_dict["context"] = {"code": "import os; os.system('ls')"}
    with pytest.raises(ForbiddenFieldError):
        parse_strategy_spec(malicious_dict)


def test_strategy_spec_v1_rejects_context_without_upgrade() -> None:
    hypo_id = uuid4()
    lineage_id = uuid4()
    spec_v1 = build_ema_cross_spec("test_v1", hypo_id, lineage_id)

    with pytest.raises(SchemaValidationError, match="Context filters require 'strategy-spec/2'"):
        StrategySpec(
            schema_version="strategy-spec/1",
            strategy_key="invalid_v1",
            hypothesis_id=hypo_id,
            hypothesis_lineage_id=lineage_id,
            universe=spec_v1.universe,
            inputs=spec_v1.inputs,
            entry=spec_v1.entry,
            exit=spec_v1.exit,
            context=ContextFilterSpec(session=SessionFilterSpec(allowed_sessions=("LONDON",))),
        )


# ==============================================================================
# 2. Point-in-Time Data Contract Tests
# ==============================================================================


def test_point_in_time_records_and_delay_buffer() -> None:
    t_effective = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    t_known_initial = datetime(2026, 1, 1, 12, 0, 30, tzinfo=UTC)  # 30s after event
    t_known_revised = datetime(2026, 1, 1, 12, 5, 0, tzinfo=UTC)  # 5m after event

    manifest_hash = "manifest_sha256_abcdef123456"

    rec1 = PointInTimeRecord(
        effective_time=t_effective,
        known_at=t_known_initial,
        value=Decimal("150.0"),
        revision_id="rev_001",
        source="macro_cpi",
        dataset_manifest_hash=manifest_hash,
    )

    rec2 = PointInTimeRecord(
        effective_time=t_effective,
        known_at=t_known_revised,
        value=Decimal("152.5"),  # revised print
        revision_id="rev_002",
        source="macro_cpi",
        dataset_manifest_hash=manifest_hash,
    )

    records = [rec1, rec2]

    # Query at 12:01:00 with 60s delay buffer
    # Cutoff = 12:01:00 - 60s = 12:00:00. rec1 was known at 12:00:30 > 12:00:00 -> NO records returned
    q1 = query_pit_records(
        records,
        decision_time=datetime(2026, 1, 1, 12, 1, 0, tzinfo=UTC),
        min_vendor_delay_seconds=60,
    )
    assert len(q1) == 0

    # Query at 12:01:31 (Cutoff = 12:00:31 >= 12:00:30) -> rec1 returned, rec2 NOT yet available
    q2 = query_pit_records(
        records,
        decision_time=datetime(2026, 1, 1, 12, 1, 31, tzinfo=UTC),
        min_vendor_delay_seconds=60,
    )
    assert len(q2) == 1
    assert q2[0].revision_id == "rev_001"
    assert q2[0].value == Decimal("150.0")

    # Query at 12:06:01 (Cutoff = 12:05:01 >= 12:05:00) -> rec2 overrides rec1 (latest point-in-time revision)
    q3 = query_pit_records(
        records,
        decision_time=datetime(2026, 1, 1, 12, 6, 1, tzinfo=UTC),
        min_vendor_delay_seconds=60,
    )
    assert len(q3) == 1
    assert q3[0].revision_id == "rev_002"
    assert q3[0].value == Decimal("152.5")

    # Integrity verification: unexpected manifest hash raises
    with pytest.raises(PointInTimeViolationError, match="Manifest hash mismatch"):
        query_pit_records(
            records,
            decision_time=datetime(2026, 1, 1, 12, 10, 0, tzinfo=UTC),
            expected_manifest_hash="different_manifest_hash",
        )


# ==============================================================================
# 3. Macroeconomic News and Session Context Tests
# ==============================================================================


def test_session_evaluator_and_historical_news_blackout() -> None:
    # London session: 08:00 - 16:30 UTC
    sess_spec = SessionFilterSpec(allowed_sessions=("LONDON",), exit_on_session_close=True)

    london_morning = datetime(2026, 1, 1, 9, 30, tzinfo=UTC)
    london_after_hours = datetime(2026, 1, 1, 18, 0, tzinfo=UTC)

    assert SessionEvaluator.is_in_session(london_morning, sess_spec) is True
    assert SessionEvaluator.is_in_session(london_after_hours, sess_spec) is False

    # Final bar before close: 16:00 is final 1-hour bar ending at 17:00 (outside London)
    bar_16h = datetime(2026, 1, 1, 16, 0, tzinfo=UTC)
    assert SessionEvaluator.is_session_close(bar_16h, sess_spec, bar_duration_seconds=3600) is True

    # Historical News Evaluator
    nfp_event = HistoricalNewsEvent(
        event_id="nfp_2026_01",
        currency="USD",
        impact_level="HIGH",
        scheduled_time=datetime(2026, 1, 2, 13, 30, tzinfo=UTC),
        release_time=datetime(2026, 1, 2, 13, 30, tzinfo=UTC),
        known_at=datetime(2026, 1, 2, 13, 30, 5, tzinfo=UTC),
        actual_val="250K",
        forecast_val="180K",
        previous_val="175K",
        revision_id="orig",
        dataset_manifest_hash="hash_news_v1",
    )

    news_spec = NewsFilterSpec(
        blackout_pre_event_minutes=15,
        blackout_post_event_minutes=15,
        impact_levels=("HIGH",),
    )

    news_eval = HistoricalNewsEvaluator([nfp_event])

    # 13:10 -> Before blackout
    assert (
        news_eval.is_blackout(datetime(2026, 1, 2, 13, 10, tzinfo=UTC), news_spec, ("USD", "EUR"))
        is False
    )

    # 13:20 -> Inside 15m pre-event blackout window
    # But notice event is not yet known at 13:20 if known_at is release time.
    # Scheduled events are pre-known by calendar definition:
    scheduled_nfp = HistoricalNewsEvent(
        event_id="nfp_calendar",
        currency="USD",
        impact_level="HIGH",
        scheduled_time=datetime(2026, 1, 2, 13, 30, tzinfo=UTC),
        release_time=datetime(2026, 1, 2, 13, 30, tzinfo=UTC),
        known_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),  # Calendar known 1 day in advance
        actual_val=None,
        forecast_val="180K",
        previous_val="175K",
        revision_id="cal_001",
        dataset_manifest_hash="hash_news_v1",
    )
    cal_eval = HistoricalNewsEvaluator([scheduled_nfp])
    assert (
        cal_eval.is_blackout(datetime(2026, 1, 2, 13, 20, tzinfo=UTC), news_spec, ("USD", "EUR"))
        is True
    )

    # 13:40 -> Inside 15m post-event blackout window
    assert (
        cal_eval.is_blackout(datetime(2026, 1, 2, 13, 40, tzinfo=UTC), news_spec, ("USD", "EUR"))
        is True
    )

    # 13:50 -> After blackout window
    assert (
        cal_eval.is_blackout(datetime(2026, 1, 2, 13, 50, tzinfo=UTC), news_spec, ("USD", "EUR"))
        is False
    )


# ==============================================================================
# 4. Two-Stage Alpha vs Sizing Separation Tests
# ==============================================================================


def test_two_stage_alpha_evaluation_and_failure_short_circuit(
    crypto_instrument: InstrumentSpecification,
) -> None:
    candles = _make_test_candles(60)
    hypo_id = uuid4()
    lineage_id = uuid4()

    # Spec that generates trades
    good_spec = build_ema_cross_spec(
        "good_strat",
        hypo_id,
        lineage_id,
        fast_period=3,
        slow_period=8,
    )

    sim = AuthoritativeSimulator()
    alpha_res, portfolio_res = sim.run_two_stage(good_spec, candles, crypto_instrument)

    assert alpha_res.strategy_id == good_spec.strategy_id
    assert alpha_res.total_trades > 0
    assert isinstance(alpha_res.raw_expectancy, Decimal)
    assert isinstance(alpha_res.raw_sharpe, Decimal)

    # Invariant: If alpha quality passes, portfolio run is performed
    if alpha_res.passes_alpha_quality:
        assert portfolio_res is not None
        assert portfolio_res.metrics.total_trades > 0

    # Synthetic failed spec with unattainable conditions (0 trades)
    dead_spec = build_ema_cross_spec(
        "dead_strat",
        hypo_id,
        lineage_id,
        fast_period=50,
        slow_period=51,
    )
    dead_alpha, dead_portfolio = sim.run_two_stage(dead_spec, candles, crypto_instrument)

    assert dead_alpha.passes_alpha_quality is False
    # Sizing NEVER rescues a failed alpha signal
    assert dead_portfolio is None


# ==============================================================================
# 5. Real Nested Walk-Forward Optimization & Parameter Freezing Tests
# ==============================================================================


def test_real_nested_wfo_parameter_optimization_and_freezing(
    crypto_instrument: InstrumentSpecification,
) -> None:
    candles = _make_test_candles(120)
    hypo_id = uuid4()
    lineage_id = uuid4()

    base_spec = build_ema_cross_spec(
        "nested_wfo_strat",
        hypo_id,
        lineage_id,
        fast_period=3,
        slow_period=10,
    )

    # Search space with 4 parameter configurations
    space = SearchSpace(
        parameters=(
            ParameterRange(name="fast_period", values=(2, 4)),
            ParameterRange(name="slow_period", values=(8, 12)),
        )
    )
    assert space.cardinality == 4
    assert len(space.generate_candidates()) == 4

    plan = ValidationPlan(
        plan_id=uuid4(),
        hypothesis_lineage_id=lineage_id,
        hypothesis_id=hypo_id,
        search_space=space,
        num_folds=5,
        purge_pct=Decimal("0.02"),
        embargo_pct=Decimal("0.02"),
    )

    orchestrator = WalkForwardOrchestrator()
    wfo_result = orchestrator.evaluate_strategy(
        spec=base_spec,
        candles=candles,
        instrument=crypto_instrument,
        plan=plan,
    )

    assert wfo_result.num_folds == 5
    assert len(wfo_result.fold_evaluations) == 5

    # Check candidate matrix (5 folds x 4 candidates)
    assert len(wfo_result.candidate_matrix) == 5
    for fold_scores in wfo_result.candidate_matrix:
        assert len(fold_scores) == 4

    # Verify each fold selected and froze parameter candidate
    for fold_eval in wfo_result.fold_evaluations:
        assert fold_eval.selected_parameters != {}
        assert "fast_period" in fold_eval.selected_parameters
        assert "slow_period" in fold_eval.selected_parameters
        assert isinstance(fold_eval.train_sharpe, Decimal)
        assert isinstance(fold_eval.test_sharpe, Decimal)
    assert wfo_result.total_test_trades == sum(
        fold.test_trades for fold in wfo_result.fold_evaluations
    )
    assert wfo_result.total_test_wins == sum(fold.test_wins for fold in wfo_result.fold_evaluations)
    assert Decimal("0") <= wfo_result.test_win_rate <= Decimal("1")
    assert wfo_result.worst_test_drawdown_pct == max(
        fold.test_max_drawdown_pct for fold in wfo_result.fold_evaluations
    )
    assert all(timestamp > 0 for timestamp, _ in wfo_result.test_period_returns)


# ==============================================================================
# 6. Cumulative Multiplicity Ledger & Ad-Hoc Penalty Tests
# ==============================================================================


def test_multiplicity_ledger_cumulative_cardinality_and_severe_penalty() -> None:
    tracker = LineageMultiplicityTracker()
    lineage_id = uuid4()
    hypo_id = uuid4()

    # Pre-register Plan A (cardinality 12)
    plan_a = tracker.register_plan(
        lineage_id=lineage_id,
        hypothesis_id=hypo_id,
        search_space=SearchSpace(
            parameters=(
                ParameterRange(name="p1", values=(1, 2, 3)),
                ParameterRange(name="p2", values=(10, 20, 30, 40)),
            )
        ),
    )
    assert plan_a.plan_cardinality == 12

    # Baseline minimum is 50
    assert tracker.calculate_n_eff(lineage_id) == 50

    # Pre-register Plan B (cardinality 60)
    tracker.register_plan(
        lineage_id=lineage_id,
        hypothesis_id=hypo_id,
        search_space=SearchSpace(
            parameters=(
                ParameterRange(name="p3", values=tuple(range(6))),
                ParameterRange(name="p4", values=tuple(range(10))),
            )
        ),
    )

    # Cumulative N_space_lineage = 12 + 60 = 72
    # N_eff reflects cumulative search space
    assert tracker.calculate_n_eff(lineage_id) == 72

    # Mandatory severe penalty for ad-hoc candidate submission
    ad_hoc_n_eff = tracker.calculate_n_eff(lineage_id, ad_hoc_penalty=True)
    assert ad_hoc_n_eff >= 1000


# ==============================================================================
# 7. Deflated Sharpe Ratio (DSR) & CSCV / PBO Tests
# ==============================================================================


def test_deflated_sharpe_ratio_and_cscv_pbo_math() -> None:
    # 1. DSR under Bailey & López de Prado (2014)
    # A Sharpe of 2.0 with N_eff = 100 and T = 250 daily bars
    dsr_res = calculate_dsr(
        observed_sharpe=Decimal("2.0"),
        effective_trials=100,
        sample_size=250,
        skewness=Decimal("-0.5"),
        kurtosis=Decimal("4.0"),
    )
    assert dsr_res.effective_trials == 100
    assert dsr_res.expected_max_sharpe > Decimal("0")
    assert Decimal("0") <= dsr_res.dsr_value <= Decimal("1")

    # A very weak Sharpe ratio with high multiplicity gets severely deflated
    weak_dsr = calculate_dsr(
        observed_sharpe=Decimal("0.5"),
        effective_trials=1000,
        sample_size=100,
    )
    assert weak_dsr.passes_dsr is False
    assert weak_dsr.dsr_value < Decimal("0.50")

    # 2. CSCV / PBO calculation
    # Synthetic performance matrix: 6 folds x 4 candidates
    # Candidate 0 consistently outperforms across all folds (no overfitting)
    consistent_matrix = [
        [Decimal("2.0"), Decimal("1.0"), Decimal("0.5"), Decimal("0.2")],
        [Decimal("1.8"), Decimal("0.9"), Decimal("0.4"), Decimal("0.1")],
        [Decimal("2.2"), Decimal("1.1"), Decimal("0.6"), Decimal("0.3")],
        [Decimal("1.9"), Decimal("1.0"), Decimal("0.5"), Decimal("0.2")],
        [Decimal("2.1"), Decimal("1.2"), Decimal("0.7"), Decimal("0.4")],
        [Decimal("2.0"), Decimal("1.0"), Decimal("0.5"), Decimal("0.3")],
    ]
    cscv_consistent = calculate_cscv_pbo(consistent_matrix)
    assert cscv_consistent.num_folds == 6
    assert cscv_consistent.pbo == Decimal("0")
    assert cscv_consistent.passes_pbo is True

    # Overfitted matrix: candidate that wins IS completely reverses OOS
    overfitted_matrix = [
        [Decimal("3.0"), Decimal("0.1"), Decimal("0.2"), Decimal("0.3")],
        [Decimal("3.0"), Decimal("0.1"), Decimal("0.2"), Decimal("0.3")],
        [Decimal("3.0"), Decimal("0.1"), Decimal("0.2"), Decimal("0.3")],
        [Decimal("-3.0"), Decimal("2.0"), Decimal("2.5"), Decimal("2.1")],
        [Decimal("-3.0"), Decimal("2.0"), Decimal("2.5"), Decimal("2.1")],
        [Decimal("-3.0"), Decimal("2.0"), Decimal("2.5"), Decimal("2.1")],
    ]
    cscv_overfit = calculate_cscv_pbo(overfitted_matrix)
    assert cscv_overfit.pbo > Decimal("0.30")
    assert cscv_overfit.passes_pbo is False


# ==============================================================================
# 8. 1,000-Trial Placebo Testing Tests
# ==============================================================================


def test_placebo_suite_statistical_properties(crypto_instrument: InstrumentSpecification) -> None:
    candles = _make_test_candles(40)
    hypo_id = uuid4()
    lineage_id = uuid4()
    spec = build_ema_cross_spec("placebo_test", hypo_id, lineage_id, fast_period=3, slow_period=8)

    # Run 50 placebo trials for fast verification
    placebo_res = evaluate_placebo_suite(
        spec=spec,
        candles=candles,
        instrument=crypto_instrument,
        num_trials=50,
        seed=42,
    )

    assert placebo_res.num_trials == 50
    assert len(placebo_res.placebo_net_expectancies) == 50
    assert Decimal("0") <= placebo_res.percentile_rank <= Decimal("1")
    assert placebo_res.p_value == Decimal("1") - placebo_res.percentile_rank
    assert isinstance(placebo_res.passes_placebo, bool)
