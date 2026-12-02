"""Unit tests for Discord webhook transport."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import MagicMock, patch

from quantara.control.discord_transport import DiscordTransport


def test_discord_transport_mocked():
    transport = DiscordTransport()
    # Inject mock webhook
    transport._webhooks["live-executions"] = "https://discord.com/api/webhooks/YOUR_WEBHOOK_ID/YOUR_WEBHOOK_TOKEN"
    transport._webhooks["fortress-risk"] = "https://discord.com/api/webhooks/YOUR_WEBHOOK_ID/YOUR_WEBHOOK_TOKEN"
    transport._webhooks["paper-executions"] = "https://discord.com/api/webhooks/YOUR_WEBHOOK_ID/YOUR_WEBHOOK_TOKEN"
    transport._webhooks["session-feed"] = "https://discord.com/api/webhooks/YOUR_WEBHOOK_ID/YOUR_WEBHOOK_TOKEN"
    transport._webhooks["macro-calendar"] = "https://discord.com/api/webhooks/YOUR_WEBHOOK_ID/YOUR_WEBHOOK_TOKEN"
    transport._webhooks["discovery-feed"] = "https://discord.com/api/webhooks/YOUR_WEBHOOK_ID/YOUR_WEBHOOK_TOKEN"
    transport._webhooks["incident-room"] = "https://discord.com/api/webhooks/YOUR_WEBHOOK_ID/YOUR_WEBHOOK_TOKEN"

    mock_resp = MagicMock()
    mock_resp.status = 204
    mock_resp.__enter__.return_value = mock_resp

    with patch("urllib.request.urlopen", return_value=mock_resp):
        # 1. Trade Fill
        res1 = transport.post_trade_fill(
            symbol="USDJPY",
            side="BUY",
            qty=Decimal("0.01"),
            price=Decimal("152.45"),
            sl=Decimal("151.80"),
            tp=Decimal("153.50"),
            strategy="scraped_quickie_usdjpy",
            is_live=True,
        )
        assert res1 is True

        # 2. Risk Alert
        res2 = transport.post_risk_alert(
            title="Margin Warning",
            message="Account margin utilization reached 45%",
            level="WARNING",
        )
        assert res2 is True

        # 3. Soak Update
        res3 = transport.post_soak_update(
            strategy_key="scraped_quickie_btcusd",
            trades=14,
            win_rate=0.64,
            realized_pnl=124.50,
            max_drawdown=0.024,
            drift_status="healthy",
        )
        assert res3 is True

        # 4. Session Transition
        res4 = transport.post_chronos_session(
            session_name="London Open Kill Zone",
            event="START",
            symbol="EURUSD",
        )
        assert res4 is True

        # 5. Macro Calendar
        res5 = transport.post_macro_calendar_event(
            event_name="US CPI (YoY)",
            currency="USD",
            impact="HIGH",
            release_time_utc="12:30",
        )
        assert res5 is True

        # 6. Candidate Discovery
        res6 = transport.post_discovery_candidate(
            strategy_id="scraped_diamond_xauusd",
            instrument="XAUUSD",
            timeframe="M5",
            sharpe=2.15,
            max_drawdown=0.048,
            win_rate=0.62,
        )
        assert res6 is True

        # 7. Incident
        res7 = transport.post_incident(
            title="Heartbeat Drift",
            error_details="Daemon tick delay reached 1200ms",
            severity="WARNING",
        )
        assert res7 is True


def test_test_suite_live_webhook_suppression():
    """Ensure automated tests never dispatch live HTTP requests to Discord API."""
    transport = DiscordTransport()
    transport._webhooks["discovery-feed"] = "https://discord.com/api/webhooks/YOUR_WEBHOOK_ID/YOUR_WEBHOOK_TOKEN"

    # With unmocked urllib, post_embed safely suppresses and returns True without HTTP calls
    res = transport.post_embed("discovery-feed", {"title": "Test Title"})
    assert res is True
