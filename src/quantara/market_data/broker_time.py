"""Broker server timezone handling for MetaTrader 5 (Vantage Markets).

MetaQuotes / Vantage Markets server time convention:
Vantage MT5 servers operate on New York time + 7 hours year-round (Eastern European Time with US DST alignment):
- Winter (Standard Time): UTC+2 (EET)
- Summer (Daylight Saving Time): UTC+3 (EEST)

US Daylight Saving Time transitions:
- Starts: Second Sunday in March at 02:00 US Eastern (clock shifts EST -> EDT, broker shifts UTC+2 -> UTC+3).
- Ends: First Sunday in November at 02:00 US Eastern (clock shifts EDT -> EST, broker shifts UTC+3 -> UTC+2).

Because MetaQuotes server time is strictly (New York local time + 7 hours),
any broker server timestamp can be converted unambiguously and bijectively to/from UTC
using the standard library `zoneinfo.ZoneInfo("America/New_York")`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

NY_TZ = ZoneInfo("America/New_York")


def get_broker_utc_offset(dt_utc: datetime) -> timedelta:
    """Return the UTC offset of Vantage MT5 server time at a given UTC moment.

    Returns:
        timedelta(hours=2) during US Standard Time (winter)
        timedelta(hours=3) during US Daylight Saving Time (summer)
    """
    dt_utc = dt_utc.replace(tzinfo=UTC) if dt_utc.tzinfo is None else dt_utc.astimezone(UTC)

    # Convert UTC to New York local time to check daylight saving status
    ny_dt = dt_utc.astimezone(NY_TZ)
    # If New York is in DST (EDT, UTC-4), broker is UTC+3 (+7 hours from NY)
    # If New York is in Standard Time (EST, UTC-5), broker is UTC+2 (+7 hours from NY)
    is_dst = bool(ny_dt.dst())
    return timedelta(hours=3) if is_dst else timedelta(hours=2)


def broker_time_to_utc(broker_timestamp: int | float | datetime) -> datetime:
    """Convert an MT5 broker server timestamp (or datetime) to true UTC datetime.

    MT5 timestamps are epoch seconds representing broker local time
    YYYY-MM-DD HH:MM:SS as if it were UTC. Since broker local time is
    (New York local time + 7 hours), we resolve the exact New York moment
    and return the corresponding UTC datetime.

    Args:
        broker_timestamp: Epoch seconds (or datetime) from MT5 broker.

    Returns:
        Timezone-aware datetime in UTC.
    """
    if isinstance(broker_timestamp, (int, float)):
        # Treat raw epoch as naive broker local time
        naive_broker_dt = datetime.fromtimestamp(broker_timestamp, tz=UTC).replace(tzinfo=None)
    elif isinstance(broker_timestamp, datetime):
        if broker_timestamp.tzinfo is not None:
            # If accidentally labeled UTC or other, extract wall-clock naive time
            naive_broker_dt = broker_timestamp.replace(tzinfo=None)
        else:
            naive_broker_dt = broker_timestamp
    else:
        raise TypeError(f"Unsupported broker timestamp type: {type(broker_timestamp)}")

    # Broker time is (New York time + 7 hours).
    # Therefore, New York time = Broker time - 7 hours.
    naive_ny_dt = naive_broker_dt - timedelta(hours=7)

    # Localize to America/New_York, resolving any ambiguous/fold DST moments
    ny_dt = naive_ny_dt.replace(tzinfo=NY_TZ)

    # Convert to UTC
    return ny_dt.astimezone(UTC)


def utc_to_broker_epoch(utc_dt: datetime) -> int:
    """Convert a UTC datetime to MT5 broker server epoch timestamp (seconds).

    Args:
        utc_dt: Timezone-aware UTC datetime.

    Returns:
        Integer epoch seconds as expected in MT5 rates/ticks.
    """
    utc_dt = utc_dt.replace(tzinfo=UTC) if utc_dt.tzinfo is None else utc_dt.astimezone(UTC)

    ny_dt = utc_dt.astimezone(NY_TZ)
    broker_naive = (ny_dt + timedelta(hours=7)).replace(tzinfo=None)
    return int(broker_naive.replace(tzinfo=UTC).timestamp())
