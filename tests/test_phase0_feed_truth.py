"""Phase 0 Feed Truth verification tests.

Verifies:
1. Replay of 2026-11-24 situation (fresh ticks, 13-hour-old bars, open market) -> DEGRADED.
2. Same data on Saturday -> MARKET_CLOSED.
3. Recovery transition (DEGRADED -> HEALTHY) with rate-limited alerts.
4. Crypto 24/7 weekend handling.
5. Live feed cache non-stagnation in VantageDemoBridgeQuoteSource.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest

from quantara.market_data.health_monitor import (
    DataFeedHealthMonitor,
    FeedStatus,
)
from quantara.market_data.paper_feed import VantageDemoBridgeQuoteSource


def test_replay_2026_11_24_fresh_ticks_stale_bars_open_market():
    """Replay 2026-11-24 situation: fresh ticks (10s old), 13-hour-old bars, open market (Tuesday).
    Must evaluate to DEGRADED and pause entries (fail-closed).
    """
    monitor = DataFeedHealthMonitor(
        max_quote_stale_seconds=300.0,
        max_candle_stale_seconds=1800.0,
        alert_cooldown_seconds=900.0,
    )
    # Tuesday 2026-11-24 04:10:00 UTC (open market)
    simulated_now = datetime(2026, 11, 24, 4, 10, 0, tzinfo=UTC)

    # Fresh tick arriving 10 seconds ago
    fresh_tick_ts = simulated_now - timedelta(seconds=10)
    monitor.record_quote("EUR/USD", fresh_tick_ts)

    # 13-hour old closed bar from yesterday (2026-11-23 16:14:59 UTC)
    stale_bar_ts = datetime(2026, 11, 23, 16, 14, 59, tzinfo=UTC)
    monitor.record_candle("EUR/USD", stale_bar_ts, timeframe_seconds=900.0)

    metrics = monitor.evaluate_symbol("EUR/USD", now=simulated_now)
    assert metrics.status == FeedStatus.DEGRADED
    assert metrics.tick_age_s == pytest.approx(10.0, abs=1.0)
    assert metrics.newest_bar_age_s == pytest.approx(42901.0, abs=2.0)  # ~11.9 hours

    # Verify pause entries triggers fail-closed
    should_pause, reason = monitor.should_pause_entries("EUR/USD", data_mode="LIVE_FEED", now=simulated_now)
    assert should_pause is True
    assert "DEGRADED" in reason


def test_same_data_on_saturday_evaluates_to_market_closed():
    """Same tick/candle data evaluated on Saturday 12:00 UTC -> MARKET_CLOSED."""
    monitor = DataFeedHealthMonitor()
    # Saturday 2026-11-28 12:00:00 UTC
    saturday_now = datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)

    stale_bar_ts = saturday_now - timedelta(hours=13)
    monitor.record_quote("EUR/USD", saturday_now - timedelta(seconds=10))
    monitor.record_candle("EUR/USD", stale_bar_ts, timeframe_seconds=900.0)

    metrics = monitor.evaluate_symbol("EUR/USD", now=saturday_now)
    assert metrics.status == FeedStatus.MARKET_CLOSED

    should_pause, reason = monitor.should_pause_entries("EUR/USD", data_mode="LIVE_FEED", now=saturday_now)
    assert should_pause is True
    assert "closed" in reason.lower()


def test_crypto_trades_24_7_on_saturday_evaluates_to_degraded():
    """Crypto symbols (BTC/USD) trade 24/7 and are evaluated for staleness even on Saturdays."""
    monitor = DataFeedHealthMonitor()
    saturday_now = datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)

    stale_bar_ts = saturday_now - timedelta(hours=5)
    monitor.record_quote("BTC/USD", saturday_now - timedelta(seconds=10))
    monitor.record_candle("BTC/USD", stale_bar_ts, timeframe_seconds=900.0)

    metrics = monitor.evaluate_symbol("BTC/USD", now=saturday_now)
    assert metrics.status == FeedStatus.DEGRADED


def test_transition_alerts_to_degraded_and_recovery():
    """Verify rate-limited alerts on transition to DEGRADED and on RECOVERY."""
    monitor = DataFeedHealthMonitor(alert_cooldown_seconds=600.0)
    mock_transport = MagicMock()
    simulated_now = datetime(2026, 11, 24, 4, 10, 0, tzinfo=UTC)

    # 1. Initially healthy
    monitor.record_quote("EUR/USD", simulated_now - timedelta(seconds=10))
    monitor.record_candle("EUR/USD", simulated_now - timedelta(seconds=300), timeframe_seconds=900.0)
    m1 = monitor.evaluate_symbol("EUR/USD", now=simulated_now)
    assert m1.status == FeedStatus.HEALTHY

    # 2. Feed degrades (bar stops updating)
    simulated_later = simulated_now + timedelta(seconds=2000)
    # Tick is fresh, but candle is now 2300s old (> 1800s)
    monitor.record_quote("EUR/USD", simulated_later - timedelta(seconds=5))
    alerted = monitor.check_and_alert_transition("EUR/USD", transport=mock_transport, now=simulated_later)
    assert alerted is True
    assert mock_transport.send_message.call_count == 1
    call_args = mock_transport.send_message.call_args[1]
    assert "FEED DEGRADED" in call_args["content"]

    # 3. Subsequent check during DEGRADED suppresses duplicate alert (rate-limited)
    simulated_repeat = simulated_later + timedelta(seconds=60)
    alerted_repeat = monitor.check_and_alert_transition("EUR/USD", transport=mock_transport, now=simulated_repeat)
    assert alerted_repeat is False
    assert mock_transport.send_message.call_count == 1

    # 4. Recovery: fresh quote and bar arrive
    simulated_recovery = simulated_later + timedelta(seconds=300)
    monitor.record_quote("EUR/USD", simulated_recovery - timedelta(seconds=5))
    monitor.record_candle("EUR/USD", simulated_recovery - timedelta(seconds=60), timeframe_seconds=900.0)
    alerted_recovery = monitor.check_and_alert_transition("EUR/USD", transport=mock_transport, now=simulated_recovery)
    assert alerted_recovery is True
    assert mock_transport.send_message.call_count == 2
    recovery_args = mock_transport.send_message.call_args[1]
    assert "FEED RECOVERED" in recovery_args["content"]


def test_vantage_bridge_quote_source_converts_timestamps_to_utc():
    """Verify that VantageDemoBridgeQuoteSource converts broker server time to true UTC."""
    bridge = VantageDemoBridgeQuoteSource(bridge_url="http://127.0.0.1:8002")

    # Mock /tick/EURUSD returning broker server time (1795500602 = 06:10:02 broker time = 04:10:02 UTC)
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "symbol": "EURUSD",
        "time": 1795500602,
        "bid": 1.0909,
        "ask": 1.09104,
        "last": 0.0,
        "volume": 0,
    }

    with patch("httpx.get", return_value=mock_resp):
        quote = bridge.fetch_latest_quote("EUR/USD")
        assert quote.bid == Decimal("1.0909")
        assert quote.ask == Decimal("1.09104")
        # Event time in UTC must correspond to 04:10:02 UTC
        event_dt = datetime.fromtimestamp(quote.event_time_ns / 1e9, tz=UTC)
        assert event_dt.hour == 4
        assert event_dt.minute == 10
        assert event_dt.second == 2


def test_vantage_bridge_live_feed_does_not_freeze_on_cached_bars():
    """Verify that fetch_candles_raw in LIVE_FEED mode queries bridge and returns newest bars."""
    bridge = VantageDemoBridgeQuoteSource(bridge_url="http://127.0.0.1:8002")
    bridge.last_broker_timestamp = datetime(2026, 11, 24, 6, 0, 0, tzinfo=UTC)

    # Simulate first fetch at 05:45 broker time (03:45 UTC)
    mock_resp_1 = MagicMock()
    mock_resp_1.status_code = 200
    mock_resp_1.json.return_value = [
        [1795498200000, "1.09096", "1.09128", "1.09093", "1.09114", "850", 1795499099999]
    ]

    with patch("httpx.get", return_value=mock_resp_1):
        bars_1 = bridge.fetch_candles_raw("EUR/USD", timeframe="M15", count=1, data_mode="LIVE_FEED")
        assert len(bars_1) == 1
        # Check that end time was converted to UTC: 05:44:59 broker -> 03:44:59 UTC
        first_end_dt = datetime.fromtimestamp(bars_1[0][6] / 1000.0, tz=UTC)
        assert first_end_dt.hour == 3
        assert first_end_dt.minute == 44

    # Simulate second fetch 15 minutes later with new bar
    mock_resp_2 = MagicMock()
    mock_resp_2.status_code = 200
    mock_resp_2.json.return_value = [
        [1795499100000, "1.09115", "1.09126", "1.09099", "1.09105", "525", 1795499999999]
    ]

    with patch("httpx.get", return_value=mock_resp_2):
        bars_2 = bridge.fetch_candles_raw("EUR/USD", timeframe="M15", count=1, data_mode="LIVE_FEED")
        assert len(bars_2) == 1
        second_end_dt = datetime.fromtimestamp(bars_2[0][6] / 1000.0, tz=UTC)
        assert second_end_dt.hour == 3
        assert second_end_dt.minute == 59
        # Cache must not be frozen to the old bar
        assert bars_2[0][6] != bars_1[0][6]


def test_vantage_bridge_refreshes_stale_broker_timestamp():
    """Verify fetch_candles_raw refreshes a stale (>10s) last_broker_timestamp instead of rejecting valid closed bars."""
    from quantara.market_data.broker_time import utc_to_broker_epoch

    bridge = VantageDemoBridgeQuoteSource(bridge_url="http://127.0.0.1:8002")
    now_utc = datetime.now(UTC)
    # Simulate frozen startup timestamp from 14 hours ago
    bridge.last_broker_timestamp = now_utc - timedelta(hours=14)

    closed_end_utc = now_utc - timedelta(minutes=5)
    closed_start_utc = closed_end_utc - timedelta(minutes=15)
    broker_start_ms = utc_to_broker_epoch(closed_start_utc) * 1000
    broker_end_ms = utc_to_broker_epoch(closed_end_utc) * 1000 + 999
    broker_tick_sec = utc_to_broker_epoch(now_utc)

    candle_resp = MagicMock()
    candle_resp.status_code = 200
    candle_resp.json.return_value = [
        [broker_start_ms, "1.0900", "1.0910", "1.0895", "1.0905", "500", broker_end_ms]
    ]

    tick_resp = MagicMock()
    tick_resp.status_code = 200
    tick_resp.json.return_value = {
        "symbol": "EURUSD",
        "time": broker_tick_sec,
        "bid": 1.0905,
        "ask": 1.0907,
        "last": 0.0,
        "volume": 0,
    }

    def fake_get(url: str, timeout: float = 10.0):
        if "/tick/" in url:
            return tick_resp
        return candle_resp

    with patch("httpx.get", side_effect=fake_get):
        bars = bridge.fetch_candles_raw("EUR/USD", timeframe="M15", count=1, data_mode="LIVE_FEED")

    assert len(bars) == 1
    assert bridge.last_broker_timestamp >= now_utc - timedelta(seconds=5)
