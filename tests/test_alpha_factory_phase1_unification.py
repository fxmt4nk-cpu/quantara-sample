"""Unit tests for Phase 1: Unified Instrumentation, Heartbeat, and Timeout Protection."""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from quantara.factory.funnel import (
    FactoryFunnelTracker,
    FunnelEvent,
    FunnelStage,
    FunnelStatus,
)
from quantara.factory.heartbeat import FactoryHeartbeat


def test_heartbeat_lifecycle(tmp_path: Path):
    """Verify heartbeat tracks sprint start, finish, error, and staleness."""
    hb_file = tmp_path / "test_heartbeat.json"
    hb = FactoryHeartbeat(filepath=hb_file)

    # 1. Initially empty/non-existent
    initial = hb.read_heartbeat()
    assert initial["status"] == "INITIALIZING"
    assert initial["is_stale"] is True
    assert initial["sprints_24h"] == 0

    # 2. Sprint started
    started = hb.sprint_started(
        sprint_id=101,
        symbol="EUR/USD",
        timeframe="M15",
        theme="TREND_PULLBACK",
    )
    assert started["status"] == "RUNNING"
    assert started["current_sprint_id"] == 101
    assert started["current_symbol"] == "EUR/USD"
    assert started["current_theme"] == "TREND_PULLBACK"
    assert started["last_sprint_started"] is not None
    assert hb.is_stale(max_age_seconds=60.0) is False

    # 3. Sprint finished
    finished = hb.sprint_finished(
        sprint_id=101,
        symbol="EUR/USD",
        verdict="FAILED_WFO_DECAY",
        strategy_id="strat_eurusd_101",
    )
    assert finished["status"] == "IDLE"
    assert finished["current_sprint_id"] is None
    assert finished["last_verdict"] == "FAILED_WFO_DECAY"
    assert finished["last_strategy_id"] == "strat_eurusd_101"
    assert finished["sprints_24h"] == 1
    assert len(finished["recent_sprint_timestamps"]) == 1

    # 4. Error recording
    err = hb.record_error("SPRINT_TIMEOUT: Sprint #102 timed out after 300.0s", sprint_id=102)
    assert err["status"] == "ERROR"
    assert "SPRINT_TIMEOUT" in err["last_error"]
    assert err["current_sprint_id"] == 102


def test_funnel_sprint_summary_recording():
    """Verify record_sprint_summary creates a RESEARCH_SPRINT event with unified metadata."""
    mock_engine = MagicMock()
    mock_conn = MagicMock()
    mock_engine.begin.return_value.__enter__.return_value = mock_conn

    tracker = FactoryFunnelTracker(engine=mock_engine)

    event = tracker.record_sprint_summary(
        cycle_id="cycle_abc123",
        hypothesis_id="hypo_xyz789",
        strategy_id="strat_trend_01",
        instrument="XAU/USD",
        timeframe="M15",
        requested_theme="PEAD_NEWS_DRIFT",
        executed_theme="LONDON_SWEEP",
        fast_mode=True,
        llm_ok=False,
        status=FunnelStatus.REJECTED,
        stage_outcomes={"wfo_decision": "REJECTED", "robustness_decision": "PASSED"},
        rejection_reason="ZERO_SIGNALS",
        metrics={"mean_test_sharpe": 0.0, "total_trades": 0},
        run_id="sprint_42",
    )

    assert isinstance(event, FunnelEvent)
    assert event.stage == FunnelStage.RESEARCH_SPRINT
    assert event.status == FunnelStatus.REJECTED
    assert event.rejection_reason == "ZERO_SIGNALS"
    assert event.theme == "LONDON_SWEEP"
    assert event.instrument == "XAU/USD"

    # Verify metrics_json payload contains required diagnostic fields
    metrics = event.metrics
    assert metrics["run_id"] == "sprint_42"
    assert metrics["requested_theme"] == "PEAD_NEWS_DRIFT"
    assert metrics["executed_theme"] == "LONDON_SWEEP"
    assert metrics["fast_mode"] is True
    assert metrics["llm_ok"] is False
    assert metrics["stage_outcomes"]["wfo_decision"] == "REJECTED"

    # Verify database insert was invoked
    assert mock_conn.execute.called


def test_sprint_timeout_protection(tmp_path: Path):
    """Verify timeout triggers SPRINT_TIMEOUT error in heartbeat and records in funnel."""
    import sys
    repo_root = str(Path(__file__).parent.parent)
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)

    from scripts.run_hermes_alpha_orchestrator import run_continuous_orchestrator

    async def _run():
        hb_file = tmp_path / "timeout_hb.json"
        mock_hb = FactoryHeartbeat(filepath=hb_file)
        mock_funnel = MagicMock()

        # Define a slow function that times out
        def slow_sprint(*args, **kwargs):
            import time
            time.sleep(1.0)

        with patch("scripts.run_hermes_alpha_orchestrator.HermesAlphaOrchestrator") as MockOrch:
            instance = MockOrch.return_value
            instance.heartbeat = mock_hb
            instance.funnel = mock_funnel
            instance.execute_research_sprint.side_effect = slow_sprint

            # Run with tiny timeout
            with patch("scripts.run_hermes_alpha_orchestrator.RUNNING", True):
                task = asyncio.create_task(
                    run_continuous_orchestrator(
                        symbols=["EUR/USD"],
                        interval_seconds=0.01,
                        sprint_timeout_seconds=0.05,
                    )
                )
                # Let it run enough to time out at least one sprint
                await asyncio.sleep(0.15)
                # Stop the loop cleanly
                import scripts.run_hermes_alpha_orchestrator as orch_mod
                orch_mod.RUNNING = False
                await asyncio.sleep(0.05)
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

        return mock_hb, mock_funnel

    mock_hb, mock_funnel = asyncio.run(_run())

    # Verify heartbeat has recorded SPRINT_TIMEOUT error
    hb_state = mock_hb.read_heartbeat()
    assert hb_state["status"] == "ERROR"
    assert "SPRINT_TIMEOUT" in hb_state["last_error"]

    # Verify funnel recorded sprint timeout event
    assert mock_funnel.record_sprint_summary.called
    kwargs = mock_funnel.record_sprint_summary.call_args.kwargs
    assert kwargs["status"] == FunnelStatus.ERROR
    assert kwargs["rejection_reason"] == "SPRINT_TIMEOUT"
