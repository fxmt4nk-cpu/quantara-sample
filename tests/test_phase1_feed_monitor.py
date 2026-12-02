"""Unit tests for Phase 1: Market data feed health monitor and paper quote sources."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from quantara.market_data.health_monitor import (
    DataFeedHealthMonitor,
    FeedStatus,
)
from quantara.market_data.paper_feed import (
    VantageDemoBridgeQuoteSource,
    YahooFinanceQuoteSource,
    create_paper_quote_source,
)


def test_feed_health_monitor_healthy_and_stale() -> None:
    """Verify that DataFeedHealthMonitor transitions from HEALTHY to STALE."""
    monitor = DataFeedHealthMonitor(max_quote_stale_seconds=120.0, max_candle_stale_seconds=900.0)
    now = datetime(2026, 11, 18, 12, 0, 0, tzinfo=UTC)  # Wednesday UTC (market open)

    # 1. Unseen symbol is DISCONNECTED
    m_unknown = monitor.evaluate_symbol("EUR/USD", now=now)
    assert m_unknown.status == FeedStatus.DISCONNECTED
    pause, reason = monitor.should_pause_entries("EUR/USD", data_mode="LIVE_FEED", now=now)
    assert pause is True
    assert "DISCONNECTED" in reason

    # 2. Fresh quote + candle makes it HEALTHY
    monitor.record_quote("EUR/USD", timestamp=now - timedelta(seconds=10))
    monitor.record_candle("EUR/USD", availability_time=now - timedelta(seconds=60))
    m_fresh = monitor.evaluate_symbol("EUR/USD", now=now)
    assert m_fresh.status == FeedStatus.HEALTHY
    pause, reason = monitor.should_pause_entries("EUR/USD", data_mode="LIVE_FEED", now=now)
    assert pause is False

    # 3. Old quote + candle (> max stale thresholds) transitions to DEGRADED
    later = now + timedelta(seconds=1000)
    m_stale = monitor.evaluate_symbol("EUR/USD", now=later)
    assert m_stale.status == FeedStatus.DEGRADED
    pause, reason = monitor.should_pause_entries("EUR/USD", data_mode="LIVE_FEED", now=later)
    assert pause is True
    assert "DEGRADED" in reason

    # 4. Replay mode bypasses live feed staleness pause
    pause_replay, reason_replay = monitor.should_pause_entries("EUR/USD", data_mode="HISTORICAL_REPLAY", now=later)
    assert pause_replay is False
    assert "bypassed" in reason_replay


def test_staleness_alert_cooldown() -> None:
    """Verify that alert emission respects cooldown intervals."""
    monitor = DataFeedHealthMonitor(alert_cooldown_seconds=60.0)

    class MockDiscord:
        def __init__(self) -> None:
            self.sent: list[str] = []

        def send_message(self, channel_type: str, content: str) -> None:
            self.sent.append(content)

    discord = MockDiscord()
    # First alert succeeds
    emitted1 = monitor.emit_alert_if_needed("XAU/USD", "Stale by 500s", discord)
    assert emitted1 is True
    assert len(discord.sent) == 1

    # Second alert within cooldown is suppressed
    emitted2 = monitor.emit_alert_if_needed("XAU/USD", "Stale by 510s", discord)
    assert emitted2 is False
    assert len(discord.sent) == 1


def test_paper_quote_source_factory() -> None:
    """Verify quote source factory and implementations."""
    yahoo_src = create_paper_quote_source("yahoo")
    assert isinstance(yahoo_src, YahooFinanceQuoteSource)

    quote = yahoo_src.fetch_latest_quote("EUR/USD")
    assert quote.ask > quote.bid
    assert quote.bid_size > 0

    vantage_src = create_paper_quote_source("vantage_demo")
    assert isinstance(vantage_src, VantageDemoBridgeQuoteSource)
    assert vantage_src.bridge_url == "http://127.0.0.1:8002"


def test_mt5_recovery_runbook_exists() -> None:
    """Verify that docs/runbooks/mt5_bridge_recovery.md exists and adheres to ADR-23."""
    runbook_path = Path(__file__).resolve().parent.parent / "docs" / "runbooks" / "mt5_bridge_recovery.md"
    assert runbook_path.exists()
    content = runbook_path.read_text(encoding="utf-8")
    assert "203.0.113.10" in content
    assert "8001" in content
    assert "ADR-23" in content
    assert "quantara-gateway.service" in content
