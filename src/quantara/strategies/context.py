"""Deterministic session and historical macroeconomic event evaluators (Phase 6, Stage 1).

Decoupled from live NewsGuard: operates strictly offline over historical,
point-in-time news records and UTC session schedules.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

from quantara.strategies.spec import ContextFilterSpec, NewsFilterSpec, SessionFilterSpec

__all__ = [
    "BENCHMARK_HISTORICAL_EVENTS",
    "HistoricalNewsEvent",
    "HistoricalNewsEvaluator",
    "SessionEvaluator",
    "create_historical_news_evaluator",
    "evaluate_bar_context",
    "is_in_local_market_session",
    "validate_theme_and_session_for_instrument",
]

# Standard session definitions (UTC and local market bounds)
_STANDARD_SESSIONS: dict[str, tuple[time, time]] = {
    "ASIAN": (time(0, 0), time(8, 0)),
    "ASIAN_SESSION": (time(0, 0), time(8, 0)),
    "TOKYO": (time(0, 0), time(8, 0)),
    "LONDON_OPEN": (time(7, 0), time(10, 0)),
    "LONDON": (time(8, 0), time(16, 30)),
    "NY_OPEN": (time(12, 30), time(15, 30)),
    "NEW_YORK_OPEN": (time(12, 30), time(15, 30)),
    "NEW_YORK": (time(13, 0), time(21, 0)),
    "NY": (time(13, 0), time(21, 0)),
    "KILL_ZONE": (time(7, 0), time(10, 0)),
    "LONDON_KILL_ZONE": (time(7, 0), time(10, 0)),
    "NY_KILL_ZONE": (time(12, 0), time(15, 0)),
    "GLOBAL_24_7": (time(0, 0), time(23, 59, 59)),
    "ALL": (time(0, 0), time(23, 59, 59)),
}

_SESSION_TIMEZONES: dict[str, str] = {
    "LONDON_OPEN": "Europe/London",
    "LONDON": "Europe/London",
    "LONDON_KILL_ZONE": "Europe/London",
    "NY_OPEN": "America/New_York",
    "NEW_YORK_OPEN": "America/New_York",
    "NEW_YORK": "America/New_York",
    "NY": "America/New_York",
    "NY_KILL_ZONE": "America/New_York",
    "ASIAN": "Asia/Tokyo",
    "ASIAN_SESSION": "Asia/Tokyo",
    "TOKYO": "Asia/Tokyo",
}

_LOCAL_SESSION_WINDOWS: dict[str, tuple[time, time, str]] = {
    "LONDON_OPEN": (time(8, 0), time(11, 0), "Europe/London"),
    "LONDON": (time(8, 0), time(16, 30), "Europe/London"),
    "LONDON_KILL_ZONE": (time(7, 0), time(10, 0), "Europe/London"),
    "NY_OPEN": (time(8, 0), time(11, 0), "America/New_York"),
    "NEW_YORK_OPEN": (time(8, 0), time(11, 0), "America/New_York"),
    "NEW_YORK": (time(8, 0), time(17, 0), "America/New_York"),
    "NY": (time(8, 0), time(17, 0), "America/New_York"),
    "NY_KILL_ZONE": (time(7, 0), time(10, 0), "America/New_York"),
    "ASIAN": (time(9, 0), time(17, 0), "Asia/Tokyo"),
    "ASIAN_SESSION": (time(9, 0), time(17, 0), "Asia/Tokyo"),
    "TOKYO": (time(9, 0), time(17, 0), "Asia/Tokyo"),
}


def is_in_local_market_session(
    dt_utc: datetime,
    session_name: str,
    tz_name: str | None = None,
    start_local: time | None = None,
    end_local: time | None = None,
) -> bool:
    """Check if UTC timestamp falls within local market hours, automatically handling summer/winter DST."""
    from zoneinfo import ZoneInfo
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=UTC)

    sess_u = session_name.upper().strip()
    if sess_u in ("GLOBAL_24_7", "ALL"):
        return True

    if tz_name is None and sess_u in _LOCAL_SESSION_WINDOWS:
        s_loc, e_loc, tz = _LOCAL_SESSION_WINDOWS[sess_u]
        start_local = start_local or s_loc
        end_local = end_local or e_loc
        tz_name = tz
    elif tz_name is None:
        tz_name = "UTC"
        start_local = start_local or time(0, 0)
        end_local = end_local or time(23, 59, 59)

    local_dt = dt_utc.astimezone(ZoneInfo(tz_name))
    local_time = local_dt.time()
    return start_local <= local_time <= end_local


def validate_theme_and_session_for_instrument(
    theme: str,
    session: str,
    symbol: str,
) -> tuple[bool, str | None]:
    """Validate that theme and session combination is institutional and sound for instrument."""
    sym_u = symbol.upper()
    theme_u = theme.upper()
    sess_u = session.upper()
    is_crypto = "BTC" in sym_u or "ETH" in sym_u

    if is_crypto and ("LONDON" in theme_u and "LONDON" in sess_u):
        return (
            False,
            f"Invalid session/theme for crypto {symbol}: Crypto trades 24/7 and should not be constrained to 'london_open'."
        )
    return True, None


@dataclass(frozen=True, slots=True)
class HistoricalNewsEvent:
    """Historical macroeconomic or news event contract."""

    event_id: str
    currency: str
    impact_level: str  # "HIGH", "MEDIUM", "LOW"
    scheduled_time: datetime
    release_time: datetime
    known_at: datetime
    actual_val: Decimal | str | None
    forecast_val: Decimal | str | None
    previous_val: Decimal | str | None
    revision_id: str
    dataset_manifest_hash: str

    def __post_init__(self) -> None:
        if self.scheduled_time.tzinfo is None or self.scheduled_time.utcoffset() is None:
            raise ValueError("scheduled_time must be timezone-aware UTC")
        if self.release_time.tzinfo is None or self.release_time.utcoffset() is None:
            raise ValueError("release_time must be timezone-aware UTC")
        if self.known_at.tzinfo is None or self.known_at.utcoffset() is None:
            raise ValueError("known_at must be timezone-aware UTC")
        if not self.dataset_manifest_hash.strip():
            raise ValueError("dataset_manifest_hash cannot be empty")


class SessionEvaluator:
    """Evaluates whether timestamp falls within allowed trading sessions."""

    @staticmethod
    def _parse_window(window_str: str) -> tuple[time, time]:
        start_str, end_str = window_str.strip().split("-", 1)
        sh, sm = map(int, start_str.split(":"))
        eh, em = map(int, end_str.split(":"))
        return time(sh, sm), time(eh, em)

    @classmethod
    def is_in_session(
        cls,
        dt_utc: datetime,
        spec: SessionFilterSpec | None,
    ) -> bool:
        if spec is None:
            return True
        if not spec.allowed_sessions and not spec.custom_windows_utc:
            return True
        if (
            "ALL" in spec.allowed_sessions or "GLOBAL_24_7" in spec.allowed_sessions
        ) and not spec.custom_windows_utc:
            return True

        # Ensure datetime is timezone-aware UTC
        if dt_utc.tzinfo is None:
            dt_utc = dt_utc.replace(tzinfo=UTC)

        bar_time = dt_utc.time()

        # Check named sessions
        for sess_name in spec.allowed_sessions:
            upper_name = sess_name.upper().strip()
            if upper_name in ("ALL", "GLOBAL_24_7"):
                return True

            # Check local exchange timezone window
            if upper_name in _LOCAL_SESSION_WINDOWS:
                loc_start, loc_end, tz_str = _LOCAL_SESSION_WINDOWS[upper_name]
                try:
                    from zoneinfo import ZoneInfo
                    local_dt = dt_utc.astimezone(ZoneInfo(tz_str))
                    if loc_start <= local_dt.time() <= loc_end:
                        return True
                except Exception:
                    pass

            if upper_name in _STANDARD_SESSIONS:
                start_t, end_t = _STANDARD_SESSIONS[upper_name]
                if start_t <= bar_time <= end_t:
                    return True

        # Check custom windows
        for win in spec.custom_windows_utc:
            start_t, end_t = cls._parse_window(win)
            if start_t <= bar_time <= end_t:
                return True

        return False

    @classmethod
    def is_session_close(
        cls,
        dt_utc: datetime,
        spec: SessionFilterSpec | None,
        bar_duration_seconds: int = 3600,
    ) -> bool:
        """Return True if bar is the final bar before session closure."""
        if spec is None or not spec.exit_on_session_close:
            return False

        # Next bar time
        from datetime import timedelta

        next_dt = dt_utc + timedelta(seconds=bar_duration_seconds)
        currently_in = cls.is_in_session(dt_utc, spec)
        next_in = cls.is_in_session(next_dt, spec)
        return currently_in and not next_in


class HistoricalNewsEvaluator:
    """Evaluates whether a bar close falls inside an active news blackout."""

    def __init__(
        self,
        events: Sequence[Any] = (),
        enforce_all: bool = False,
    ) -> None:
        converted: list[HistoricalNewsEvent] = []
        for e in events:
            if isinstance(e, HistoricalNewsEvent):
                converted.append(e)
            elif hasattr(e, "event_time") and hasattr(e, "impact"):
                # Duck-typed conversion from EconomicEvent
                ev_time = (
                    e.event_time
                    if getattr(e.event_time, "tzinfo", None)
                    else e.event_time.replace(tzinfo=UTC)
                )
                known = getattr(e, "known_at", ev_time - timedelta(days=7))
                converted.append(
                    HistoricalNewsEvent(
                        event_id=getattr(e, "event_id", str(uuid4())),
                        currency=getattr(e, "currency", "USD"),
                        impact_level=getattr(e, "impact", "HIGH"),
                        scheduled_time=ev_time,
                        release_time=ev_time,
                        known_at=known,
                        actual_val=None,
                        forecast_val=getattr(e, "forecast", None),
                        previous_val=getattr(e, "previous", None),
                        revision_id="rev_0",
                        dataset_manifest_hash="news_guard_v1",
                    )
                )
        self.events = tuple(converted)
        self.enforce_all = enforce_all

    def is_blackout(
        self,
        dt_utc: datetime,
        spec: NewsFilterSpec | None = None,
        instrument_currencies: tuple[str, ...] = (),
    ) -> bool:
        if not self.events:
            return False
        if spec is None and not self.enforce_all:
            return False

        pre_mins = spec.blackout_pre_event_minutes if spec else 15
        post_mins = spec.blackout_post_event_minutes if spec else 15
        pre_delta = timedelta(minutes=pre_mins)
        post_delta = timedelta(minutes=post_mins)

        filter_currencies = (
            set(spec.currencies) if (spec and spec.currencies) else set(instrument_currencies)
        )
        impact_levels = set(spec.impact_levels) if spec else {"HIGH"}

        for event in self.events:
            # Causality check: event must be known at or before bar time
            if event.known_at > dt_utc:
                continue

            if filter_currencies and event.currency.upper() not in filter_currencies:
                continue

            if event.impact_level.upper() not in impact_levels:
                continue

            start_blackout = event.scheduled_time - pre_delta
            end_blackout = event.release_time + post_delta

            if start_blackout <= dt_utc <= end_blackout:
                return True

        return False


def evaluate_bar_context(
    dt_utc: datetime,
    context: ContextFilterSpec | None,
    news_evaluator: HistoricalNewsEvaluator | None = None,
    instrument_currencies: tuple[str, ...] = (),
) -> bool:
    """Returns True if trading is permitted at dt_utc under context filters."""
    # 1. Session filter
    if (
        context is not None
        and context.session is not None
        and not SessionEvaluator.is_in_session(dt_utc, context.session)
    ):
        return False

    # 2. News filter
    if news_evaluator is not None:
        news_spec = context.news if context is not None else None
        if (
            news_spec is not None or getattr(news_evaluator, "enforce_all", False)
        ) and news_evaluator.is_blackout(dt_utc, news_spec, instrument_currencies):
            return False

    return True


BENCHMARK_HISTORICAL_EVENTS: tuple[HistoricalNewsEvent, ...] = (
    HistoricalNewsEvent(
        event_id="us_nfp_2026_01",
        currency="USD",
        impact_level="HIGH",
        scheduled_time=datetime(2026, 1, 9, 13, 30, tzinfo=UTC),
        release_time=datetime(2026, 1, 9, 13, 30, tzinfo=UTC),
        known_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
        actual_val=None,
        forecast_val="180K",
        previous_val="215K",
        revision_id="rev_0",
        dataset_manifest_hash="benchmark_v1",
    ),
    HistoricalNewsEvent(
        event_id="us_cpi_2026_01",
        currency="USD",
        impact_level="HIGH",
        scheduled_time=datetime(2026, 1, 14, 13, 30, tzinfo=UTC),
        release_time=datetime(2026, 1, 14, 13, 30, tzinfo=UTC),
        known_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
        actual_val=None,
        forecast_val="0.3%",
        previous_val="0.3%",
        revision_id="rev_0",
        dataset_manifest_hash="benchmark_v1",
    ),
    HistoricalNewsEvent(
        event_id="fomc_rate_2026_01",
        currency="USD",
        impact_level="HIGH",
        scheduled_time=datetime(2026, 1, 28, 19, 0, tzinfo=UTC),
        release_time=datetime(2026, 1, 28, 19, 0, tzinfo=UTC),
        known_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
        actual_val=None,
        forecast_val="4.50%",
        previous_val="4.50%",
        revision_id="rev_0",
        dataset_manifest_hash="benchmark_v1",
    ),
    HistoricalNewsEvent(
        event_id="ecb_rate_2026_01",
        currency="EUR",
        impact_level="HIGH",
        scheduled_time=datetime(2026, 1, 29, 13, 15, tzinfo=UTC),
        release_time=datetime(2026, 1, 29, 13, 15, tzinfo=UTC),
        known_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
        actual_val=None,
        forecast_val="3.00%",
        previous_val="3.25%",
        revision_id="rev_0",
        dataset_manifest_hash="benchmark_v1",
    ),
    HistoricalNewsEvent(
        event_id="boj_rate_2026_01",
        currency="JPY",
        impact_level="HIGH",
        scheduled_time=datetime(2026, 1, 23, 3, 30, tzinfo=UTC),
        release_time=datetime(2026, 1, 23, 3, 30, tzinfo=UTC),
        known_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
        actual_val=None,
        forecast_val="0.50%",
        previous_val="0.25%",
        revision_id="rev_0",
        dataset_manifest_hash="benchmark_v1",
    ),
)


def create_historical_news_evaluator(
    events: Sequence[Any] | None = None,
    enforce_all: bool = True,
) -> HistoricalNewsEvaluator:
    """Create a HistoricalNewsEvaluator populated with economic events for backtesting."""
    evs = list(events) if events is not None else list(BENCHMARK_HISTORICAL_EVENTS)
    return HistoricalNewsEvaluator(events=evs, enforce_all=enforce_all)
