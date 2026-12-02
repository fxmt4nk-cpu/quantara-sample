"""Unit tests for Hermes memory growth and runtime hygiene (Phase 7)."""

import gc
import sys
from pathlib import Path
from unittest.mock import patch

import psutil
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from quantara.factory.heartbeat import FactoryHeartbeat
from quantara.factory.watchdog import HourlyDigestBuffer


def test_heartbeat_rss_telemetry(tmp_path: pytest.TempPathFactory) -> None:
    """Verify that FactoryHeartbeat records real RSS memory telemetry."""
    hb_file = tmp_path / "hb_test.json"
    hb = FactoryHeartbeat(filepath=hb_file)

    res_start = hb.sprint_started(1, "EUR/USD", "15m", "TREND_PULLBACK")
    assert "rss_bytes" in res_start
    assert "rss_mb" in res_start
    assert res_start["rss_bytes"] > 0
    assert res_start["rss_mb"] > 0.0

    res_end = hb.sprint_finished(1, "EUR/USD", "PASSED", "strat_eur_001")
    assert "rss_bytes" in res_end
    assert res_end["rss_bytes"] >= res_start["rss_bytes"] * 0.5

    data = hb.read_heartbeat()
    assert data["rss_bytes"] == res_end["rss_bytes"]
    assert data["rss_mb"] == res_end["rss_mb"]


def test_hourly_digest_buffer_bounded_capacity() -> None:
    """Verify that HourlyDigestBuffer bounds memory growth and drops oldest entries."""
    buffer = HourlyDigestBuffer(interval_seconds=3600.0, max_entries=50)

    for i in range(150):
        buffer.record_sprint(
            sprint_id=i,
            symbol="EUR/USD",
            timeframe="15m",
            theme="TREND_PULLBACK",
            verdict="FAILED",
            is_promoted=False,
            sharpe=0.5,
            trades=10,
        )

    # Buffer must never exceed max_entries
    assert len(buffer.entries) == 50
    # Oldest entries were popped, so entries start from 100 to 149
    assert buffer.entries[0].sprint_id == 100
    assert buffer.entries[-1].sprint_id == 149


def test_sprint_memory_stability_20_iterations() -> None:
    """Verify that running 20 fast research sprints in-process does not produce unbounded RSS growth."""
    from scripts.run_hermes_alpha_orchestrator import HermesAlphaOrchestrator

    # Mock LLM and Discord to isolate in-process memory behavior
    with patch.object(HermesAlphaOrchestrator, "_call_llm", return_value=""), \
         patch("scripts.run_hermes_alpha_orchestrator.get_discord_bridge"), \
         patch("scripts.run_hermes_alpha_orchestrator.get_discord_transport"):

        orchestrator = HermesAlphaOrchestrator()
        proc = psutil.Process()

        # Warm-up phase: run 2 sprints to initialize caches, libraries, DB connection pools
        for i in range(2):
            orchestrator.execute_research_sprint(
                symbol="EUR/USD",
                sprint_idx=i + 1,
                timeframe="15m",
                theme="TREND_PULLBACK",
                fast_mode=True,
                candle_count=500,
            )

        gc.collect()
        rss_baseline = proc.memory_info().rss / (1024.0 * 1024.0)

        # Execution phase: run 20 sprints
        for i in range(2, 22):
            orchestrator.execute_research_sprint(
                symbol="EUR/USD",
                sprint_idx=i + 1,
                timeframe="15m",
                theme="TREND_PULLBACK",
                fast_mode=True,
                candle_count=500,
            )

        gc.collect()
        rss_final = proc.memory_info().rss / (1024.0 * 1024.0)
        rss_delta = rss_final - rss_baseline

        # Assert memory growth remains tightly bounded (< 50 MB growth across 20 sprints)
        assert rss_delta < 50.0, f"Memory leak detected: RSS grew by {rss_delta:.1f} MB (baseline: {rss_baseline:.1f} MB, final: {rss_final:.1f} MB)"
