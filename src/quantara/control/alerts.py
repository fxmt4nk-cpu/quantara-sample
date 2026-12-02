"""Status Bot operational alerting with deduplication and rate limiting (Phase 7 M3)."""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from datetime import UTC, datetime

from quantara.control.transport import MockTelegramTransport, TelegramTransportProtocol
from quantara.control.types import AlertSeverity, TelegramAlert

__all__ = [
    "TelegramStatusBotConfig",
    "TelegramStatusBot",
]

logger = logging.getLogger(__name__)


class TelegramStatusBotConfig:
    """Configuration for operational Telegram Status Bot."""

    def __init__(
        self,
        status_channel_id: str = "-1001234567890",
        dedup_window_seconds: float = 60.0,
        max_alerts_per_minute: int = 30,
    ) -> None:
        self.status_channel_id = status_channel_id
        self.dedup_window_seconds = dedup_window_seconds
        self.max_alerts_per_minute = max_alerts_per_minute


class TelegramStatusBot:
    """Operational status and incident alerting bot (read-only broadcast)."""

    def __init__(
        self,
        transport: TelegramTransportProtocol | None = None,
        config: TelegramStatusBotConfig | None = None,
    ) -> None:
        self.transport = transport or MockTelegramTransport()
        self.config = config or TelegramStatusBotConfig()
        self._sent_alert_hashes: dict[str, float] = {}
        self._dispatch_timestamps: deque[float] = deque()
        self._lock = asyncio.Lock()

    def _format_alert_text(self, alert: TelegramAlert) -> str:
        """Format operational alert with deterministic structure and severity markers."""
        severity_marker = {
            AlertSeverity.INFO: "ℹ️ [INFO]",
            AlertSeverity.WARNING: "⚠️ [WARNING]",
            AlertSeverity.CRITICAL: "🚨 [CRITICAL]",
            AlertSeverity.EMERGENCY: "🛑 [EMERGENCY HALT]",
        }.get(alert.severity, "[ALERT]")

        lines = [
            f"<b>{severity_marker} {alert.title}</b>",
            "",
            alert.message,
            "",
            f"<i>Time: {alert.timestamp.strftime('%Y-%m-%d %H:%M:%S UTC')}</i>",
        ]
        if alert.metadata:
            lines.append("<b>Details:</b>")
            for k, v in alert.metadata.items():
                lines.append(f"• {k}: <code>{v}</code>")
        return "\n".join(lines)

    async def dispatch_alert(self, alert: TelegramAlert) -> bool:
        """Dispatch operational alert to Status Channel with deduplication & rate limiting."""
        now = datetime.now(UTC).timestamp()
        dedup_key = f"{alert.severity.value}:{alert.title}:{alert.message}"

        async with self._lock:
            # 1. Deduplication check
            last_sent = self._sent_alert_hashes.get(dedup_key)
            if last_sent is not None and (now - last_sent) < self.config.dedup_window_seconds:
                logger.debug("Deduplicating alert '%s' within window", alert.title)
                return False

            # 2. Rate limiting check (sliding window)
            one_min_ago = now - 60.0
            while self._dispatch_timestamps and self._dispatch_timestamps[0] < one_min_ago:
                self._dispatch_timestamps.popleft()

            if len(self._dispatch_timestamps) >= self.config.max_alerts_per_minute:
                logger.warning("Status bot rate limit exceeded; dropping non-critical alert")
                if alert.severity not in (AlertSeverity.CRITICAL, AlertSeverity.EMERGENCY):
                    return False

            # Record dispatch tracking
            self._sent_alert_hashes[dedup_key] = now
            self._dispatch_timestamps.append(now)

        formatted_text = self._format_alert_text(alert)
        try:
            await self.transport.send_message(
                chat_id=self.config.status_channel_id,
                text=formatted_text,
            )
            return True
        except Exception as err:
            logger.error("Failed to send alert via Telegram transport: %s", err)
            return False
