"""Stage-2 robustness, single-worker locking, offline execution, portfolio correlation, and funnel integrity tests (Phase C)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

from quantara.discovery.types import DiscoveryPromptManifest
from quantara.factory.cycle import AlphaFactoryCycleRunner
from quantara.factory.data_feed import get_instrument_specification
from quantara.factory.funnel import (
    FactoryFunnelTracker,
    FunnelStage,
    FunnelStatus,
)
from quantara.factory.portfolio_optimizer import PortfolioCorrelationTracker
from quantara.factory.stage2_validator import (
    Stage2Queue,
    build_offline_stage2_hypothesis,
    populate_fleet_portfolio_tracker,
    run_stage2_validation_cycle,
    stage2_worker_lock,
)
from quantara.factory.types import FactoryCycleConfig, ResearchScopeManifest
from quantara.judge import StrategyState
from quantara.market_data import NormalizedCandle, Timeframe, VolumeUnit
from quantara.strategies.spec import StrategySpec, parse_strategy_spec


def _make_ema_spec(key: str = "stage2_ema_test", symbol: str = "EUR/USD", fast: int = 8, slow: int = 21) -> StrategySpec:
    return parse_strategy_spec(
        {
            "schema_version": "strategy-spec/1",
            "strategy_key": key,
            "hypothesis_id": str(uuid4()),
            "hypothesis_lineage_id": str(uuid4()),
            "universe": {
                "instruments": [symbol],
                "timeframes": ["H1"],
                "allowed_sides": ["long", "short"],
            },
            "inputs": [
                {"id": "ema_fast", "feature": "ema@1.0.0", "series": "close", "params": {"period": fast}},
                {"id": "ema_slow", "feature": "ema@1.0.0", "series": "close", "params": {"period": slow}},
                {"id": "atr_14", "feature": "atr@1.0.0", "series": "close", "params": {"period": 14}},
            ],
            "entry": {
                "condition": {"op": "cross_above", "a": "ema_fast", "b": "ema_slow", "lag": 0},
                "filters": [],
            },
            "exit": {
                "signal": {"op": "cross_below", "a": "ema_fast", "b": "ema_slow", "lag": 0},
                "stop": {"type": "atr_multiple", "atr_id": "atr_14", "k": "2.0"},
                "target_r": "2.0",
                "time_stop_bars": 48,
            },
            "execution": {"template": "standard_single_order@1", "intrabar_policy": "pessimistic"},
            "risk_and_sizing": {
                "sizing_model": "fixed_fractional@1",
                "risk_fraction": "0.01",
                "max_volume_participation_pct": "0.02",
            },
            "parameters": {"fast_period": fast, "slow_period": slow},
        }
    )


def _generate_synthetic_candles(
    symbol: str = "EUR/USD",
    count: int = 600,
    *,
    planted_edge: bool = False,
    seed: int = 42,
) -> list[NormalizedCandle]:
    """Generate synthetic H1 candles: either noisy random walk or noisy trend bursts with drift."""
    import random

    rng = random.Random(seed)
    inst = get_instrument_specification(symbol)
    start_ns = int(datetime(2024, 1, 1, tzinfo=UTC).timestamp() * 1e9)
    step_ns = 3600 * 1_000_000_000
    price = 1.1000 if "EUR" in symbol else (150.0 if "JPY" in symbol else 2000.0)
    candles: list[NormalizedCandle] = []

    regime_dir = 1.0
    for i in range(count):
        if planted_edge:
            if i % 40 == 0:
                regime_dir = -regime_dir if rng.random() < 0.4 else 1.0
            ret = regime_dir * 0.0008 + rng.gauss(0.0, 0.0004)
        else:
            ret = rng.gauss(0.0, 0.0008)

        open_p = price
        close_p = max(0.0001, open_p * (1.0 + ret))
        wick = abs(open_p) * 0.0005
        high_p = max(open_p, close_p) + wick
        low_p = max(0.0001, min(open_p, close_p) - wick)
        price = close_p

        bar_start = start_ns + i * step_ns
        candles.append(
            NormalizedCandle(
                instrument_id=uuid4(),
                specification_id=inst.specification_id,
                source_id=uuid4(),
                mapping_id=uuid4(),
                run_id=uuid4(),
                timeframe=Timeframe.H1,
                bar_start_ns=bar_start,
                bar_end_ns=bar_start + step_ns,
                open=Decimal(f"{open_p:.5f}"),
                high=Decimal(f"{high_p:.5f}"),
                low=Decimal(f"{low_p:.5f}"),
                close=Decimal(f"{close_p:.5f}"),
                volume=Decimal("1000"),
                volume_unit=VolumeUnit.CONTRACT,
            )
        )
    return candles


def test_stage2_stale_running_recovery_requeues_then_fails(tmp_path: Path) -> None:
    """C1: Stale RUNNING job recovers once to PENDING, then fails cleanly with STALE_RUNNING_RECOVERED."""
    q_path = tmp_path / "stage2_queue.json"
    q = Stage2Queue(persistence_path=q_path)
    spec = _make_ema_spec("stale_recovery_test")
    job, created = q.enqueue(
        spec=spec,
        symbol="EUR/USD",
        timeframe="H1",
        seed=7,
        theme_str="TREND_PULLBACK",
        parameters={"fast_period": 8, "slow_period": 21},
    )
    assert created is True

    # Simulate crash 60 minutes ago while RUNNING (retries=0)
    stale_ts = (datetime.now(UTC) - timedelta(minutes=60)).isoformat()
    q.mark_running(job.job_id)
    job.started_at = stale_ts
    q._save()

    # get_pending_jobs automatically recovers stale RUNNING once -> PENDING (retries=1)
    pending = q.get_pending_jobs(stale_after_minutes=45)
    assert len(pending) == 1
    assert pending[0].status == "PENDING"
    assert pending[0].retries == 1
    assert pending[0].rejection_reason == "STALE_RUNNING_REQUEUED"

    # Simulate second crash while RUNNING (retries=1) -> FAILED + funnel ERROR event
    q.mark_running(job.job_id)
    job.started_at = stale_ts
    q._save()
    mock_funnel = MagicMock()
    recovered = q.recover_stale_running_jobs(stale_after_minutes=45, funnel_tracker=mock_funnel)
    assert len(recovered) == 1
    assert recovered[0].status == "FAILED"
    assert recovered[0].rejection_reason == "STALE_RUNNING_RECOVERED"
    mock_funnel.record_event.assert_called_once()
    ev = mock_funnel.record_event.call_args.args[0]
    assert ev.status == FunnelStatus.ERROR
    assert ev.rejection_reason == "STALE_RUNNING_RECOVERED"

    stats = q.get_stats()
    assert stats["failed"] == 1
    assert stats["total_jobs"] == 1


def test_stage2_worker_lock_prevents_concurrent_execution(tmp_path: Path) -> None:
    """C1: When another process/fd holds stage2_worker_lock, run_stage2_validation_cycle skips safely."""
    q_path = tmp_path / "stage2_queue.json"
    lock_path = q_path.with_suffix(".lock")
    q = Stage2Queue(persistence_path=q_path)
    spec = _make_ema_spec("lock_test")
    job, _ = q.enqueue(
        spec=spec,
        symbol="EUR/USD",
        timeframe="H1",
        seed=1,
        theme_str="TREND_PULLBACK",
        parameters={"fast_period": 8, "slow_period": 21},
    )

    with stage2_worker_lock(lock_path), patch("quantara.factory.stage2_validator.Stage2Queue", return_value=q):
        res = run_stage2_validation_cycle(job)

    assert res["status"] == "locked"
    assert res["verdict"] == "LOCKED_BY_OTHER_WORKER"
    assert q.get_job(job.job_id).status == "PENDING"


def test_funnel_fast_mode_never_emits_stage2_rejections_and_reconciles(tmp_path: Path) -> None:
    """C2: Explicit is_fast_mode prevents false REJECTED on cross/portfolio/holdout; summary reconciles."""
    mock_engine = MagicMock()
    mock_conn = MagicMock()
    mock_engine.begin.return_value.__enter__.return_value = mock_conn
    mock_engine.connect.return_value.__enter__.return_value = mock_conn

    tracker = FactoryFunnelTracker(engine=mock_engine)

    # Even if holdout_trades == 0 and cross_instrument_wfo == (), explicit is_fast_mode=False rejects properly
    mock_output = MagicMock()
    mock_output.cycle_id = uuid4()
    mock_output.hypothesis = MagicMock(hypothesis_id=uuid4())
    mock_output.compiled_spec = _make_ema_spec("funnel_test")
    mock_output.prompt_manifest = MagicMock(spec=DiscoveryPromptManifest, theme="TREND_PULLBACK", archetype="TREND_FOLLOWING")
    mock_output.scope = ResearchScopeManifest(
        scope_id=uuid4(),
        target_asset_classes=("forex",),
        allowed_instruments=("EUR/USD",),
        allowed_timeframes=("H1",),
        max_parameters=10,
        max_search_budget=25,
        min_wfo_folds=5,
        min_placebo_trials=1000,
        founder_authorized=True,
    )
    mock_output.cross_instrument_wfo = ()
    mock_output.pipeline_result.wfo_result.passes_walk_forward = True
    mock_output.pipeline_result.wfo_result.mean_test_sharpe = Decimal("1.1")
    mock_output.pipeline_result.wfo_result.wfo_efficiency_ratio = Decimal("0.7")
    mock_output.pipeline_result.wfo_result.num_folds = 5
    mock_output.pipeline_result.wfo_result.total_test_trades = 45
    mock_output.pipeline_result.robustness_report.placebo.passes_placebo = True
    mock_output.candidate_card.cross_instrument_sharpes = ()
    mock_output.candidate_card.portfolio_correlation = None
    mock_output.candidate_card.holdout_trades = 0
    mock_output.candidate_card.holdout_sharpe = Decimal("0")
    mock_output.candidate_card.final_state = StrategyState.REJECTED
    mock_output.candidate_card.deflated_sharpe = Decimal("0.5")
    mock_output.candidate_card.sharpe_confidence_lower = Decimal("0.4")
    mock_output.candidate_card.cost_stress_expectancy_1_5x = Decimal("1.0")

    fast_events = tracker.record_cycle_events(mock_output, is_fast_mode=True)
    for ev in fast_events:
        if ev.stage in (
            FunnelStage.CROSS_INSTRUMENT_PASS,
            FunnelStage.PORTFOLIO_PASS,
            FunnelStage.HOLDOUT_PASS,
            FunnelStage.OOS_VALIDATED,
        ):
            assert ev.status == FunnelStatus.SKIPPED

    full_events = tracker.record_cycle_events(mock_output, rejection_reason="CROSS_INSTRUMENT_FAIL_CLOSED", is_fast_mode=False)
    full_map = {e.stage: e.status for e in full_events}
    assert full_map[FunnelStage.CROSS_INSTRUMENT_PASS] == FunnelStatus.REJECTED
    assert full_map[FunnelStage.OOS_VALIDATED] == FunnelStatus.REJECTED

    # Reconcile passed + rejected + skipped + error == total in get_rolling_stats (11 execute calls)
    mock_conn.execute.side_effect = [
        MagicMock(fetchall=lambda: [
            ("WFO_PASS", "PASSED", 5),
            ("WFO_PASS", "REJECTED", 10),
            ("OOS_VALIDATED", "SKIPPED", 4),
            ("OOS_VALIDATED", "ERROR", 1),
        ]),
        MagicMock(fetchall=lambda: []),
        MagicMock(fetchall=lambda: []),
        MagicMock(fetchall=lambda: []),
        MagicMock(fetchall=lambda: []),
        MagicMock(scalar=lambda: 15),
        MagicMock(scalar=lambda: 15),
        MagicMock(scalar=lambda: 10),
        MagicMock(scalar=lambda: 2),
        MagicMock(scalar=lambda: 0),
        MagicMock(scalar=lambda: 0),
    ]
    stats = tracker.get_rolling_stats(days=30)
    assert "WFO_PASS" in stats["stages"]
    assert "OOS_VALIDATED" in stats["stages"]
    for stg_data in stats["stages"].values():
        assert (
            stg_data["passed"] + stg_data["rejected"] + stg_data["skipped"] + stg_data["error"]
            == stg_data["total"]
        )

    summary = tracker.format_funnel_summary(days=30, stats=stats, stage2_stats={"pending": 2, "running": 1, "awaiting_data": 0, "completed": 0, "rejected": 1, "failed": 0})
    assert "Stage-2 Queue:" in summary
    assert "pending=`2`" in summary


def test_populated_portfolio_tracker_enforces_060_limit(tmp_path: Path) -> None:
    """C3: Populated PortfolioCorrelationTracker rejects near-identical clone and accepts diversified strategy."""
    candles = _generate_synthetic_candles("EUR/USD", count=500, planted_edge=True, seed=99)
    enrolled_dir = tmp_path / "enrolled"
    enrolled_dir.mkdir(parents=True)
    existing_spec = _make_ema_spec("existing_enrolled_ema", "EUR/USD", fast=8, slow=21)
    (enrolled_dir / "existing_enrolled_ema.json").write_text(existing_spec.to_json(), encoding="utf-8")

    tracker = PortfolioCorrelationTracker(
        correlation_threshold=Decimal("0.60"),
        min_trade_overlap=10,
        zero_pad_trades=True,
    )

    with (
        patch("quantara.factory.stage2_validator._load_enrolled_spec_records", return_value=[("existing_enrolled_ema", existing_spec)]),
        patch("quantara.factory.stage2_validator.load_market_candles", return_value=(candles, [])),
    ):
        summary = populate_fleet_portfolio_tracker(tracker, specs_dir=tmp_path)

    assert summary["enrolled_loaded"] == 1
    existing_rets = tracker.strategy_returns["existing_enrolled_ema"]

    # Near-identical return series triggers 0.60 limit
    clone_res = tracker.check_candidate(
        candidate_key="clone_candidate",
        candidate_returns=dict(existing_rets),
        candidate_instrument="EUR/USD",
    )
    assert clone_res.is_accepted is False
    assert clone_res.max_correlation_with_existing >= Decimal("0.99")

    # Orthogonal negated/uncorrelated series passes 0.60 limit
    ortho_rets = {ts: -val for ts, val in existing_rets.items()}
    ortho_res = tracker.check_candidate(
        candidate_key="orthogonal_candidate",
        candidate_returns=ortho_rets,
        candidate_instrument="USD/JPY",
    )
    assert ortho_res.is_accepted is True
    assert ortho_res.max_correlation_with_existing <= Decimal("0.60")


def test_stage2_offline_zero_network_and_planted_edge_vs_noise(tmp_path: Path) -> None:
    """C5 + C6: Stage 2 executes completely offline (zero network calls) on planted-edge vs noise data."""
    q_path = tmp_path / "stage2_queue.json"
    q = Stage2Queue(persistence_path=q_path)
    spec = _make_ema_spec("offline_stage2_ema", "EUR/USD", fast=8, slow=21)
    job, _ = q.enqueue(
        spec=spec,
        symbol="EUR/USD",
        timeframe="H1",
        seed=123,
        theme_str="TREND_PULLBACK",
        parameters={"fast_period": 8, "slow_period": 21},
        candle_count=500,
    )

    train_edge = _generate_synthetic_candles("EUR/USD", count=700, planted_edge=True, seed=11)
    hold_edge = _generate_synthetic_candles("EUR/USD", count=300, planted_edge=True, seed=12)
    peer_gbp = _generate_synthetic_candles("GBP/USD", count=700, planted_edge=False, seed=13)
    peer_jpy = _generate_synthetic_candles("USD/JPY", count=700, planted_edge=False, seed=14)
    mock_integrity = MagicMock(is_valid=True, research_key=b"r" * 32, judge_key=b"j" * 32, reason="ok")
    inst_eur = get_instrument_specification("EUR/USD")
    inst_gbp = get_instrument_specification("GBP/USD")
    inst_jpy = get_instrument_specification("USD/JPY")
    scope = ResearchScopeManifest(
        scope_id=uuid4(),
        target_asset_classes=("forex",),
        allowed_instruments=("EUR/USD", "GBP/USD", "USD/JPY"),
        allowed_timeframes=("H1",),
        max_parameters=10,
        max_search_budget=50,
        min_wfo_folds=5,
        min_placebo_trials=1000,
        founder_authorized=True,
    )

    mock_kb = MagicMock()
    mock_funnel = MagicMock()
    with (
        patch("quantara.factory.stage2_validator.Stage2Queue", return_value=q),
        patch("quantara.factory.stage2_validator.check_stage2_data_depth", return_value=(True, "OK", {})),
        patch("quantara.factory.stage2_validator.load_market_candles", return_value=(train_edge, hold_edge)),
        patch(
            "quantara.factory.stage2_validator.load_cross_instrument_validation_data",
            return_value={"GBP/USD": (inst_gbp, peer_gbp), "USD/JPY": (inst_jpy, peer_jpy)},
        ),
        patch("quantara.factory.stage2_validator._load_enrolled_spec_records", return_value=[]),
        patch("quantara.factory.stage2_validator.load_or_create_scope", return_value=scope),
        patch("quantara.factory.stage2_validator.validate_integrity_config", return_value=mock_integrity),
        patch("quantara.factory.stage2_validator.StrategyKnowledgeBase", return_value=mock_kb),
        patch("quantara.factory.stage2_validator.FactoryFunnelTracker", return_value=mock_funnel),
        patch("urllib.request.urlopen", side_effect=AssertionError("Network forbidden in Stage 2")),
    ):
        res = run_stage2_validation_cycle(job, fast_placebo_for_tests=False)

    assert res["status"] in ("success", "rejected")
    assert "metrics" in res
    assert res["metrics"]["fleet_enrolled_loaded"] == 0

    # Verify offline hypothesis builder produces valid HypothesisRegistration without network
    hyp = build_offline_stage2_hypothesis(
        job=job,
        theme=list(__import__("quantara.factory.prometheus", fromlist=["MarketPremiseTheme"]).MarketPremiseTheme)[0],
        instrument="EUR/USD",
        timeframe="H1",
    )
    assert hyp.author == "STAGE2-OFFLINE-VALIDATOR"

    # Also evaluate pure-noise primary candles directly in AlphaFactoryCycleRunner -> must fail Stage 2
    noise_train = _generate_synthetic_candles("EUR/USD", count=700, planted_edge=False, seed=404)
    noise_hold = _generate_synthetic_candles("EUR/USD", count=300, planted_edge=False, seed=405)
    runner = AlphaFactoryCycleRunner(portfolio_tracker=PortfolioCorrelationTracker())
    cfg = FactoryCycleConfig(
        cycle_id=uuid4(),
        seed=404,
        partition_epoch="2026-11-HOLD",
        code_commit_hash="deadbeef",
        dataset_manifest_hash="noisehash",
        research_signing_key=b"r" * 32,
        judge_enclave_key=b"j" * 32,
        allow_test_shortfall=False,
        min_cross_instruments=2,
    )
    noise_out = runner.run_cycle(
        scope=scope,
        hypothesis=hyp,
        config=cfg,
        train_and_val_candles=noise_train,
        sealed_holdout_candles=noise_hold,
        instrument=inst_eur,
        compiled_spec=spec,
        instrument_validation_data={"GBP/USD": (inst_gbp, peer_gbp), "USD/JPY": (inst_jpy, peer_jpy)},
    )
    assert noise_out.candidate_card.final_state not in (StrategyState.OOS_VALIDATED, StrategyState.PROMOTED)
    logging.getLogger(__name__).info("Planted vs noise Stage-2 test complete: %s", res.get("verdict"))


def test_stage2_failure_reason_handles_portfolio_correlation_without_attribute_error(tmp_path: Path) -> None:
    """F2 regression: Stage-2 rejection path reads card.portfolio_correlation (no output.portfolio_check)."""
    q = Stage2Queue(persistence_path=tmp_path / "stage2_queue.json")
    spec = _make_ema_spec("port_corr_rej_test")
    job, _ = q.enqueue(
        spec=spec,
        symbol="EUR/USD",
        timeframe="H1",
        seed=55,
        theme_str="TREND_PULLBACK",
        parameters={"fast_period": 8, "slow_period": 21},
    )

    mock_card = MagicMock()
    mock_card.strategy_key = spec.strategy_key
    mock_card.mean_test_sharpe = Decimal("1.10")
    mock_card.holdout_sharpe = Decimal("0.80")
    mock_card.holdout_trades = 15
    mock_card.sharpe_confidence_lower = Decimal("0.50")
    mock_card.deflated_sharpe = Decimal("0.60")
    mock_card.wfo_worst_drawdown_pct = Decimal("2.0")
    mock_card.portfolio_correlation = Decimal("0.72")
    mock_card.cost_stress_expectancy_1_5x = Decimal("1.2")
    mock_card.final_state = StrategyState.REJECTED

    mock_pipe = MagicMock()
    mock_pipe.wfo_result.wfo_efficiency_ratio = Decimal("0.75")
    mock_pipe.wfo_result.fold_evaluations = [MagicMock(test_trades=15, test_sharpe=Decimal("1.1"))] * 5
    mock_pipe.wfo_result.test_period_returns = ()
    mock_pipe.wfo_decision.reason_code = "WFO_AND_CANARY_PASSED"
    mock_pipe.robustness_decision.reason_code = "ROBUSTNESS_SUITE_PASSED"

    mock_output = MagicMock(spec=["candidate_card", "pipeline_result", "cross_instrument_wfo"])
    mock_output.candidate_card = mock_card
    mock_output.pipeline_result = mock_pipe
    mock_output.cross_instrument_wfo = (
        ("GBP/USD", MagicMock(passes_walk_forward=True, mean_test_sharpe=Decimal("0.8"))),
        ("USD/JPY", MagicMock(passes_walk_forward=True, mean_test_sharpe=Decimal("0.7"))),
    )

    mock_scope = ResearchScopeManifest(
        scope_id=uuid4(),
        target_asset_classes=("forex",),
        allowed_instruments=("EUR/USD",),
        allowed_timeframes=("H1",),
        max_parameters=10,
        max_search_budget=50,
        min_wfo_folds=5,
        min_placebo_trials=100,
        founder_authorized=True,
    )
    mock_integrity = MagicMock(is_valid=True, research_key=b"r" * 32, judge_key=b"j" * 32, reason="ok")

    with (
        patch("quantara.factory.stage2_validator.Stage2Queue", return_value=q),
        patch("quantara.factory.stage2_validator.check_stage2_data_depth", return_value=(True, "OK", {})),
        patch("quantara.factory.stage2_validator.load_market_candles", return_value=([MagicMock()] * 1000, [MagicMock()] * 300)),
        patch("quantara.factory.stage2_validator.load_cross_instrument_validation_data", return_value={"GBP/USD": (MagicMock(), []), "USD/JPY": (MagicMock(), [])}),
        patch("quantara.factory.stage2_validator.load_or_create_scope", return_value=mock_scope),
        patch("quantara.factory.stage2_validator.validate_integrity_config", return_value=mock_integrity),
        patch("quantara.factory.stage2_validator.AlphaFactoryCycleRunner.run_cycle", return_value=mock_output),
        patch("quantara.factory.stage2_validator.StrategyKnowledgeBase", return_value=MagicMock()),
        patch("quantara.factory.stage2_validator.FactoryFunnelTracker", return_value=MagicMock()),
    ):
        res = run_stage2_validation_cycle(job, fast_placebo_for_tests=True)

    assert res["status"] == "rejected"
    assert "PORTFOLIO_CORRELATION_TOO_HIGH" in (res.get("rejection_reason") or "")


def test_usdcad_instrument_specification_has_no_double_slash() -> None:
    """F2 regression: get_instrument_specification('USD/CAD') produces USD/CAD, not USD//CAD."""
    inst = get_instrument_specification("USD/CAD")
    assert inst.base == "USD"
    assert inst.quote == "CAD"
