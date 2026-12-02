"""Unit tests for Phase 3: Factory Funnel Metrics & Observability."""

from __future__ import annotations

import sys
from decimal import Decimal
from unittest.mock import MagicMock

from quantara.factory.funnel import (
    FactoryFunnelTracker,
    FunnelEvent,
    FunnelStage,
    FunnelStatus,
)


def test_funnel_event_serialization():
    ev = FunnelEvent(
        cycle_id="cycle_001",
        hypothesis_id="hypo_001",
        strategy_id="strat_001",
        theme="asian_reversion",
        archetype="limit_fade",
        instrument="EUR/USD",
        stage=FunnelStage.WFO_PASS,
        status=FunnelStatus.REJECTED,
        rejection_reason="WFO_DECAY_FAILED",
        metrics={"mean_test_sharpe": Decimal("0.35"), "folds": 5},
    )
    d = ev.to_dict()
    assert d["cycle_id"] == "cycle_001"
    assert d["stage"] == "WFO_PASS"
    assert d["status"] == "REJECTED"
    assert d["rejection_reason"] == "WFO_DECAY_FAILED"
    assert d["metrics"]["folds"] == 5


def test_funnel_tracker_record_and_stats():
    mock_engine = MagicMock()
    mock_conn = MagicMock()
    mock_engine.connect.return_value.__enter__.return_value = mock_conn
    mock_engine.begin.return_value.__enter__.return_value = mock_conn

    tracker = FactoryFunnelTracker(engine=mock_engine)

    # 1. Test record_event
    ev = FunnelEvent(
        cycle_id="cycle_test",
        hypothesis_id="hypo_test",
        strategy_id="strat_test",
        theme="asian_reversion",
        archetype="limit_fade",
        instrument="EUR/USD",
        stage=FunnelStage.HYPOTHESIS_GENERATED,
        status=FunnelStatus.PASSED,
    )
    tracker.record_event(ev)
    assert mock_conn.execute.called

    # 2. Test get_rolling_stats with mock db responses
    mock_conn.execute.side_effect = [
        # stage_rows: stage, status, count
        MagicMock(fetchall=lambda: [
            ("HYPOTHESIS_GENERATED", "PASSED", 10),
            ("COMPILED", "PASSED", 10),
            ("WFO_PASS", "PASSED", 6),
            ("WFO_PASS", "REJECTED", 4),
            ("OOS_VALIDATED", "PASSED", 2),
            ("OOS_VALIDATED", "REJECTED", 8),
        ]),
        # theme_rows: theme, stage, status, count
        MagicMock(fetchall=lambda: [
            ("asian_reversion", "HYPOTHESIS_GENERATED", "PASSED", 5),
            ("asian_reversion", "OOS_VALIDATED", "PASSED", 1),
            ("london_breakout", "HYPOTHESIS_GENERATED", "PASSED", 5),
            ("london_breakout", "OOS_VALIDATED", "PASSED", 1),
        ]),
        # inst_rows: instrument, stage, status, count
        MagicMock(fetchall=lambda: [
            ("EUR/USD", "HYPOTHESIS_GENERATED", "PASSED", 6),
            ("EUR/USD", "OOS_VALIDATED", "PASSED", 2),
            ("GBP/USD", "HYPOTHESIS_GENERATED", "PASSED", 4),
            ("GBP/USD", "OOS_VALIDATED", "PASSED", 0),
        ]),
        # arch_rows: archetype, stage, status, count
        MagicMock(fetchall=lambda: [
            ("mean_reversion", "HYPOTHESIS_GENERATED", "PASSED", 10),
            ("mean_reversion", "OOS_VALIDATED", "PASSED", 2),
        ]),
        # rejection_rows: rejection_reason, count
        MagicMock(fetchall=lambda: [
            ("WFO_DECAY_FAILED", 4),
            ("COST_STRESS_FRAGILITY", 2),
        ]),
        # total_cycles_window
        MagicMock(scalar=lambda: 10),
        # total_cycles_30d
        MagicMock(scalar=lambda: 10),
        # total_cycles_7d
        MagicMock(scalar=lambda: 5),
        # total_cycles_24h
        MagicMock(scalar=lambda: 2),
        # oos_7d
        MagicMock(scalar=lambda: 1),
        # oos_30d
        MagicMock(scalar=lambda: 2),
    ]

    stats = tracker.get_rolling_stats(days=30)
    assert stats["total_cycles_30d"] == 10
    assert stats["total_cycles_7d"] == 5
    assert stats["pass_rate_30d"] == 20.0
    assert stats["pass_rate_7d"] == 20.0
    assert "WFO_PASS" in stats["stages"]
    assert stats["stages"]["WFO_PASS"]["pass_rate_pct"] == 60.0
    assert len(stats["top_rejections"]) == 2
    assert stats["top_rejections"][0]["reason"] == "WFO_DECAY_FAILED"

    # 3. Test format_funnel_summary
    summary = tracker.format_funnel_summary(days=30, stats=stats)
    assert "ALPHA FACTORY // VALIDATION FUNNEL" in summary
    assert "Wfo Pass" in summary
    assert "Top Rejection Bottlenecks:" in summary


def test_mcp_trading_telemetry_funnel():
    import os
    from pathlib import Path

    os.environ["QUANTARA_DATABASE_URL"] = (
        "postgresql+psycopg://jay:CHANGE_ME_DB_PASSWORD@localhost:5432/quantara_test"
    )
    if "psutil" not in sys.modules:
        sys.modules["psutil"] = MagicMock()

    mcp_path = Path("/opt/quantara-observability-mcp")
    if str(mcp_path) not in sys.path:
        sys.path.insert(0, str(mcp_path))

    import modules

    status_data = modules.backtesting_status()
    assert "status" in status_data
    assert "latest_wfo_runs" in status_data
    assert "rejected_candidates" in status_data

    funnel_data = modules.factory_funnel(days=30)
    assert "status" in funnel_data
    assert "summary_text" in funnel_data
