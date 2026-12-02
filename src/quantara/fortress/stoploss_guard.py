"""StoplossGuard protection mechanism for FORTRESS risk firewall (ADR-18 / Milestone M3).

Monitors consecutive stop-outs per instrument. When consecutive losses breach
the threshold within a rolling window, triggers a mandatory cooldown period
to prevent revenge trading, chop churn, and cascading drawdowns.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID


def _normalize_id(instrument_id: str | UUID) -> str:
    return str(instrument_id).strip().upper()


@dataclass
class InstrumentLossTracker:
    """Tracks loss timestamps and cooldown state for a single instrument."""

    consecutive_losses: int = 0
    loss_timestamps: list[datetime] = field(default_factory=list)
    cooldown_until: datetime | None = None


class StoplossGuard:
    """Consecutive loss protection firewall ported from institutional risk handlers."""

    def __init__(
        self,
        max_consecutive_losses: int = 3,
        window_seconds: int = 7200,  # 120 minutes
        cooldown_seconds: int = 14400,  # 240 minutes (4 hours)
    ) -> None:
        if max_consecutive_losses < 1:
            raise ValueError("max_consecutive_losses must be at least 1")
        if window_seconds < 1:
            raise ValueError("window_seconds must be positive")
        if cooldown_seconds < 1:
            raise ValueError("cooldown_seconds must be positive")

        self.max_consecutive_losses = max_consecutive_losses
        self.window = timedelta(seconds=window_seconds)
        self.cooldown = timedelta(seconds=cooldown_seconds)
        self._trackers: dict[str, InstrumentLossTracker] = {}

    def _get_tracker(self, key: str) -> InstrumentLossTracker:
        if key not in self._trackers:
            self._trackers[key] = InstrumentLossTracker()
        return self._trackers[key]

    def record_loss(
        self,
        instrument_id: str | UUID,
        timestamp: datetime | None = None,
    ) -> bool:
        """Record a stop-out / loss for an instrument.

        Returns True if cooldown is activated.
        """
        key = _normalize_id(instrument_id)
        tracker = self._get_tracker(key)
        ts = timestamp or datetime.now(UTC)

        # Evict timestamps outside rolling window
        cutoff = ts - self.window
        tracker.loss_timestamps = [t for t in tracker.loss_timestamps if t >= cutoff]
        tracker.loss_timestamps.append(ts)
        tracker.consecutive_losses += 1

        # Check threshold
        if len(tracker.loss_timestamps) >= self.max_consecutive_losses:
            tracker.cooldown_until = ts + self.cooldown
            return True
        return False

    def record_win(self, instrument_id: str | UUID) -> None:
        """Record a winning trade or profitable exit, resetting consecutive streak."""
        key = _normalize_id(instrument_id)
        if key in self._trackers:
            self._trackers[key].consecutive_losses = 0
            self._trackers[key].loss_timestamps.clear()

    def is_locked(
        self,
        instrument_id: str | UUID,
        now: datetime | None = None,
    ) -> tuple[bool, datetime | None]:
        """Check if trading on this instrument is locked out due to StoplossGuard cooldown."""
        key = _normalize_id(instrument_id)
        tracker = self._trackers.get(key)
        if tracker is None or tracker.cooldown_until is None:
            return False, None

        current_time = now or datetime.now(UTC)
        if current_time < tracker.cooldown_until:
            return True, tracker.cooldown_until

        # Cooldown expired: auto-reset cooldown
        tracker.cooldown_until = None
        tracker.consecutive_losses = 0
        tracker.loss_timestamps.clear()
        return False, None

    def clear_cooldown(self, instrument_id: str | UUID) -> None:
        """Manually clear cooldown for an instrument."""
        key = _normalize_id(instrument_id)
        if key in self._trackers:
            self._trackers[key].cooldown_until = None
            self._trackers[key].consecutive_losses = 0
            self._trackers[key].loss_timestamps.clear()

    def reset_all(self) -> None:
        """Reset all instrument trackers."""
        self._trackers.clear()

    def get_status(self) -> dict[str, dict[str, Any]]:
        """Return diagnostic view of all tracked instruments."""
        now = datetime.now(UTC)
        status = {}
        for k, tr in self._trackers.items():
            is_locked = tr.cooldown_until is not None and now < tr.cooldown_until
            status[k] = {
                "consecutive_losses": tr.consecutive_losses,
                "recent_losses_in_window": len(tr.loss_timestamps),
                "is_locked": is_locked,
                "cooldown_until": tr.cooldown_until.isoformat() if tr.cooldown_until else None,
            }
        return status
