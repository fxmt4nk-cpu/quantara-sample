"""Phase 8 M2 (NewsCalendarFetcher) + M4 (/portfolio view) tests."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from quantara.trading.news_guard import (
    EconomicEvent,
    NewsCalendarFetcher,
    NewsCalendarGuard,
    _parse_ff_xml,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

_SAMPLE_XML = """\
<?xml version="1.0" encoding="UTF-8"?>
<weeklyevents>
<eventInfo>
  <date>01-15-2025</date>
  <time>08:30AM</time>
  <country>USD</country>
  <title>CPI m/m</title>
  <impact>High</impact>
  <forecast>0.3%</forecast>
  <previous>0.2%</previous>
</eventInfo>
<eventInfo>
  <date>01-15-2025</date>
  <time>All Day</time>
  <country>EUR</country>
  <title>ECB Summit</title>
  <impact>High</impact>
  <forecast></forecast>
  <previous></previous>
</eventInfo>
<eventInfo>
  <date>01-16-2025</date>
  <time>02:00PM</time>
  <country>GBP</country>
  <title>BOE Rate Decision</title>
  <impact>Medium</impact>
  <forecast>5.25%</forecast>
  <previous>5.25%</previous>
</eventInfo>
</weeklyevents>
"""


# ---------------------------------------------------------------------------
# M2: _parse_ff_xml
# ---------------------------------------------------------------------------


_SAMPLE_REAL_EVENT_XML = """\
<?xml version="1.0" encoding="windows-1252"?>
<weeklyevents>
	<event>
		<title>Non-Farm Employment Change</title>
		<country>USD</country>
		<date><![CDATA[10-24-2026]]></date>
		<time><![CDATA[8:30am]]></time>
		<impact><![CDATA[High]]></impact>
		<forecast><![CDATA[150K]]></forecast>
		<previous><![CDATA[254K]]></previous>
	</event>
</weeklyevents>
"""


def test_parse_ff_xml_real_event_tag() -> None:
    events = _parse_ff_xml(_SAMPLE_REAL_EVENT_XML)
    assert len(events) == 1
    assert events[0].name == "Non-Farm Employment Change"
    assert events[0].currency == "USD"
    assert events[0].impact == "HIGH"
    assert events[0].forecast == "150K"
    assert events[0].event_time.hour == 8
    assert events[0].event_time.minute == 30


def test_parse_ff_xml_includes_timed_events() -> None:
    events = _parse_ff_xml(_SAMPLE_XML)
    names = [e.name for e in events]
    assert "CPI m/m" in names
    assert "BOE Rate Decision" in names


def test_parse_ff_xml_skips_all_day() -> None:
    events = _parse_ff_xml(_SAMPLE_XML)
    # "All Day" events should be filtered out
    assert all(e.name != "ECB Summit" for e in events)


def test_parse_ff_xml_cpi_fields() -> None:
    events = _parse_ff_xml(_SAMPLE_XML)
    cpi = next(e for e in events if e.name == "CPI m/m")
    assert cpi.currency == "USD"
    assert cpi.event_time.hour == 8
    assert cpi.event_time.minute == 30
    assert cpi.forecast == "0.3%"


def test_parse_ff_xml_malformed() -> None:
    assert _parse_ff_xml("not xml at all <><><") == []


# ---------------------------------------------------------------------------
# M2: NewsCalendarFetcher
# ---------------------------------------------------------------------------


def _mock_session(status: int = 200, body: str = _SAMPLE_XML) -> MagicMock:
    mock_resp = AsyncMock()
    mock_resp.status = status
    mock_resp.text = AsyncMock(return_value=body)
    ctx = AsyncMock()
    ctx.__aenter__ = AsyncMock(return_value=mock_resp)
    ctx.__aexit__ = AsyncMock(return_value=False)
    session = MagicMock()
    session.get = MagicMock(return_value=ctx)
    return session


def test_fetcher_populates_guard() -> None:
    guard = NewsCalendarGuard()
    fetcher = NewsCalendarFetcher(guard=guard, refresh_hours=6)
    events = asyncio.run(fetcher.fetch_once(_mock_session()))
    assert len(events) >= 2
    guard.reload_events(events)
    assert len(guard.events) >= 2


def test_fetcher_http_error_returns_empty() -> None:
    guard = NewsCalendarGuard()
    fetcher = NewsCalendarFetcher(guard=guard)
    events = asyncio.run(fetcher.fetch_once(_mock_session(status=503)))
    assert events == []


# ---------------------------------------------------------------------------
# M2: reload_events sorts
# ---------------------------------------------------------------------------


def test_guard_reload_sorted() -> None:
    guard = NewsCalendarGuard()
    t1 = datetime.now(UTC) + timedelta(hours=2)
    t2 = datetime.now(UTC) + timedelta(hours=1)
    guard.reload_events(
        [
            EconomicEvent("id1", "FOMC", "USD", "HIGH", t1),
            EconomicEvent("id2", "CPI", "USD", "HIGH", t2),
        ]
    )
    assert guard.events[0].name == "CPI"
    assert guard.events[1].name == "FOMC"


# ---------------------------------------------------------------------------
# M4: portfolio_view
# ---------------------------------------------------------------------------


def test_portfolio_view_empty() -> None:
    from quantara.control.views import AtlasViewFormatter

    text, markup = AtlasViewFormatter.portfolio_view(
        account=None,
        positions={},
        realized_vols={},
        alloc_weights={},
        vol_scale=Decimal("1"),
        target_vol=Decimal("15"),
        realized_vol_pct=Decimal("0"),
    )
    assert "PORTFOLIO DASHBOARD" in text
    assert "No open positions" in text
    assert "accumulating" in text
    assert "inline_keyboard" in markup


def test_portfolio_view_with_weights() -> None:
    from quantara.control.views import AtlasViewFormatter

    text, _ = AtlasViewFormatter.portfolio_view(
        account=None,
        positions={},
        realized_vols={"BTCUSDT": Decimal("80"), "EURUSD": Decimal("8")},
        alloc_weights={"BTCUSDT": Decimal("0.15"), "EURUSD": Decimal("0.45")},
        vol_scale=Decimal("0.75"),
        target_vol=Decimal("15"),
        realized_vol_pct=Decimal("22.5"),
    )
    assert "EURUSD" in text
    assert "0.75" in text
    assert "22.5" in text


# ---------------------------------------------------------------------------
# M4: /portfolio router command
# ---------------------------------------------------------------------------


def _make_router() -> tuple[Any, str]:
    from uuid import uuid4

    from quantara.control.audit import AtlasAuditLogger
    from quantara.control.auth import AtlasRBACManager, AtlasRole, AtlasUser
    from quantara.control.router import AtlasRouter
    from quantara.control.store import AtlasOperationsStore

    rbac = AtlasRBACManager()
    tg_id = "99999"
    rbac.register_user(
        AtlasUser(
            user_id=uuid4(),
            telegram_id=tg_id,
            username="jay",
            display_name="Jay",
            role=AtlasRole.SUPER_ADMIN,
        )
    )
    return (
        AtlasRouter(
            rbac=rbac,
            audit_logger=AtlasAuditLogger(),
            store=AtlasOperationsStore(),
            environment="PAPER",
        ),
        tg_id,
    )


def test_portfolio_command_basic() -> None:
    router, tg_id = _make_router()
    resp = asyncio.run(router.handle_message(tg_id, "/portfolio"))
    assert "PORTFOLIO DASHBOARD" in resp.text


def test_portfolio_command_with_parity() -> None:
    from quantara.portfolio.risk_parity import MultiAssetRiskParityEngine

    router, tg_id = _make_router()
    router._risk_parity = MultiAssetRiskParityEngine()
    router._realized_vols = {
        "BTCUSDT": Decimal("75"),
        "EURUSD": Decimal("7.5"),
        "XAUUSD": Decimal("14"),
    }
    resp = asyncio.run(router.handle_message(tg_id, "/portfolio"))
    assert "PORTFOLIO DASHBOARD" in resp.text
    # At least one symbol visible in the allocation section
    assert any(s in resp.text for s in ("EURUSD", "BTCUSDT", "XAUUSD"))
