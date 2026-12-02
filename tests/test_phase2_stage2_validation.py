"""Phase 2 Stage-2 Full Validation Test Suite.

Verifies:
1. Stage2Queue durable persistence, atomic saving, status lifecycle, and deduplication.
2. Cross-instrument data loading: independent peer selection, unconditional exclusion of primary symbol,
   and failing closed with CrossInstrumentDataMissingError.
3. Bar-aligned portfolio correlation tracking with zero-padding and self-comparison exclusion.
4. Funnel stage status reporting: fast screening correctly marks deferred stages as SKIPPED,
   while full validation enforces strict fail-closed evaluations.
5. CandidateCard invariants: zero auto-enrollment (is_enrolled_in_paper=False, is_enrolled_in_live=False).
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from quantara.factory.funnel import (
    FactoryFunnelTracker,
    FunnelStage,
    FunnelStatus,
)
from quantara.factory.portfolio_optimizer import PortfolioCorrelationTracker
from quantara.factory.stage2_validator import (
    CrossInstrumentDataMissingError,
    Stage2Queue,
    load_cross_instrument_validation_data,
    run_stage2_validation_cycle,
)
from quantara.factory.types import FactoryCycleOutput, ResearchScopeManifest
from quantara.judge import StrategyState
from quantara.strategies.spec import StrategySpec, parse_strategy_spec


def _make_dummy_spec(symbol: str = "EUR/USD", fast_period: int = 10, slow_period: int = 30) -> StrategySpec:
    spec_dict = {
        "schema_version": "strategy-spec/1",
        "strategy_key": f"strat_test_{fast_period}_{slow_period}",
        "hypothesis_id": str(uuid4()),
        "hypothesis_lineage_id": str(uuid4()),
        "universe": {"primary_symbol": symbol, "instruments": [symbol], "timeframes": ["M15"]},
        "parameters": {"fast_period": fast_period, "slow_period": slow_period, "theme": "TREND_PULLBACK"},
        "inputs": [
            {"id": "ema_fast", "feature": "ema@1.0.0", "params": {"period": fast_period}},
            {"id": "ema_slow", "feature": "ema@1.0.0", "params": {"period": slow_period}},
        ],
        "entry": {
            "condition": {"op": "gt", "a": "ema_fast", "b": "ema_slow"},
        },
        "exit": {},
        "risk": {"max_risk_pct": "0.01"},
    }
    return parse_strategy_spec(spec_dict)


def test_stage2_queue_enqueue_and_deduplication(tmp_path: Path) -> None:
    queue_file = tmp_path / "stage2_queue.json"
    queue = Stage2Queue(persistence_path=queue_file)

    spec = _make_dummy_spec("EUR/USD", 10, 30)
    job1, enqueued1 = queue.enqueue(
        spec=spec,
        symbol="EUR/USD",
        timeframe="M15",
        seed=42,
        theme_str="TREND_PULLBACK",
        parameters={"fast_period": 10, "slow_period": 30},
    )

    assert enqueued1 is True
    assert job1.status == "PENDING"
    assert queue_file.exists()

    # Second enqueue of identical strategy structure + params must deduplicate
    job2, enqueued2 = queue.enqueue(
        spec=spec,
        symbol="EUR/USD",
        timeframe="M15",
        seed=99,
        theme_str="TREND_PULLBACK",
        parameters={"fast_period": 10, "slow_period": 30},
    )

    assert enqueued2 is False
    assert job2.job_id == job1.job_id
    assert job2.idempotency_key == job1.idempotency_key

    # Re-instantiating queue from disk must reload the pending job
    queue_reloaded = Stage2Queue(persistence_path=queue_file)
    pending = queue_reloaded.get_pending_jobs()
    assert len(pending) == 1
    assert pending[0].job_id == job1.job_id


def test_stage2_queue_lifecycle(tmp_path: Path) -> None:
    queue_file = tmp_path / "stage2_queue.json"
    queue = Stage2Queue(persistence_path=queue_file)

    spec = _make_dummy_spec("GBP/USD", 12, 26)
    job, _ = queue.enqueue(
        spec=spec,
        symbol="GBP/USD",
        timeframe="M15",
        seed=101,
        theme_str="MOMENTUM_BREAKOUT",
        parameters={"fast_period": 12, "slow_period": 26},
    )

    # Mark running
    queue.mark_running(job.job_id)
    running_job = queue.get_job(job.job_id)
    assert running_job is not None
    assert running_job.status == "RUNNING"

    # Mark completed
    metrics = {"mean_test_sharpe": 1.85, "sqn": 2.4, "kelly": 0.12}
    queue.mark_completed(
        job_id=job.job_id,
        verdict="CANDIDATE_PENDING_FOUNDER_AUTHORIZATION",
        outcome_class="OOS_VALIDATED",
        metrics=metrics,
    )

    completed_job = queue.get_job(job.job_id)
    assert completed_job is not None
    assert completed_job.status == "COMPLETED"
    assert completed_job.verdict == "CANDIDATE_PENDING_FOUNDER_AUTHORIZATION"
    assert completed_job.metrics["sqn"] == 2.4
    assert completed_job.completed_at is not None

    # Pending list should now be empty
    assert len(queue.get_pending_jobs()) == 0


def test_cross_instrument_validation_data_loader() -> None:
    # 1. Primary symbol is EUR/USD -> peers should be GBP/USD and USD/JPY (never EUR/USD)
    cross_data = load_cross_instrument_validation_data(
        primary_symbol="EUR/USD",
        timeframe="M15",
        min_cross_instruments=2,
        candle_count=1000,
    )
    assert "EUR/USD" not in cross_data
    assert len(cross_data) >= 2
    for sym, (spec, candles) in cross_data.items():
        assert sym != "EUR/USD"
        assert f"{spec.base}/{spec.quote}" == sym
        assert len(candles) >= 500

    # 2. Primary symbol is GBP/USD -> peers should not contain GBP/USD
    cross_gbp = load_cross_instrument_validation_data(
        primary_symbol="GBP/USD",
        timeframe="M15",
        min_cross_instruments=2,
        candle_count=1000,
    )
    assert "GBP/USD" not in cross_gbp
    assert len(cross_gbp) >= 2


def test_cross_instrument_fails_closed_when_data_missing() -> None:
    # When candle loading fails for peers, it must raise CrossInstrumentDataMissingError
    with patch(
        "quantara.factory.stage2_validator.load_market_candles",
        side_effect=RuntimeError("Data not available"),
    ):
        with pytest.raises(CrossInstrumentDataMissingError) as exc_info:
            load_cross_instrument_validation_data(
                primary_symbol="EUR/USD",
                timeframe="M15",
                min_cross_instruments=2,
            )
        assert "CROSS_INSTRUMENT_DATA_MISSING" in str(exc_info.value)


def test_portfolio_correlation_tracker_self_comparison_and_zero_padding() -> None:
    tracker = PortfolioCorrelationTracker(
        correlation_threshold=Decimal("0.60"),
        min_trade_overlap=5,
        zero_pad_trades=True,
    )

    strat_a = "strat_A"
    returns_a = {100: Decimal("0.01"), 101: Decimal("0.02"), 102: Decimal("-0.01"), 103: Decimal("0.03"), 104: Decimal("0.01")}
    tracker.add_strategy(strat_a, returns_a, Decimal("1.5"))

    # When candidate is strat_a itself, self-comparison must be skipped (not 1.0 correlation with self)
    check_self = tracker.check_candidate(
        candidate_key=strat_a,
        candidate_returns=returns_a,
        candidate_sharpe=Decimal("1.5"),
    )
    assert check_self.max_correlation_with_existing == Decimal("0")
    assert check_self.is_accepted is True

    # Candidate with disjoint trade times (no overlap in timestamps)
    # With zero-padding enabled, it correlates padded series rather than rejecting for zero overlap
    cand_disjoint = "strat_disjoint"
    returns_disjoint = {200: Decimal("0.02"), 201: Decimal("-0.01"), 202: Decimal("0.01"), 203: Decimal("0.02"), 204: Decimal("-0.01")}
    check_disjoint = tracker.check_candidate(
        candidate_key=cand_disjoint,
        candidate_returns=returns_disjoint,
        candidate_sharpe=Decimal("1.8"),
    )
    assert check_disjoint.is_accepted is True
    # Correlation between disjoint active periods padded with 0 is negative/zero, not > 0.60
    assert check_disjoint.max_correlation_with_existing < Decimal("0.60")


def test_funnel_records_fast_screening_as_skipped_and_stage2_as_evaluated() -> None:
    funnel = FactoryFunnelTracker()
    spec = _make_dummy_spec("EUR/USD", 10, 30)

    # Mock cycle output
    mock_output = MagicMock(spec=FactoryCycleOutput)
    mock_output.cycle_id = uuid4()
    mock_output.hypothesis = MagicMock(hypothesis_id=uuid4(), theme="TREND_PULLBACK")
    mock_output.compiled_spec = spec
    mock_output.prompt_manifest = MagicMock(theme="TREND_PULLBACK", archetype="TREND_FOLLOWING")

    # Scope for fast screening: min_placebo_trials=100
    mock_output.scope = ResearchScopeManifest(
        scope_id=uuid4(),
        target_asset_classes=("forex",),
        allowed_instruments=("EUR/USD",),
        allowed_timeframes=("M15",),
        max_parameters=10,
        max_search_budget=50,
        min_wfo_folds=5,
        min_placebo_trials=100,
        founder_authorized=True,
    )

    mock_output.pipeline_result = MagicMock()
    mock_output.pipeline_result.wfo_decision.passes_walk_forward = True
    mock_output.pipeline_result.wfo_result.mean_test_sharpe = Decimal("1.4")
    mock_output.pipeline_result.wfo_result.wfo_efficiency_ratio = Decimal("0.75")
    mock_output.pipeline_result.robustness_report.placebo.passes_placebo = True

    mock_output.candidate_card = MagicMock()
    mock_output.candidate_card.holdout_trades = 0
    mock_output.candidate_card.cross_instrument_sharpes = ()
    mock_output.candidate_card.portfolio_correlation = None
    mock_output.candidate_card.final_state = StrategyState.ROBUSTNESS_TESTED

    # 1. Fast screening mode -> Stages 5, 6, 7, 8 must be SKIPPED
    fast_events = funnel.record_cycle_events(mock_output, is_fast_mode=True)
    stage_to_event = {e.stage: e for e in fast_events}

    assert stage_to_event[FunnelStage.HYPOTHESIS_GENERATED].status == FunnelStatus.PASSED
    assert stage_to_event[FunnelStage.COMPILED].status == FunnelStatus.PASSED
    assert stage_to_event[FunnelStage.WFO_PASS].status == FunnelStatus.PASSED
    assert stage_to_event[FunnelStage.PLACEBO_PASS].status == FunnelStatus.PASSED
    assert stage_to_event[FunnelStage.CROSS_INSTRUMENT_PASS].status == FunnelStatus.SKIPPED
    assert stage_to_event[FunnelStage.PORTFOLIO_PASS].status == FunnelStatus.SKIPPED
    assert stage_to_event[FunnelStage.HOLDOUT_PASS].status == FunnelStatus.SKIPPED
    assert stage_to_event[FunnelStage.OOS_VALIDATED].status == FunnelStatus.SKIPPED

    # 2. Stage 2 Full Validation Mode (is_fast_mode=False) with passing metrics
    mock_output.scope = ResearchScopeManifest(
        scope_id=uuid4(),
        target_asset_classes=("forex",),
        allowed_instruments=("EUR/USD",),
        allowed_timeframes=("M15",),
        max_parameters=10,
        max_search_budget=50,
        min_wfo_folds=5,
        min_placebo_trials=1000,
        founder_authorized=True,
    )
    mock_output.cross_instrument_wfo = (("GBP/USD", None), ("USD/JPY", None))
    mock_output.candidate_card.cross_instrument_sharpes = (("GBP/USD", Decimal("0.8")), ("USD/JPY", Decimal("0.6")))
    mock_output.candidate_card.portfolio_correlation = Decimal("0.25")
    mock_output.candidate_card.holdout_trades = 25
    mock_output.candidate_card.holdout_sharpe = Decimal("1.35")
    mock_output.candidate_card.deflated_sharpe = Decimal("0.95")
    mock_output.candidate_card.sharpe_confidence_lower = Decimal("1.10")
    mock_output.candidate_card.cost_stress_expectancy_1_5x = Decimal("2.5")
    mock_output.candidate_card.final_state = StrategyState.OOS_VALIDATED

    full_events = funnel.record_cycle_events(mock_output, is_fast_mode=False)
    stage_to_full = {e.stage: e for e in full_events}

    assert stage_to_full[FunnelStage.CROSS_INSTRUMENT_PASS].status == FunnelStatus.PASSED
    assert stage_to_full[FunnelStage.PORTFOLIO_PASS].status == FunnelStatus.PASSED
    assert stage_to_full[FunnelStage.HOLDOUT_PASS].status == FunnelStatus.PASSED
    assert stage_to_full[FunnelStage.OOS_VALIDATED].status == FunnelStatus.PASSED


def test_stage2_validation_cycle_promoted_invariants(tmp_path: Path) -> None:
    queue_file = tmp_path / "stage2_queue.json"
    queue = Stage2Queue(persistence_path=queue_file)

    spec = _make_dummy_spec("EUR/USD", 14, 28)
    job, _ = queue.enqueue(
        spec=spec,
        symbol="EUR/USD",
        timeframe="M15",
        seed=42,
        theme_str="TREND_PULLBACK",
        parameters={"fast_period": 14, "slow_period": 28},
    )

    # Mock runner output that passes full Stage-2 validation
    mock_card = MagicMock()
    mock_card.strategy_key = spec.strategy_key
    mock_card.mean_test_sharpe = Decimal("1.75")
    mock_card.holdout_sharpe = Decimal("1.45")
    mock_card.holdout_trades = 35
    mock_card.wfo_efficiency_ratio = Decimal("0.82")
    mock_card.sharpe_confidence_lower = Decimal("1.35")
    mock_card.deflated_sharpe = Decimal("0.98")
    mock_card.wfo_worst_drawdown_pct = Decimal("2.8")
    mock_card.portfolio_correlation = Decimal("0.22")
    mock_card.final_state = StrategyState.OOS_VALIDATED
    mock_card.is_enrolled_in_paper = False
    mock_card.is_enrolled_in_live = False

    mock_fold = MagicMock()
    mock_fold.test_trades = 10
    mock_fold.test_sharpe = Decimal("1.75")

    mock_pipe = MagicMock()
    mock_pipe.wfo_result.num_folds = 5
    mock_pipe.wfo_result.total_test_trades = 50
    mock_pipe.wfo_result.mean_test_sharpe = Decimal("1.75")
    mock_pipe.wfo_result.wfo_efficiency_ratio = Decimal("0.82")
    mock_pipe.wfo_result.fold_evaluations = [mock_fold] * 5
    # Provide synthetic returns for SQN and Kelly
    mock_pipe.wfo_result.test_period_returns = tuple((i, Decimal("0.02") if i % 3 != 0 else Decimal("-0.01")) for i in range(20))
    mock_pipe.wfo_result.worst_test_drawdown_pct = Decimal("2.8")
    mock_pipe.wfo_result.valid_regimes = ("TREND",)
    mock_pipe.wfo_result.per_regime_sharpe = {"TREND": Decimal("1.75")}

    mock_output = MagicMock()
    mock_output.candidate_card = mock_card
    mock_output.pipeline_result = mock_pipe

    mock_scope = ResearchScopeManifest(
        scope_id=uuid4(),
        target_asset_classes=("forex",),
        allowed_instruments=("EUR/USD",),
        allowed_timeframes=("M15",),
        max_parameters=10,
        max_search_budget=50,
        min_wfo_folds=5,
        min_placebo_trials=100,
        founder_authorized=True,
    )

    mock_integrity = MagicMock(is_valid=True, research_key=b"r" * 32, judge_key=b"j" * 32, reason="ok")

    with (
        patch("quantara.factory.stage2_validator.DEFAULT_STAGE2_QUEUE_PATH", queue_file),
        patch("quantara.factory.stage2_validator.Stage2Queue", return_value=queue),
        patch("quantara.factory.stage2_validator.validate_integrity_config", return_value=mock_integrity),
        patch("quantara.factory.stage2_validator.load_or_create_scope", return_value=mock_scope),
        patch("quantara.factory.stage2_validator.load_market_candles", return_value=([MagicMock()] * 1000, [MagicMock()] * 300)),
        patch("quantara.factory.stage2_validator.load_cross_instrument_validation_data", return_value={"GBP/USD": (MagicMock(), [MagicMock()] * 500)}),
        patch("quantara.factory.stage2_validator.AlphaFactoryCycleRunner.run_cycle", return_value=mock_output),
        patch("quantara.factory.stage2_validator.send_stage2_promotion_alert") as mock_alert,
    ):
        result = run_stage2_validation_cycle(job, fast_placebo_for_tests=True)

    assert result["status"] == "success"
    assert result["verdict"] == "CANDIDATE_PENDING_FOUNDER_AUTHORIZATION"
    assert result["outcome_class"] == "OOS_VALIDATED"
    assert result["is_promoted"] is True
    # Institutional Invariants: ZERO auto-enrollment
    assert mock_card.is_enrolled_in_paper is False
    assert mock_card.is_enrolled_in_live is False
    # SQN and Kelly must be computed and positive
    assert result["metrics"]["sqn"] > 2.0
    assert result["metrics"]["kelly"] > 0.05
    assert result["metrics"]["worst_drawdown_pct"] <= 4.0
    # Alert dispatched
    mock_alert.assert_called_once()

    # Queue record is completed
    reloaded_job = queue.get_job(job.job_id)
    assert reloaded_job is not None
    assert reloaded_job.status == "COMPLETED"
    assert reloaded_job.verdict == "CANDIDATE_PENDING_FOUNDER_AUTHORIZATION"


def test_stage2_validation_cycle_rejection(tmp_path: Path) -> None:
    queue_file = tmp_path / "stage2_queue.json"
    queue = Stage2Queue(persistence_path=queue_file)

    spec = _make_dummy_spec("EUR/USD", 8, 16)
    job, _ = queue.enqueue(
        spec=spec,
        symbol="EUR/USD",
        timeframe="M15",
        seed=88,
        theme_str="MEAN_REVERSION_FADE",
        parameters={"fast_period": 8, "slow_period": 16},
    )

    # Mock runner output that fails Stage-2 validation
    mock_card = MagicMock()
    mock_card.strategy_key = spec.strategy_key
    mock_card.mean_test_sharpe = Decimal("0.25")
    mock_card.holdout_sharpe = Decimal("-0.10")
    mock_card.holdout_trades = 5
    mock_card.wfo_efficiency_ratio = Decimal("0.30")
    mock_card.sharpe_confidence_lower = Decimal("-0.20")
    mock_card.deflated_sharpe = Decimal("0.0")
    mock_card.wfo_worst_drawdown_pct = Decimal("6.5")
    mock_card.portfolio_correlation = Decimal("0.75")
    mock_card.final_state = StrategyState.REJECTED
    mock_card.is_enrolled_in_paper = False
    mock_card.is_enrolled_in_live = False

    mock_fold = MagicMock()
    mock_fold.test_trades = 2
    mock_fold.test_sharpe = Decimal("0.25")

    mock_pipe = MagicMock()
    mock_pipe.wfo_result.num_folds = 5
    mock_pipe.wfo_result.total_test_trades = 10
    mock_pipe.wfo_result.mean_test_sharpe = Decimal("0.25")
    mock_pipe.wfo_result.wfo_efficiency_ratio = Decimal("0.30")
    mock_pipe.wfo_result.fold_evaluations = [mock_fold] * 5
    mock_pipe.wfo_result.test_period_returns = ()
    mock_pipe.wfo_result.worst_test_drawdown_pct = Decimal("6.5")
    mock_pipe.wfo_result.valid_regimes = ()
    mock_pipe.wfo_result.per_regime_sharpe = {}
    mock_pipe.wfo_decision.reason_code = "WFO_EFFICIENCY_SHORTFALL"
    mock_pipe.robustness_decision.reason_code = "PORTFOLIO_CORRELATION_TOO_HIGH"

    mock_output = MagicMock()
    mock_output.candidate_card = mock_card
    mock_output.pipeline_result = mock_pipe

    mock_scope = ResearchScopeManifest(
        scope_id=uuid4(),
        target_asset_classes=("forex",),
        allowed_instruments=("EUR/USD",),
        allowed_timeframes=("M15",),
        max_parameters=10,
        max_search_budget=50,
        min_wfo_folds=5,
        min_placebo_trials=100,
        founder_authorized=True,
    )

    mock_integrity = MagicMock(is_valid=True, research_key=b"r" * 32, judge_key=b"j" * 32, reason="ok")

    with (
        patch("quantara.factory.stage2_validator.DEFAULT_STAGE2_QUEUE_PATH", queue_file),
        patch("quantara.factory.stage2_validator.Stage2Queue", return_value=queue),
        patch("quantara.factory.stage2_validator.validate_integrity_config", return_value=mock_integrity),
        patch("quantara.factory.stage2_validator.load_or_create_scope", return_value=mock_scope),
        patch("quantara.factory.stage2_validator.load_market_candles", return_value=([MagicMock()] * 1000, [MagicMock()] * 300)),
        patch("quantara.factory.stage2_validator.load_cross_instrument_validation_data", return_value={"GBP/USD": (MagicMock(), [MagicMock()] * 500)}),
        patch("quantara.factory.stage2_validator.AlphaFactoryCycleRunner.run_cycle", return_value=mock_output),
        patch("quantara.factory.stage2_validator.send_stage2_promotion_alert") as mock_alert,
    ):
        result = run_stage2_validation_cycle(job, fast_placebo_for_tests=True)

    assert result["status"] == "rejected"
    assert "WFO_EFFICIENCY_SHORTFALL" in result["verdict"]
    assert result["is_promoted"] is False
    mock_alert.assert_not_called()

    reloaded_job = queue.get_job(job.job_id)
    assert reloaded_job is not None
    assert reloaded_job.status == "REJECTED"
    assert "WFO_EFFICIENCY_SHORTFALL" in str(reloaded_job.rejection_reason)


def test_classify_cycle_outcome_ignores_passed_tokens() -> None:
    """Passing tokens like WFO_AND_CANARY_PASSED must never trigger FAILED_PLACEBO_FAIL or FAILED_WFO_DECAY."""
    from quantara.factory.tool_bridge import classify_cycle_outcome

    verdict, outcome_class = classify_cycle_outcome(
        is_promoted=False,
        total_trades=60,
        reasons=["WFO_AND_CANARY_PASSED", "ROBUSTNESS_SUITE_PASSED"],
    )
    assert verdict == "FAILED_VALIDATION_GATE"
    assert outcome_class == "VALIDATION_GATE"

    verdict2, outcome_class2 = classify_cycle_outcome(
        is_promoted=False,
        total_trades=60,
        reasons=["WFO_AND_CANARY_PASSED", "PLACEBO_TEST_FAILED"],
    )
    assert verdict2 == "FAILED_PLACEBO_FAIL"
    assert outcome_class2 == "PLACEBO_FAIL"


def test_fast_mode_screening_pass_enqueues_stage2_from_robustness_tested(tmp_path: Path) -> None:
    """Fast screening produces StrategyState.ROBUSTNESS_TESTED; tool_bridge must map it to PASSED_FAST_SCREENING and enqueue Stage-2."""
    from quantara.factory.tool_bridge import AlphaFactoryToolBridge

    queue_file = tmp_path / "stage2_queue.json"
    queue = Stage2Queue(persistence_path=queue_file)
    spec = _make_dummy_spec("EUR/USD", 10, 30)

    mock_card = MagicMock()
    mock_card.strategy_key = spec.strategy_key
    mock_card.mean_test_sharpe = Decimal("1.90")
    mock_card.holdout_sharpe = Decimal("0")
    mock_card.final_state = StrategyState.ROBUSTNESS_TESTED
    mock_card.is_enrolled_in_paper = False
    mock_card.is_enrolled_in_live = False

    mock_fold = MagicMock()
    mock_fold.test_trades = 12
    mock_fold.test_sharpe = Decimal("1.90")

    mock_pipe = MagicMock()
    mock_pipe.wfo_result.fold_evaluations = [mock_fold] * 5
    mock_pipe.wfo_result.wfo_efficiency_ratio = Decimal("0.80")
    mock_pipe.wfo_decision.approved = True
    mock_pipe.wfo_decision.reason_code = "WFO_AND_CANARY_PASSED"
    mock_pipe.robustness_decision.approved = True
    mock_pipe.robustness_decision.reason_code = "ROBUSTNESS_SUITE_PASSED"
    mock_pipe.robustness_report.placebo.passes_placebo = True

    mock_output = MagicMock()
    mock_output.candidate_card = mock_card
    mock_output.pipeline_result = mock_pipe
    mock_output.scope = ResearchScopeManifest(
        scope_id=uuid4(),
        target_asset_classes=("forex",),
        allowed_instruments=("EUR/USD",),
        allowed_timeframes=("M15",),
        max_parameters=10,
        max_search_budget=50,
        min_wfo_folds=5,
        min_placebo_trials=100,
        founder_authorized=True,
    )
    mock_output.compiled_spec = spec

    mock_integrity = MagicMock(is_valid=True, research_key=b"r" * 32, judge_key=b"j" * 32, reason="ok")
    mock_funnel = MagicMock()
    mock_funnel.record_cycle_events.return_value = []

    with (
        patch.object(AlphaFactoryToolBridge, "__init__", lambda self, db_url=None: None),
        patch("quantara.factory.disk_guard.assert_disk_headroom"),
        patch("quantara.factory.tool_bridge.load_market_candles", return_value=([MagicMock()] * 2000, [])),
        patch("quantara.factory.tool_bridge.get_instrument_specification", return_value=MagicMock()),
        patch("quantara.factory.tool_bridge.load_or_create_scope", return_value=mock_output.scope),
        patch("quantara.factory.integrity.validate_integrity_config", return_value=mock_integrity),
        patch("quantara.factory.tool_bridge.compute_dataset_manifest_hash", return_value="hash123"),
        patch("quantara.factory.tool_bridge.get_git_commit_hash", return_value="abc123"),
        patch("quantara.factory.funnel.FactoryFunnelTracker", return_value=mock_funnel),
        patch("quantara.ai.nim_client.NimClient", return_value=MagicMock()),
        patch("quantara.discovery.nim_adapter.NimDiscoveryClient", return_value=MagicMock()),
        patch("quantara.factory.prometheus.PrometheusHypothesisEngine") as mock_prom_cls,
        patch("quantara.factory.cycle.AlphaFactoryCycleRunner.run_cycle", return_value=mock_output),
        patch("quantara.factory.stage2_validator.Stage2Queue", return_value=queue),
    ):
        mock_prom_cls.return_value.formulate_hypothesis.return_value = MagicMock()
        bridge = AlphaFactoryToolBridge()
        bridge.kb = MagicMock()
        bridge.kb.record_trial.return_value = uuid4()
        bridge.macro = MagicMock()

        res = bridge.run_research_cycle(
            symbol="EUR/USD",
            theme_str="TREND_PULLBACK",
            timeframe="M15",
            fast_mode=True,
        )

    assert res["verdict"] == "PASSED_FAST_SCREENING"
    assert res["outcome_class"] == "SCREENING_PASSED"
    assert res["is_promoted"] is False
    assert res["stage2_enqueued"] is True
    assert len(queue.get_pending_jobs()) == 1
    assert queue.get_pending_jobs()[0].symbol == "EUR/USD"


@pytest.mark.asyncio
async def test_drain_stage2_queue_step_runs_pending_job(tmp_path: Path) -> None:
    """Orchestrator Stage-2 queue drainer executes pending job when guards allow."""
    import sys

    scripts_dir = str(Path(__file__).resolve().parent.parent / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    import run_hermes_alpha_orchestrator as orch

    queue_file = tmp_path / "stage2_queue.json"
    queue = Stage2Queue(persistence_path=queue_file)
    spec = _make_dummy_spec("EUR/USD", 10, 30)
    job, _ = queue.enqueue(
        spec=spec,
        symbol="EUR/USD",
        timeframe="M15",
        seed=42,
        theme_str="TREND_PULLBACK",
        parameters={"fast_period": 10, "slow_period": 30},
    )

    with (
        patch("quantara.factory.stage2_validator.Stage2Queue", return_value=queue),
        patch(
            "quantara.factory.stage2_validator.run_stage2_validation_cycle",
            return_value={"status": "success", "verdict": "CANDIDATE_PENDING_FOUNDER_AUTHORIZATION", "is_promoted": True},
        ) as mock_run,
    ):
        # Blocked when integrity invalid
        res_blocked = await orch._drain_stage2_queue_step(integrity_valid=False, disk_allowed=True, timeout_seconds=30.0)
        assert res_blocked is None
        mock_run.assert_not_called()

        # Executes when valid
        res_ok = await orch._drain_stage2_queue_step(integrity_valid=True, disk_allowed=True, timeout_seconds=30.0)
        assert res_ok is not None
        assert res_ok["verdict"] == "CANDIDATE_PENDING_FOUNDER_AUTHORIZATION"
        mock_run.assert_called_once_with(job)


def test_stage2_queue_decimal_uuid_datetime_serialization_and_reload(tmp_path: Path) -> None:
    """Decimal, UUID, and datetime values in StrategySpec/parameters/metrics serialize and reload cleanly."""
    queue_file = tmp_path / "stage2_queue.json"
    queue = Stage2Queue(persistence_path=queue_file)

    spec_dict = {
        "schema_version": "strategy-spec/2",
        "strategy_key": "strat_decimal_roundtrip_test",
        "hypothesis_id": str(uuid4()),
        "hypothesis_lineage_id": str(uuid4()),
        "universe": {"instruments": ["USD/JPY"], "timeframes": ["H1"], "allowed_sides": ["long", "short"]},
        "inputs": [
            {"id": "ema_fast", "feature": "ema@1.0.0", "params": {"period": "9"}},
            {"id": "ema_slow", "feature": "ema@1.0.0", "params": {"period": "21"}},
        ],
        "entry": {"condition": {"op": "cross_above", "a": "close", "b": "ema_fast"}},
        "exit": {"stop": {"type": "fixed_pct", "k": "0.015"}, "time_stop_bars": 24},
        "risk_and_sizing": {"sizing_model": "fixed_fractional@1", "risk_fraction": "0.01"},
        "parameters": {
            "fast_period": 9,
            "slow_period": 21,
            "atr_multiplier": Decimal("1.50"),
            "stop_loss_pct": Decimal("0.015"),
            "run_uuid": uuid4(),
        },
    }
    spec = parse_strategy_spec(spec_dict)

    enqueue_params = dict(spec.parameters)
    enqueue_params["queued_at"] = datetime(2026, 11, 25, 16, 50, tzinfo=UTC)

    job, enqueued = queue.enqueue(
        spec=spec,
        symbol="USD/JPY",
        timeframe="H1",
        seed=42,
        theme_str="TREND_PULLBACK",
        parameters=enqueue_params,
    )

    assert enqueued is True
    assert queue_file.exists()
    assert not queue_file.with_suffix(".tmp").exists()

    # Reload from disk and verify exact string representation and hash identity
    reloaded_queue = Stage2Queue(persistence_path=queue_file)
    pending = reloaded_queue.get_pending_jobs()
    assert len(pending) == 1
    reloaded_job = pending[0]
    assert reloaded_job.job_id == job.job_id
    assert reloaded_job.idempotency_key == job.idempotency_key
    assert reloaded_job.parameters["atr_multiplier"] == "1.50"
    assert Decimal(str(reloaded_job.parameters["atr_multiplier"])) == Decimal("1.50")
    assert Decimal(str(reloaded_job.parameters["stop_loss_pct"])) == Decimal("0.015")

    reloaded_spec = parse_strategy_spec(reloaded_job.strategy_spec_dict)
    assert reloaded_spec.structure_hash == spec.structure_hash
    assert reloaded_spec.params_hash == spec.params_hash
    assert reloaded_spec.strategy_id == spec.strategy_id
    assert reloaded_spec.exit.stop is not None
    assert reloaded_spec.exit.stop.k == Decimal("0.015")

    # Metrics with Decimal, UUID, and datetime must also serialize cleanly on mark_completed
    reloaded_queue.mark_completed(
        job_id=job.job_id,
        verdict="CANDIDATE_PENDING_FOUNDER_AUTHORIZATION",
        outcome_class="OOS_VALIDATED",
        metrics={
            "mean_test_sharpe": Decimal("2.4605"),
            "sqn": Decimal("2.35"),
            "eval_uuid": uuid4(),
            "evaluated_at": datetime(2026, 11, 25, 17, 0, tzinfo=UTC),
        },
    )
    reloaded_after = Stage2Queue(persistence_path=queue_file).get_job(job.job_id)
    assert reloaded_after is not None
    assert reloaded_after.status == "COMPLETED"
    assert Decimal(str(reloaded_after.metrics["mean_test_sharpe"])) == Decimal("2.4605")


def test_stage2_queue_save_failure_raises_and_tool_bridge_never_logs_new_true(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Write failure in Stage2Queue._save must fail loudly, roll back memory state, and prevent false enqueued logs."""
    import logging

    from quantara.factory.tool_bridge import AlphaFactoryToolBridge

    queue_file = tmp_path / "stage2_queue.json"
    queue = Stage2Queue(persistence_path=queue_file)
    spec = _make_dummy_spec("USD/JPY", 9, 21)

    with (
        patch.object(Path, "replace", side_effect=OSError("simulated disk full")),
        pytest.raises(OSError, match="simulated disk full"),
    ):
        queue.enqueue(
            spec=spec,
            symbol="USD/JPY",
            timeframe="H1",
            seed=42,
            theme_str="TREND_PULLBACK",
            parameters={"fast_period": 9, "atr_multiplier": Decimal("1.5")},
        )

    assert len(queue.get_pending_jobs()) == 0
    assert not queue_file.exists()
    assert not queue_file.with_suffix(".tmp").exists()

    # Verify tool_bridge catches failure and never logs '(new=True)'
    mock_card = MagicMock()
    mock_card.strategy_key = spec.strategy_key
    mock_card.mean_test_sharpe = Decimal("1.90")
    mock_card.holdout_sharpe = Decimal("0")
    mock_card.final_state = StrategyState.ROBUSTNESS_TESTED

    mock_fold = MagicMock()
    mock_fold.test_trades = 12
    mock_fold.test_sharpe = Decimal("1.90")

    mock_pipe = MagicMock()
    mock_pipe.wfo_result.fold_evaluations = [mock_fold] * 5
    mock_pipe.wfo_result.wfo_efficiency_ratio = Decimal("0.80")
    mock_pipe.wfo_decision.approved = True
    mock_pipe.wfo_decision.reason_code = "WFO_AND_CANARY_PASSED"
    mock_pipe.robustness_decision.approved = True
    mock_pipe.robustness_decision.reason_code = "ROBUSTNESS_SUITE_PASSED"
    mock_pipe.robustness_report.placebo.passes_placebo = True

    mock_output = MagicMock()
    mock_output.candidate_card = mock_card
    mock_output.pipeline_result = mock_pipe
    mock_output.scope = ResearchScopeManifest(
        scope_id=uuid4(),
        target_asset_classes=("forex",),
        allowed_instruments=("USD/JPY",),
        allowed_timeframes=("H1",),
        max_parameters=10,
        max_search_budget=50,
        min_wfo_folds=5,
        min_placebo_trials=100,
        founder_authorized=True,
    )
    mock_output.compiled_spec = spec
    mock_integrity = MagicMock(is_valid=True, research_key=b"r" * 32, judge_key=b"j" * 32, reason="ok")
    mock_funnel = MagicMock()
    mock_funnel.record_cycle_events.return_value = []

    with (
        caplog.at_level(logging.INFO),
        patch.object(AlphaFactoryToolBridge, "__init__", lambda self, db_url=None: None),
        patch("quantara.factory.disk_guard.assert_disk_headroom"),
        patch("quantara.factory.tool_bridge.load_market_candles", return_value=([MagicMock()] * 2000, [])),
        patch("quantara.factory.tool_bridge.get_instrument_specification", return_value=MagicMock()),
        patch("quantara.factory.tool_bridge.load_or_create_scope", return_value=mock_output.scope),
        patch("quantara.factory.integrity.validate_integrity_config", return_value=mock_integrity),
        patch("quantara.factory.tool_bridge.compute_dataset_manifest_hash", return_value="hash123"),
        patch("quantara.factory.tool_bridge.get_git_commit_hash", return_value="abc123"),
        patch("quantara.factory.funnel.FactoryFunnelTracker", return_value=mock_funnel),
        patch("quantara.ai.nim_client.NimClient", return_value=MagicMock()),
        patch("quantara.discovery.nim_adapter.NimDiscoveryClient", return_value=MagicMock()),
        patch("quantara.factory.prometheus.PrometheusHypothesisEngine") as mock_prom_cls,
        patch("quantara.factory.cycle.AlphaFactoryCycleRunner.run_cycle", return_value=mock_output),
        patch("quantara.factory.stage2_validator.Stage2Queue", return_value=queue),
        patch.object(Path, "replace", side_effect=OSError("simulated disk full")),
    ):
        mock_prom_cls.return_value.formulate_hypothesis.return_value = MagicMock()
        bridge = AlphaFactoryToolBridge()
        bridge.kb = MagicMock()
        bridge.kb.record_trial.return_value = uuid4()
        bridge.macro = MagicMock()

        res = bridge.run_research_cycle(
            symbol="USD/JPY",
            theme_str="TREND_PULLBACK",
            timeframe="H1",
            fast_mode=True,
        )

    assert res["verdict"] == "PASSED_FAST_SCREENING"
    assert res["stage2_enqueued"] is False
    assert res["stage2_job_id"] is None
    assert "enqueued (new=True)" not in caplog.text
    assert "Failed enqueuing Stage-2 job" in caplog.text


def test_stage2_min_candle_count_scaling_covers_h1_and_m5() -> None:
    """Stage-2 scaling ensures H1/M15/M5 satisfy enforce_min_span=True with 70/30 holdout split."""
    from quantara.factory.stage2_validator import STAGE2_MIN_CANDLE_COUNT

    assert STAGE2_MIN_CANDLE_COUNT["H1"] >= 26000
    assert STAGE2_MIN_CANDLE_COUNT["M15"] >= 55000
    assert STAGE2_MIN_CANDLE_COUNT["M5"] >= 80000


def test_tool_bridge_persists_compiled_spec_and_deduplicates_production_specs() -> None:
    """AlphaFactoryToolBridge stores compiled_spec in KB conditions and skips duplicate production specs."""
    from quantara.factory.bandit import CandidateDeduplicator
    from quantara.factory.hypothesis_schema import ConditionRule, StructuredHypothesis
    from quantara.factory.preflight import ConditionFunnel, PreflightResult
    from quantara.factory.tool_bridge import AlphaFactoryToolBridge

    hypo = StructuredHypothesis(
        theme="TREND_PULLBACK",
        timeframe="H1",
        title="USDJPY Dedup Check",
        rationale="Test spec persistence and deduplication",
        entry_trigger=ConditionRule(feature="close", operator="cross_above", threshold="ema_fast"),
        filters=[ConditionRule(feature="ema_fast", operator="gt", threshold="ema_slow")],
        exit_rule=ConditionRule(feature="close", operator="cross_below", threshold="ema_slow"),
        session="global_24_7",
        risk_percent=1.0,
        parameters={"fast_period": 9, "slow_period": 21, "stop_loss_pct": 0.015},
    )

    with (
        patch.object(AlphaFactoryToolBridge, "__init__", lambda self, db_url=None: None),
        patch("quantara.factory.disk_guard.assert_disk_headroom"),
        patch("quantara.factory.tool_bridge.load_market_candles", return_value=([MagicMock()] * 200, [])),
        patch("quantara.factory.tool_bridge.get_instrument_specification", return_value=MagicMock()),
        patch("quantara.factory.tool_bridge.load_or_create_scope", return_value=MagicMock()),
        patch(
            "quantara.factory.preflight.attempt_preflight_with_relaxation",
            return_value=PreflightResult(
                passed=False,
                trade_count=12,
                reason="INSUFFICIENT_TRADES",
                funnel=ConditionFunnel(total_bars=200, trades_count=12),
            ),
        ) as mock_preflight,
        patch("quantara.factory.funnel.FactoryFunnelTracker", return_value=MagicMock()),
    ):
        bridge = AlphaFactoryToolBridge()
        bridge.kb = MagicMock()
        bridge.kb.has_evaluated_hashes.return_value = False
        bridge.kb.record_trial.return_value = uuid4()
        bridge.macro = MagicMock()
        bridge._deduplicator = CandidateDeduplicator()

        res1 = bridge.run_research_cycle(
            symbol="USD/JPY",
            theme_str="TREND_PULLBACK",
            timeframe="H1",
            fast_mode=True,
            structured_hypothesis=hypo,
        )
        assert res1["verdict"] == "FAILED_INSUFFICIENT_TRADES"
        assert mock_preflight.call_args.kwargs["min_wfo_test_trades"] == 30
        kb_kwargs = bridge.kb.record_trial.call_args.kwargs
        assert kb_kwargs["conditions"]["compiled_spec"] is not None
        assert kb_kwargs["conditions"]["structure_hash"]
        assert kb_kwargs["conditions"]["params_hash"]

        # Second identical production run must short-circuit as duplicate without re-running preflight/WFO
        res2 = bridge.run_research_cycle(
            symbol="USD/JPY",
            theme_str="TREND_PULLBACK",
            timeframe="H1",
            fast_mode=True,
            structured_hypothesis=hypo,
        )
        assert res2["verdict"] == "SKIPPED_DUPLICATE_SPEC"
        assert res2["outcome_class"] == "DUPLICATE_SPEC"
        assert mock_preflight.call_count == 1


