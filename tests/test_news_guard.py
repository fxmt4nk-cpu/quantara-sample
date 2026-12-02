"""Unit and integration tests for Macroeconomic News Calendar Guard."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from quantara.control import (
    AtlasAuditLogger,
    AtlasOperationsStore,
    AtlasRBACManager,
    AtlasRole,
    AtlasUser,
)
from quantara.control.router import AtlasRouter
from quantara.control.views import AtlasViewFormatter
from quantara.trading.news_guard import EconomicEvent, NewsCalendarGuard


def test_news_guard_blackout_boundary():
    ev_time = datetime(2026, 10, 24, 14, 0, tzinfo=UTC)
    event = EconomicEvent(
        event_id="cpi-1",
        name="US Core CPI m/m",
        currency="USD",
        impact="HIGH",
        event_time=ev_time,
        forecast="0.3%",
        previous="0.3%",
    )
    guard = NewsCalendarGuard(events=[event], blackout_minutes_before=15, blackout_minutes_after=15)

    # 16 mins before -> allowed
    t1 = ev_time - timedelta(minutes=16)
    blocked, _ = guard.is_blackout("EURUSD", t1)
    assert not blocked

    # 15 mins before -> blocked
    t2 = ev_time - timedelta(minutes=15)
    blocked, ev = guard.is_blackout("EURUSD", t2)
    assert blocked
    assert ev == event

    # Exact event time -> blocked
    blocked, ev = guard.is_blackout("BTCUSD", ev_time)
    assert blocked
    assert ev == event

    # 15 mins after -> blocked
    t3 = ev_time + timedelta(minutes=15)
    blocked, ev = guard.is_blackout("XAUUSD", t3)
    assert blocked

    # 16 mins after -> allowed
    t4 = ev_time + timedelta(minutes=16)
    blocked, _ = guard.is_blackout("EURUSD", t4)
    assert not blocked


def test_news_guard_symbol_currency_isolation():
    ev_time = datetime(2026, 10, 24, 14, 0, tzinfo=UTC)
    eur_event = EconomicEvent(
        event_id="ecb-1",
        name="ECB Rate Decision",
        currency="EUR",
        impact="HIGH",
        event_time=ev_time,
    )
    guard = NewsCalendarGuard(events=[eur_event])

    # EUR event blocks EURUSD
    blocked, _ = guard.is_blackout("EURUSD", ev_time)
    assert blocked

    # EUR event does NOT block USDJPY or BTCUSDT
    blocked_jpy, _ = guard.is_blackout("USDJPY", ev_time)
    assert not blocked_jpy

    blocked_btc, _ = guard.is_blackout("BTCUSDT", ev_time)
    assert not blocked_btc


def test_news_guard_horizon_and_view():
    now = datetime(2026, 10, 24, 12, 0, tzinfo=UTC)
    e1 = EconomicEvent("1", "Event Soon", "USD", "HIGH", now + timedelta(hours=2))
    e2 = EconomicEvent("2", "Event Far", "USD", "HIGH", now + timedelta(hours=72))
    e3 = EconomicEvent("3", "Low Impact", "USD", "LOW", now + timedelta(hours=3))

    guard = NewsCalendarGuard(events=[e1, e2, e3])
    upcoming = guard.get_upcoming_events(hours=48, now=now)
    assert len(upcoming) == 1
    assert upcoming[0].event_id == "1"

    text, buttons = AtlasViewFormatter.news_view(upcoming, active_blackout_reasons=["USD: CPI"])
    assert "Macroeconomic News Calendar" in text
    assert "ACTIVE BLACKOUT ENFORCEMENT" in text
    assert "Event Soon" in text
    assert buttons["inline_keyboard"][0][0]["callback_data"] == "nav:news"


@pytest.mark.anyio
async def test_router_news_command():
    rbac = AtlasRBACManager()
    user = AtlasUser(uuid4(), "123", "founder", "Founder", AtlasRole.SUPER_ADMIN)
    rbac.register_user(user)
    store = AtlasOperationsStore()

    ev_dt = datetime.now(UTC) + timedelta(hours=5)
    e = EconomicEvent("1", "FOMC Rate Decision", "USD", "HIGH", ev_dt)
    guard = NewsCalendarGuard(events=[e])
    router = AtlasRouter(rbac, AtlasAuditLogger(), store, news_guard=guard)

    res = await router.handle_message("123", "/news")
    assert "Macroeconomic News Calendar" in res.text
    assert "FOMC Rate Decision" in res.text

    # Test callback navigation
    cb_res = await router.handle_callback("123", "nav:news", "cb_1")
    assert "FOMC Rate Decision" in cb_res.text
