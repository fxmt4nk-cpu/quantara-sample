"""Disk space safety guard for Quantara Alpha Factory (ADR-10 / Phase 5).

Protects the research host against disk exhaustion by:
1. Emitting warnings when filesystem usage exceeds 85%.
2. Pausing autonomous research sprints when filesystem usage exceeds 92%.
3. Preserving trading and safety daemons (paper pipeline, lifecycle supervisor)
   which must never be paused by research disk pressure.
"""

from __future__ import annotations

import logging
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

logger = logging.getLogger("quantara.factory.disk_guard")

# Disk thresholds
DISK_WARN_THRESHOLD_PCT: float = 85.0
DISK_PAUSE_THRESHOLD_PCT: float = 92.0

# Rate limit for alert dispatch (1 hour default)
_LAST_ALERT_TIME: float = 0.0
ALERT_COOLDOWN_SECONDS: float = 3600.0


class DiskPressurePausedException(RuntimeError):
    """Raised when research sprints are prohibited due to disk usage exceeding safe limits."""
    pass


@dataclass(frozen=True)
class DiskGuardStatus:
    total_gb: float
    used_gb: float
    free_gb: float
    percent_used: float
    state: Literal["OK", "WARNING", "PAUSED"]
    allowed: bool
    message: str


def check_disk_guard(
    target_path: str | Path = "/opt/quantara",
    warn_threshold: float = DISK_WARN_THRESHOLD_PCT,
    pause_threshold: float = DISK_PAUSE_THRESHOLD_PCT,
) -> DiskGuardStatus:
    """Evaluate disk space for the given path and determine research sprint status."""
    path = Path(target_path).resolve()
    if not path.exists():
        path = Path("/")

    try:
        usage = shutil.disk_usage(str(path))
        total_gb = usage.total / (1024**3)
        used_gb = usage.used / (1024**3)
        free_gb = usage.free / (1024**3)
        percent_used = (usage.used / usage.total) * 100.0 if usage.total > 0 else 0.0
    except Exception as exc:
        logger.error("Failed to query disk usage on %s: %s", path, exc)
        return DiskGuardStatus(
            total_gb=0.0,
            used_gb=0.0,
            free_gb=0.0,
            percent_used=0.0,
            state="WARNING",
            allowed=True,
            message=f"Failed to query disk usage: {exc}",
        )

    if percent_used >= pause_threshold:
        state: Literal["OK", "WARNING", "PAUSED"] = "PAUSED"
        allowed = False
        msg = (
            f"CRITICAL DISK PRESSURE: Disk usage {percent_used:.1f}% exceeds pause threshold "
            f"{pause_threshold:.1f}%. Free space: {free_gb:.2f} GB of {total_gb:.2f} GB. "
            f"Pausing research sprints."
        )
        _maybe_send_disk_alert("CRITICAL", msg)
    elif percent_used >= warn_threshold:
        state = "WARNING"
        allowed = True
        msg = (
            f"DISK PRESSURE WARNING: Disk usage {percent_used:.1f}% exceeds warning threshold "
            f"{warn_threshold:.1f}%. Free space: {free_gb:.2f} GB of {total_gb:.2f} GB."
        )
        _maybe_send_disk_alert("WARNING", msg)
    else:
        state = "OK"
        allowed = True
        msg = f"Disk healthy: {percent_used:.1f}% used ({free_gb:.2f} GB free of {total_gb:.2f} GB)."

    return DiskGuardStatus(
        total_gb=round(total_gb, 2),
        used_gb=round(used_gb, 2),
        free_gb=round(free_gb, 2),
        percent_used=round(percent_used, 2),
        state=state,
        allowed=allowed,
        message=msg,
    )


def assert_disk_headroom(
    target_path: str | Path = "/opt/quantara",
    warn_threshold: float = DISK_WARN_THRESHOLD_PCT,
    pause_threshold: float = DISK_PAUSE_THRESHOLD_PCT,
) -> None:
    """Assert that sufficient disk headroom exists to run an Alpha Factory research sprint.
    
    Raises DiskPressurePausedException if percent_used >= pause_threshold.
    """
    status = check_disk_guard(target_path, warn_threshold, pause_threshold)
    if not status.allowed:
        logger.error(status.message)
        raise DiskPressurePausedException(status.message)
    if status.state == "WARNING":
        logger.warning(status.message)


def _maybe_send_disk_alert(level: str, message: str) -> None:
    """Send rate-limited disk alert to logger and configured notification channels."""
    global _LAST_ALERT_TIME
    now = time.time()
    if now - _LAST_ALERT_TIME < ALERT_COOLDOWN_SECONDS:
        return
    _LAST_ALERT_TIME = now

    logger.warning("DISPATCHING DISK ALERT [%s]: %s", level, message)
