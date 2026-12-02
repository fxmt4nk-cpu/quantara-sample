"""Trading session schedules and calendar evaluator (Phase 5, Milestone M3)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, time
from decimal import Decimal
from enum import StrEnum

__all__ = [
    "MarketSessionType",
    "SessionSchedule",
    "TradingSessionEvaluator",
    "should_close_for_weekend",
]


class MarketSessionType(StrEnum):
    CRYPTO_24_7 = "crypto_24_7"
    FOREX = "forex"
    EQUITY_US = "equity_us"


@dataclass(frozen=True, slots=True)
class SessionSchedule:
    """Trading schedule definitions for market assets."""

    session_type: MarketSessionType
    rollover_widening_multiplier: Decimal = Decimal("3.0")  # e.g. 17:00 NY spread spike
    weekend_trading_allowed: bool = False

    def is_market_open(self, dt: datetime) -> bool:
        """Evaluate if market is currently trading at timestamp `dt`."""
        dt_utc = dt.astimezone(UTC)
        weekday = dt_utc.weekday()  # Monday is 0, Sunday is 6

        if self.session_type == MarketSessionType.CRYPTO_24_7:
            return True

        if self.session_type == MarketSessionType.FOREX:
            # Forex closes Friday ~22:00 UTC (17:00 NY) and opens Sunday ~22:00 UTC (17:00 NY)
            # Friday after 22:00 UTC is closed
            if weekday == 4 and dt_utc.hour >= 22:
                return False
            # All day Saturday is closed
            if weekday == 5:
                return False
            # Sunday before 22:00 UTC is closed
            return not (weekday == 6 and dt_utc.hour < 22)

        if self.session_type == MarketSessionType.EQUITY_US:
            if weekday >= 5:
                return False
            # 14:30 to 21:00 UTC (9:30 AM to 4:00 PM Eastern approximate window)
            current_time = dt_utc.time()
            return time(14, 30) <= current_time < time(21, 0)

        return True

    def is_rollover_window(self, dt: datetime) -> bool:
        """Check if current timestamp is in daily settlement/rollover spread widening window."""
        if self.session_type != MarketSessionType.FOREX:
            return False
        dt_utc = dt.astimezone(UTC)
        # Daily FX rollover typically around 21:00 - 22:00 UTC (17:00 Eastern)
        in_21 = dt_utc.hour == 21 and dt_utc.minute >= 45
        in_22 = dt_utc.hour == 22 and dt_utc.minute <= 15
        return in_21 or in_22


class TradingSessionEvaluator:
    """Evaluates session availability and spread adjustments."""

    def __init__(self, schedule: SessionSchedule | None = None) -> None:
        self.schedule = schedule or SessionSchedule(MarketSessionType.CRYPTO_24_7)

    def can_execute(self, dt: datetime) -> bool:
        return self.schedule.is_market_open(dt)

    def spread_multiplier(self, dt: datetime) -> Decimal:
        if self.schedule.is_rollover_window(dt):
            return self.schedule.rollover_widening_multiplier
        return Decimal("1.0")


def should_close_for_weekend(
    dt: datetime,
    symbol: str,
    *,
    is_in_strong_profit: bool = False,
    stop_at_breakeven: bool = False,
) -> bool:
    """Hybrid A+B Weekend Policy:

    - Crypto (BTC/USD, ETH/USD): Trades 24/7. Never closed for weekend.
    - Forex & Gold: Market closes Friday 21:00 UTC.
      * Flat close executed at Friday 20:00 UTC (1 hour prior to close) by default (Option A).
      * EXCEPTION (Option B): Allowed to hold over the weekend ONLY if position is in strong profit
        AND stop loss has been ratcheted to Breakeven or better.
    """
    clean_sym = symbol.replace("/", "").replace("_", "").upper()
    if clean_sym in ("BTCUSD", "ETHUSD", "BTC", "ETH"):
        return False  # Crypto trades 24/7

    dt_utc = dt.astimezone(UTC)
    weekday = dt_utc.weekday()

    # Friday after 20:00 UTC (1h before market close)
    if weekday == 4 and dt_utc.hour >= 20:
        if is_in_strong_profit and stop_at_breakeven:
            return False
        return True

    # Saturday (all day) or Sunday before 21:00 UTC market open
    if weekday == 5 or (weekday == 6 and dt_utc.hour < 21):
        if is_in_strong_profit and stop_at_breakeven:
            return False
        return True

    return False

