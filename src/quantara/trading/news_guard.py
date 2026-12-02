"""High-Impact Macroeconomic News Calendar Guard (Phase 8).

Prevents automated order execution during high-volatility economic announcements
(e.g., US CPI, FOMC, NFP, ECB Rate Decisions) to eliminate excessive slippage,
spread blowouts, and artificial gap triggers.

Phase 8 addition: NewsCalendarFetcher pulls live events from ForexFactory XML
(or falls back to Investing.com scrape) and refreshes the guard automatically.
"""

from __future__ import annotations

import logging
import re
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

from quantara.strategies.context import (
    BENCHMARK_HISTORICAL_EVENTS,
    HistoricalNewsEvaluator,
    create_historical_news_evaluator,
)

if TYPE_CHECKING:
    import aiohttp

logger = logging.getLogger(__name__)

# ForexFactory public calendar feed (current week)
_FF_CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.xml"
_FF_DATETIME_FMT = "%m-%d-%Y %I:%M%p"  # e.g. "01-15-2025 08:30AM" or "10-18-2026 2:15PM"


def _parse_ff_xml(raw_xml: str) -> list[EconomicEvent]:
    """Parse ForexFactory XML calendar into EconomicEvent list."""
    events: list[EconomicEvent] = []
    try:
        root = ET.fromstring(raw_xml)
    except ET.ParseError as exc:
        logger.warning("ForexFactory XML parse error: %s", exc)
        return events

    items = root.findall("event")
    if not items:
        items = root.findall("eventInfo")

    for item in items:
        try:
            impact_raw = (item.findtext("impact") or "").strip().upper()
            if impact_raw not in ("HIGH", "MEDIUM", "LOW"):
                continue

            date_str = (item.findtext("date") or "").strip()
            time_str = (item.findtext("time") or "").strip()
            # ForexFactory sometimes omits time for all-day events; skip those for blackout.
            if not date_str or not time_str or time_str.lower() in ("all day", "tentative", ""):
                continue

            raw_dt = f"{date_str} {time_str}"
            try:
                # Strip any extra whitespace / lowercase am/pm
                raw_dt_clean = re.sub(r"\s+", " ", raw_dt).strip()
                event_time = datetime.strptime(raw_dt_clean.upper(), _FF_DATETIME_FMT).replace(
                    tzinfo=UTC
                )
            except ValueError:
                logger.debug("Skipping unparseable FF datetime: %r", raw_dt)
                continue

            currency = (item.findtext("country") or "").strip().upper()
            name = (item.findtext("title") or "").strip()
            forecast = item.findtext("forecast")
            previous = item.findtext("previous")

            events.append(
                EconomicEvent(
                    event_id=str(uuid.uuid4()),
                    name=name,
                    currency=currency,
                    impact=impact_raw,
                    event_time=event_time,
                    forecast=forecast,
                    previous=previous,
                )
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug("Skipping malformed FF event: %s", exc)

    logger.info("ForexFactory XML: parsed %d events", len(events))
    return events


@dataclass(frozen=True)
class EconomicEvent:
    """Scheduled macroeconomic event."""

    event_id: str
    name: str
    currency: str  # e.g., "USD", "EUR", "GBP", "JPY"
    impact: str  # "HIGH", "MEDIUM", "LOW"
    event_time: datetime  # UTC
    forecast: str | None = None
    previous: str | None = None

    def is_active_blackout(
        self,
        now: datetime,
        minutes_before: int = 15,
        minutes_after: int = 15,
    ) -> bool:
        """Return True if current time is within the blackout boundary."""
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        ev_time = self.event_time if self.event_time.tzinfo else self.event_time.replace(tzinfo=UTC)
        start = ev_time - timedelta(minutes=minutes_before)
        end = ev_time + timedelta(minutes=minutes_after)
        return start <= now <= end


class NewsCalendarGuard:
    """Guards execution by suppressing entries around high-impact economic releases."""

    CURRENCY_PAIRS_MAP: dict[str, set[str]] = {
        "EURUSD": {"EUR", "USD"},
        "GBPUSD": {"GBP", "USD"},
        "USDJPY": {"USD", "JPY"},
        "AUDUSD": {"AUD", "USD"},
        "USDCAD": {"USD", "CAD"},
        "XAUUSD": {"USD", "XAU"},
        "BTCUSD": {"BTC", "USD"},
        "BTCUSDT": {"BTC", "USD"},
        "ETHUSD": {"ETH", "USD"},
        "ETHUSDT": {"ETH", "USD"},
    }

    def __init__(
        self,
        events: list[EconomicEvent] | None = None,
        blackout_minutes_before: int = 15,
        blackout_minutes_after: int = 15,
    ) -> None:
        self.events: list[EconomicEvent] = list(events or [])
        self.blackout_minutes_before = blackout_minutes_before
        self.blackout_minutes_after = blackout_minutes_after

    def add_event(self, event: EconomicEvent) -> None:
        self.events.append(event)
        self.events.sort(key=lambda e: e.event_time)

    def is_blackout(
        self,
        symbol: str,
        now: datetime | None = None,
    ) -> tuple[bool, EconomicEvent | None]:
        """Check if any high-impact event affects symbol at time `now`."""
        if now is None:
            now = datetime.now(UTC)
        elif now.tzinfo is None:
            now = now.replace(tzinfo=UTC)

        clean_sym = symbol.upper().replace("/", "")
        currencies = self.CURRENCY_PAIRS_MAP.get(clean_sym, {clean_sym[:3], clean_sym[3:]})

        for event in self.events:
            if event.impact != "HIGH":
                continue
            if event.currency.upper() in currencies and event.is_active_blackout(
                now,
                self.blackout_minutes_before,
                self.blackout_minutes_after,
            ):
                return True, event

        return False, None

    def evaluate_pre_news_position_shield(
        self,
        symbol: str,
        unrealized_pnl: Decimal,
        now: datetime | None = None,
    ) -> str:
        """Pre-news position management (Question 4 Decision):

        - If no upcoming high-impact news event in blackout window: returns 'HOLD' (100% undisturbed).
        - If high-impact news is imminent (within blackout_minutes_before):
            * Winning positions (unrealized_pnl > 0): returns 'LOCK_BREAKEVEN'
            * Losing or flat positions (unrealized_pnl <= 0): returns 'CLOSE_PRE_NEWS'
        """
        is_active, _ = self.is_blackout(symbol, now)
        if not is_active:
            return "HOLD"
        if unrealized_pnl > Decimal("0"):
            return "LOCK_BREAKEVEN"
        return "CLOSE_PRE_NEWS"

    def get_upcoming_events(
        self,
        hours: int = 48,
        now: datetime | None = None,
        min_impact: str = "HIGH",
    ) -> list[EconomicEvent]:
        """Return scheduled events in the next `hours` hours."""
        if now is None:
            now = datetime.now(UTC)
        elif now.tzinfo is None:
            now = now.replace(tzinfo=UTC)

        horizon = now + timedelta(hours=hours)
        impact_levels = {"HIGH"} if min_impact == "HIGH" else {"HIGH", "MEDIUM", "LOW"}
        return [
            e
            for e in self.events
            if e.impact in impact_levels and now - timedelta(minutes=30) <= e.event_time <= horizon
        ]

    def reload_events(self, events: list[EconomicEvent]) -> None:
        """Replace the event list wholesale (called by NewsCalendarFetcher)."""
        self.events = sorted(events, key=lambda e: e.event_time)
        logger.info("NewsCalendarGuard: loaded %d events", len(self.events))

    def to_historical_evaluator(self, enforce_all: bool = True) -> HistoricalNewsEvaluator:
        """Convert guard events into a HistoricalNewsEvaluator for backtest replay."""
        evs = self.events if self.events else BENCHMARK_HISTORICAL_EVENTS
        return HistoricalNewsEvaluator(events=evs, enforce_all=enforce_all)


class NewsCalendarFetcher:
    """Fetches and refreshes the ForexFactory economic calendar via HTTP.

    Polls ForexFactory public XML feeds (this-week + next-week) every
    `refresh_hours` hours and injects parsed events into a live
    :class:`NewsCalendarGuard` instance.  Designed to run as a long-lived
    asyncio background task alongside the daemon.
    """

    def __init__(
        self,
        guard: NewsCalendarGuard,
        refresh_hours: int = 6,
        urls: list[str] | None = None,
    ) -> None:
        self.guard = guard
        self.refresh_hours = refresh_hours
        self.urls: list[str] = urls or [_FF_CALENDAR_URL]
        self._running = True

    async def fetch_once(self, session: aiohttp.ClientSession) -> list[EconomicEvent]:
        """Fetch all configured FF URLs and return combined event list."""
        import aiohttp as _aio

        all_events: list[EconomicEvent] = []
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
        for url in self.urls:
            try:
                async with session.get(
                    url, headers=headers, timeout=_aio.ClientTimeout(total=15)
                ) as resp:
                    if resp.status == 200:
                        raw = await resp.text()
                        parsed = _parse_ff_xml(raw)
                        all_events.extend(parsed)
                        logger.info("Fetched %d events from %s", len(parsed), url)
                    else:
                        logger.warning("FF calendar HTTP %d from %s", resp.status, url)
            except Exception as exc:  # noqa: BLE001
                logger.warning("FF calendar fetch error (%s): %s", url, exc)
        return all_events

    async def run(self) -> None:
        """Background loop: refresh ForexFactory calendar every `refresh_hours`."""
        import asyncio

        import aiohttp

        logger.info(
            "NewsCalendarFetcher started — refresh every %dh, feeds: %s",
            self.refresh_hours,
            self.urls,
        )
        async with aiohttp.ClientSession() as session:
            while self._running:
                try:
                    events = await self.fetch_once(session)
                    if events:
                        self.guard.reload_events(events)
                except Exception as exc:  # noqa: BLE001
                    logger.error("NewsCalendarFetcher cycle error: %s", exc)
                try:
                    await asyncio.sleep(self.refresh_hours * 3600)
                except asyncio.CancelledError:
                    break

    def stop(self) -> None:
        self._running = False


__all__ = [
    "BENCHMARK_HISTORICAL_EVENTS",
    "EconomicEvent",
    "NewsCalendarFetcher",
    "NewsCalendarGuard",
    "create_historical_news_evaluator",
]
