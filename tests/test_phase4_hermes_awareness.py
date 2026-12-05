"""Phase 4 tests: Hermes live-state, cost, incident, and universe awareness."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from quantara.factory.hermes_context import (
    HARD_LIMITS,
    LIVE_SUPPORTED_UNIVERSE,
    HermesLiveStateSnapshot,
    format_hermes_prompt_context,
)
from quantara.factory.live_learning import LiveLesson


def test_supported_universe_excludes_sol_and_limits_are_locked() -> None:
    assert "EUR/USD" in LIVE_SUPPORTED_UNIVERSE
    assert "XAU/USD" in LIVE_SUPPORTED_UNIVERSE
    assert "BTC/USD" in LIVE_SUPPORTED_UNIVERSE
    assert all("SOL" not in sym for sym in LIVE_SUPPORTED_UNIVERSE)
    assert HARD_LIMITS["sol_ban"] is True
    assert HARD_LIMITS["gates_relaxable"] is False
    assert HARD_LIMITS["option_b_min_trades"] == 30


def test_format_hermes_prompt_context_includes_live_metrics_and_incidents() -> None:
    snap = HermesLiveStateSnapshot(
        generated_at=datetime(2026, 12, 4, 13, 0, tzinfo=UTC),
        supported_universe=LIVE_SUPPORTED_UNIVERSE,
        grade_a_trade_count=12,
        grade_a_net_pnl=Decimal("-45.50"),
        total_fees=Decimal("12.30"),
        total_slippage=Decimal("4.20"),
        unreconciled_accounts=1,
        degraded_feed_events_24h=3,
        rejected_orders_24h=2,
        lessons=(
            LiveLesson(
                strategy_id="london_orb_gbpusd",
                symbol="GBP/USD",
                grade_a_trades=12,
                wins=4,
                win_rate=Decimal("0.3333"),
                expected_win_rate=Decimal("0.55"),
                net_pnl=Decimal("-45.50"),
                mean_net_pnl=Decimal("-3.79"),
                expected_expectancy=Decimal("5.00"),
                total_fees=Decimal("12.30"),
                total_slippage=Decimal("4.20"),
                confidence_tier="MODERATE",
                is_trusted=True,
                recommendation="REVIEW_STRATEGY",
                rules=("Diverges below expected win rate.",),
            ),
        ),
        hard_limits=dict(HARD_LIMITS),
    )
    txt = format_hermes_prompt_context(snap)
    assert "Grade-A Live Trades: 12" in txt
    assert "Net PnL: $-45.50" in txt
    assert "unreconciled_accounts=1" in txt
    assert "degraded_feed_fills=3" in txt
    assert "london_orb_gbpusd" in txt
    assert "Non-Relaxable Gates" in txt
