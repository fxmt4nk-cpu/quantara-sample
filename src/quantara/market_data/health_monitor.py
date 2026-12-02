"""Market data feed health, freshness tracking, and entry-pause monitoring."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from quantara.trading.weekend_flatten import is_crypto_24_7, is_weekend_flatten_window

logger = logging.getLogger("quantara.market_data.health_monitor")


class FeedStatus(StrEnum):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    MARKET_CLOSED = "MARKET_CLOSED"
    STALE = "STALE"
    DISCONNECTED = "DISCONNECTED"
    INITIALIZING = "INITIALIZING"


@dataclass
class SymbolFeedMetrics:
    symbol: str
    last_quote_time: datetime | None = None
    last_candle_time: datetime | None = None
    last_heartbeat_time: datetime | None = None
    timeframe_seconds: float = 900.0  # M15 default
    tick_age_s: float = 0.0
    newest_bar_age_s: float = 0.0
    latency_ms: float = 0.0
    freshness_seconds: float = 0.0
    status: FeedStatus = FeedStatus.INITIALIZING
    previous_status: FeedStatus | None = None


class DataFeedHealthMonitor:
    """Monitors live market data feed freshness and latency.
    
    Truthful Health Invariant (Phase 0):
    - per symbol: tracks tick_age_s AND newest_bar_age_s vs timeframe.
    - Status is DEGRADED when the market is open and the newest closed bar is older than 2x timeframe,
      or ticks are older than max_quote_stale_seconds.
    - Status is MARKET_CLOSED during weekend flatten windows for non-crypto symbols.
    - Emits rate-limited transition alerts (Discord/Telegram) on entering DEGRADED and on RECOVERY.
    """

    def __init__(
        self,
        max_quote_stale_seconds: float = 300.0,  # 5 minutes
        max_candle_stale_seconds: float = 1800.0,  # 2x M15 = 30 minutes
        alert_cooldown_seconds: float = 900.0,  # 15 minutes
    ) -> None:
        self.max_quote_stale_seconds = max_quote_stale_seconds
        self.max_candle_stale_seconds = max_candle_stale_seconds
        self.alert_cooldown_seconds = alert_cooldown_seconds

        self._symbol_metrics: dict[str, SymbolFeedMetrics] = {}
        self._last_alert_times: dict[str, datetime] = {}
        self._global_heartbeat: datetime | None = None

    def record_quote(
        self,
        symbol: str,
        timestamp: datetime | None = None,
        latency_ms: float = 0.0,
    ) -> None:
        """Record arrival of a new tick quote (in UTC)."""
        now = datetime.now(UTC)
        ts = timestamp or now
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)

        m = self._symbol_metrics.setdefault(symbol, SymbolFeedMetrics(symbol=symbol))
        m.last_quote_time = ts
        m.latency_ms = latency_ms
        m.tick_age_s = max(0.0, (now - ts).total_seconds())

    def record_candle(
        self,
        symbol: str,
        availability_time: datetime | None = None,
        timeframe_seconds: float = 900.0,
    ) -> None:
        """Record arrival of a completed closed bar (in UTC)."""
        now = datetime.now(UTC)
        ts = availability_time or now
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)

        m = self._symbol_metrics.setdefault(symbol, SymbolFeedMetrics(symbol=symbol))
        m.last_candle_time = ts
        m.timeframe_seconds = timeframe_seconds
        m.newest_bar_age_s = max(0.0, (now - ts).total_seconds())

    def record_heartbeat(self, symbol: str | None = None) -> None:
        """Record bridge or transport heartbeat."""
        now = datetime.now(UTC)
        self._global_heartbeat = now
        if symbol:
            m = self._symbol_metrics.setdefault(symbol, SymbolFeedMetrics(symbol=symbol))
            m.last_heartbeat_time = now

    def evaluate_symbol(self, symbol: str, now: datetime | None = None) -> SymbolFeedMetrics:
        """Evaluate freshness status for a given symbol."""
        current_time = now or datetime.now(UTC)
        if current_time.tzinfo is None:
            current_time = current_time.replace(tzinfo=UTC)

        m = self._symbol_metrics.setdefault(symbol, SymbolFeedMetrics(symbol=symbol))
        prev_status = m.status

        # 1. Market Calendar Check
        market_open = not is_weekend_flatten_window(current_time) or is_crypto_24_7(symbol)
        if not market_open:
            m.previous_status = prev_status
            m.status = FeedStatus.MARKET_CLOSED
            m.freshness_seconds = 0.0
            return m

        # 2. Check if feeds were ever recorded
        if not m.last_quote_time and not m.last_candle_time:
            m.previous_status = prev_status
            m.status = FeedStatus.DISCONNECTED
            m.freshness_seconds = 999999.0
            m.tick_age_s = 999999.0
            m.newest_bar_age_s = 999999.0
            return m

        tick_age = (current_time - m.last_quote_time).total_seconds() if m.last_quote_time else 999999.0
        bar_age = (current_time - m.last_candle_time).total_seconds() if m.last_candle_time else 999999.0

        m.tick_age_s = max(0.0, tick_age)
        m.newest_bar_age_s = max(0.0, bar_age)
        m.freshness_seconds = max(m.tick_age_s, m.newest_bar_age_s)

        # 3. Degraded Condition: open market and newest closed bar is older than 2x timeframe,
        # or ticks are older than max_quote_stale_seconds
        bar_threshold = 2.0 * m.timeframe_seconds
        if m.newest_bar_age_s > bar_threshold or m.tick_age_s > self.max_quote_stale_seconds:
            new_status = FeedStatus.DEGRADED
        else:
            new_status = FeedStatus.HEALTHY

        m.previous_status = prev_status
        m.status = new_status
        return m

    def should_pause_entries(
        self,
        symbol: str,
        data_mode: str = "LIVE_FEED",
        now: datetime | None = None,
    ) -> tuple[bool, str]:
        """Determine whether new order entries should be paused."""
        if data_mode.upper() != "LIVE_FEED":
            return False, f"Mode is {data_mode} (live feed staleness pause bypassed)"

        m = self.evaluate_symbol(symbol, now)
        if m.status == FeedStatus.MARKET_CLOSED:
            return True, f"Market is closed for {symbol} (Weekend Flatten Window)"
        if m.status in (FeedStatus.DEGRADED, FeedStatus.STALE, FeedStatus.DISCONNECTED):
            reason = (
                f"Market data feed for {symbol} is {m.status.value}: "
                f"tick_age={m.tick_age_s:.1f}s, newest_bar_age={m.newest_bar_age_s:.1f}s "
                f"(threshold: {2.0 * m.timeframe_seconds:.1f}s)"
            )
            return True, reason

        return False, f"Feed is {m.status.value} (tick_age: {m.tick_age_s:.1f}s, bar_age: {m.newest_bar_age_s:.1f}s)"

    def check_and_alert_transition(
        self,
        symbol: str,
        transport: Any | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Check for state transition to/from DEGRADED and emit rate-limited alert."""
        current_time = now or datetime.now(UTC)
        m = self.evaluate_symbol(symbol, current_time)

        # Only alert on actual status transition
        if m.previous_status == m.status or m.previous_status is None:
            return False

        # Check alert cooldown for degradation alerts
        last_alert = self._last_alert_times.get(symbol)

        if m.status == FeedStatus.DEGRADED and m.previous_status in (FeedStatus.HEALTHY, FeedStatus.INITIALIZING):
            if last_alert and (current_time - last_alert).total_seconds() < self.alert_cooldown_seconds:
                return False
            self._last_alert_times[symbol] = current_time
            msg = (
                f"🚨 **[FEED DEGRADED]** `{symbol}` market data feed degraded.\n"
                f"• Tick Age: `{m.tick_age_s:.1f}s`\n"
                f"• Newest Bar Age: `{m.newest_bar_age_s:.1f}s` (Limit: `{2.0 * m.timeframe_seconds:.0f}s`)\n"
                f"• Action: **Entries paused (Fail-Closed)**\n"
                f"• Timestamp: `{current_time.isoformat()}`"
            )
            logger.warning("[FEED STATUS TRANSITION] %s -> DEGRADED", symbol)
            self._dispatch_alert(msg, transport)
            return True

        if m.status == FeedStatus.HEALTHY and m.previous_status == FeedStatus.DEGRADED:
            # Recovery alerts always fire on state transition from DEGRADED -> HEALTHY
            self._last_alert_times[symbol] = current_time
            msg = (
                f"✅ **[FEED RECOVERED]** `{symbol}` market data feed has recovered to HEALTHY.\n"
                f"• Tick Age: `{m.tick_age_s:.1f}s`\n"
                f"• Newest Bar Age: `{m.newest_bar_age_s:.1f}s`\n"
                f"• Timestamp: `{current_time.isoformat()}`"
            )
            logger.info("[FEED STATUS TRANSITION] %s -> HEALTHY (RECOVERED)", symbol)
            self._dispatch_alert(msg, transport)
            return True

        return False

    def emit_alert_if_needed(
        self,
        symbol: str,
        reason: str,
        discord_transport: Any | None = None,
    ) -> bool:
        """Send rate-limited feed alert."""
        now = datetime.now(UTC)
        last_alert = self._last_alert_times.get(symbol)
        if last_alert and (now - last_alert).total_seconds() < self.alert_cooldown_seconds:
            return False

        self._last_alert_times[symbol] = now
        logger.warning("🚨 [FEED STALENESS ALERT] %s: %s", symbol, reason)
        msg = (
            f"⚠️ **[DATA FEED STALENESS ALERT]**\n"
            f"Symbol: `{symbol}`\n"
            f"Status: **ENTRIES PAUSED (Fail-Closed)**\n"
            f"Reason: {reason}\n"
            f"Timestamp: `{now.isoformat()}`"
        )
        self._dispatch_alert(msg, discord_transport)
        return True

    def _dispatch_alert(self, content: str, transport: Any | None) -> None:
        """Dispatch alert to Discord or Telegram transport if available."""
        if transport and hasattr(transport, "send_message"):
            try:
                transport.send_message(channel_type="alerts", content=content)
            except Exception as exc:
                logger.debug("Failed to dispatch alert to transport: %s", exc)
