"""Factory Heartbeat & Liveness State Tracker (Phase 1).

Maintains high-frequency heartbeat and liveness state for the Alpha Factory & Hermes Orchestrator.
Supports atomic file-backed state (default: data/factory_heartbeat.json) and provides
robust staleness detection and rolling 24-hour sprint rate accounting.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_HEARTBEAT_PATH = Path("data/factory_heartbeat.json")


def get_current_rss_bytes() -> int:
    """Return current process RSS memory in bytes."""
    try:
        import psutil
        return psutil.Process().memory_info().rss
    except Exception:
        return 0


def get_current_rss_mb() -> float:
    """Return current process RSS memory in megabytes."""
    return round(get_current_rss_bytes() / (1024.0 * 1024.0), 2)


class FactoryHeartbeat:
    """Manages Alpha Factory heartbeat, liveness, and rolling sprint counters."""

    def __init__(self, filepath: Path | str | None = None) -> None:
        if filepath is not None:
            self.filepath = Path(filepath)
        elif "FACTORY_HEARTBEAT_PATH" in os.environ:
            self.filepath = Path(os.environ["FACTORY_HEARTBEAT_PATH"])
        else:
            self.filepath = DEFAULT_HEARTBEAT_PATH

    def _ensure_dir(self) -> None:
        self.filepath.parent.mkdir(parents=True, exist_ok=True)

    def read_heartbeat(self) -> dict[str, Any]:
        """Safely read the current heartbeat state. Returns defaults if missing or corrupt."""
        if not self.filepath.exists():
            return {
                "status": "INITIALIZING",
                "last_sprint_started": None,
                "last_sprint_finished": None,
                "last_error": None,
                "sprints_24h": 0,
                "current_sprint_id": None,
                "current_symbol": None,
                "current_theme": None,
                "current_stage": None,
                "last_verdict": None,
                "last_strategy_id": None,
                "updated_at": None,
                "is_stale": True,
            }
        try:
            with open(self.filepath, encoding="utf-8") as f:
                data = json.load(f)
            data["is_stale"] = self.is_stale(data=data)
            return data
        except Exception as e:
            logger.warning("Failed reading factory heartbeat from %s: %s", self.filepath, e)
            return {
                "status": "CORRUPT",
                "last_sprint_started": None,
                "last_sprint_finished": None,
                "last_error": f"Read error: {e}",
                "sprints_24h": 0,
                "is_stale": True,
            }

    def _atomic_write(self, data: dict[str, Any]) -> None:
        """Atomically persist state to disk using tempfile replace."""
        self._ensure_dir()
        temp_fd, temp_path = tempfile.mkstemp(dir=self.filepath.parent, prefix="hb_", suffix=".tmp")
        try:
            with open(temp_fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            os.replace(temp_path, self.filepath)
        except Exception:
            if os.path.exists(temp_path):
                os.remove(temp_path)
            raise

    def sprint_started(
        self,
        sprint_id: int | str,
        symbol: str,
        timeframe: str,
        theme: str,
    ) -> dict[str, Any]:
        """Record the beginning of a research sprint."""
        now = datetime.now(UTC)
        current = self.read_heartbeat()
        sprints_24h, active_timestamps = self._recompute_sprints_24h(current, now)

        payload = {
            "status": "RUNNING",
            "last_sprint_started": now.isoformat(),
            "last_sprint_finished": current.get("last_sprint_finished"),
            "last_error": current.get("last_error"),
            "sprints_24h": sprints_24h,
            "recent_sprint_timestamps": active_timestamps,
            "current_sprint_id": sprint_id,
            "current_symbol": symbol,
            "current_timeframe": timeframe,
            "current_theme": theme,
            "current_stage": "STARTED",
            "last_verdict": current.get("last_verdict"),
            "last_strategy_id": current.get("last_strategy_id"),
            "rss_bytes": get_current_rss_bytes(),
            "rss_mb": get_current_rss_mb(),
            "updated_at": now.isoformat(),
        }
        self._atomic_write(payload)
        return payload

    def sprint_finished(
        self,
        sprint_id: int | str,
        symbol: str,
        verdict: str,
        strategy_id: str,
        error: str | None = None,
    ) -> dict[str, Any]:
        """Record the completion of a research sprint."""
        now = datetime.now(UTC)
        current = self.read_heartbeat()

        # Update sprint timestamps array for exact 24h count
        timestamps = current.get("recent_sprint_timestamps", [])
        timestamps.append(now.isoformat())
        cutoff = (now - timedelta(hours=24)).isoformat()
        recent_timestamps = [ts for ts in timestamps if ts >= cutoff]

        payload = {
            "status": "IDLE" if not error else "ERROR",
            "last_sprint_started": current.get("last_sprint_started"),
            "last_sprint_finished": now.isoformat(),
            "last_error": error,
            "sprints_24h": len(recent_timestamps),
            "recent_sprint_timestamps": recent_timestamps[-500:],  # cap to last 500
            "current_sprint_id": None,
            "current_symbol": symbol,
            "current_timeframe": current.get("current_timeframe"),
            "current_theme": current.get("current_theme"),
            "current_stage": "FINISHED",
            "last_verdict": verdict,
            "last_strategy_id": strategy_id,
            "rss_bytes": get_current_rss_bytes(),
            "rss_mb": get_current_rss_mb(),
            "updated_at": now.isoformat(),
        }
        self._atomic_write(payload)
        return payload

    def record_error(self, error: str, sprint_id: int | str | None = None) -> dict[str, Any]:
        """Record an unhandled exception or sprint timeout in heartbeat."""
        now = datetime.now(UTC)
        current = self.read_heartbeat()
        sprints_24h, active_timestamps = self._recompute_sprints_24h(current, now)
        payload = {
            "status": "ERROR",
            "last_sprint_started": current.get("last_sprint_started"),
            "last_sprint_finished": current.get("last_sprint_finished"),
            "last_error": error,
            "sprints_24h": sprints_24h,
            "recent_sprint_timestamps": active_timestamps,
            "current_sprint_id": sprint_id or current.get("current_sprint_id"),
            "current_symbol": current.get("current_symbol"),
            "current_timeframe": current.get("current_timeframe"),
            "current_theme": current.get("current_theme"),
            "current_stage": "ERROR",
            "last_verdict": current.get("last_verdict"),
            "last_strategy_id": current.get("last_strategy_id"),
            "rss_bytes": get_current_rss_bytes(),
            "rss_mb": get_current_rss_mb(),
            "updated_at": now.isoformat(),
        }
        self._atomic_write(payload)
        return payload

    def is_stale(self, max_age_seconds: float = 600.0, data: dict[str, Any] | None = None) -> bool:
        """Return True if last heartbeat update exceeds max_age_seconds (default 10 min)."""
        state = data if data is not None else self.read_heartbeat()
        updated_at_str = state.get("updated_at")
        if not updated_at_str:
            return True
        try:
            updated_at = datetime.fromisoformat(updated_at_str)
            age = (datetime.now(UTC) - updated_at).total_seconds()
            return age > max_age_seconds
        except Exception:
            return True

    def _recompute_sprints_24h(self, current: dict[str, Any], now: datetime) -> tuple[int, list[str]]:
        timestamps = list(current.get("recent_sprint_timestamps", []))
        cutoff = (now - timedelta(hours=24)).isoformat()
        active = [ts for ts in timestamps if ts >= cutoff]
        count = len(active)
        if count == 0 and current.get("last_sprint_finished"):
            last_fin = str(current["last_sprint_finished"])
            if last_fin >= cutoff:
                active = [last_fin]
                count = 1
        return count, active[-500:]
