"""Unit and integration tests for read-only vault collectors."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from quantara.reporting.vault.collect import (
    calculate_option_b_stats,
    group_and_classify_trades,
    make_engine,
    readonly_connection,
)
from quantara.reporting.vault.models import TradeRow

# --- 1. Pure In-Memory Grouping & Classification Tests ---


def test_group_and_classify_trades_in_memory() -> None:
    """Verifies in-memory trade grouping, live vs replay counting, and Decimal PnL summation."""
    t1 = datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC)
    t2 = datetime(2026, 11, 21, 14, 30, 0, tzinfo=UTC)
    t3 = datetime(2026, 11, 22, 1, 15, 0, tzinfo=UTC)

    raw_data = [
        # strat_a: 2 live trades, 1 replay trade
        ("strat_a", t1, "TRADE", Decimal("10.50"), "LIVE_FEED"),
        ("strat_a", t2, "TRADE", Decimal("20.25"), "LIVE_FEED"),
        ("strat_a", t3, "REPLAY", Decimal("-5.00"), "HISTORICAL_REPLAY"),
        # strat_b: 1 unknown trade, 1 replay trade
        ("strat_b", t1, "ORDER", Decimal("100.00"), "UNKNOWN"),
        ("strat_b", t2, "ORDER", Decimal("50.00"), "HISTORICAL_REPLAY"),
    ]

    grouped = group_and_classify_trades(raw_data)

    # Check strat_a
    entry_a = grouped["strat_a"]
    assert entry_a["live_count"] == 2
    assert entry_a["replay_count"] == 1
    assert entry_a["unknown_count"] == 0
    assert entry_a["live_pnl"] == Decimal("30.75")
    assert entry_a["last_live_at"] == t2
    assert len(entry_a["live_trades"]) == 2

    # Check strat_b
    entry_b = grouped["strat_b"]
    assert entry_b["live_count"] == 0
    assert entry_b["replay_count"] == 1
    assert entry_b["unknown_count"] == 1
    assert entry_b["live_pnl"] == Decimal("0.00")
    assert entry_b["last_live_at"] is None
    assert len(entry_b["live_trades"]) == 0


def test_group_and_classify_empty() -> None:
    """Empty trade history produces an empty dictionary."""
    grouped = group_and_classify_trades([])
    assert grouped == {}


def test_calculate_option_b_stats_empty() -> None:
    """Option B stats for empty trade history returns n_live=0 and non-passed."""
    stats = calculate_option_b_stats("strat_empty", [])
    assert stats is not None
    assert stats.n_live == 0
    assert stats.gates_passed is False
    assert stats.sharpe_ci_lower is None


def test_calculate_option_b_stats_with_trades() -> None:
    """Option B stats evaluates live trades using canonical statistics engine."""
    dt = datetime(2026, 11, 22, 5, 0, 0, tzinfo=UTC)
    trades = [
        TradeRow(
            filled_at=dt,
            execution_kind="TRADE",
            realized_pnl=Decimal("15.20"),
            data_mode="LIVE_FEED",
        ),
        TradeRow(
            filled_at=dt,
            execution_kind="TRADE",
            realized_pnl=Decimal("25.80"),
            data_mode="LIVE_FEED",
        ),
    ]
    stats = calculate_option_b_stats("strat_test", trades)
    assert stats is not None
    assert stats.n_live == 2
    # 2 trades is insufficient for Option B (needs 30) -> gates_passed must be False
    assert stats.gates_passed is False


# --- 2. Database Read-Only Enforcement Integration Test ---


def test_readonly_connection_blocks_writes() -> None:
    """Proves that readonly_connection raises an error on any INSERT attempt."""
    test_dsn = os.environ.get(
        "QUANTARA_TEST_DATABASE_URL",
        "postgresql+psycopg://jay:CHANGE_ME_DB_PASSWORD@localhost:5432/quantara_test",
    )
    # Strict isolation check: Never run against production
    if "quantara_dev" in test_dsn:
        pytest.skip("Test requires dedicated quantara_test database, aborting.")

    try:
        engine = make_engine(test_dsn)
        with readonly_connection(engine) as conn:
            # Verify read queries work
            val = conn.execute(text("SELECT 1")).scalar()
            assert val == 1

            # Verify write query is strictly blocked by PostgreSQL read-only transaction
            with pytest.raises(DBAPIError) as exc_info:
                conn.execute(text("CREATE TEMPORARY TABLE _vault_test_readonly (id int);"))
            assert "read-only" in str(exc_info.value).lower()
    except Exception as e:
        if "connection refused" in str(e).lower():
            pytest.skip("Local test postgres is unreachable in this environment.")
        raise
