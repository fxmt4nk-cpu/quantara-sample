"""Alpha Factory Reliability Watchdog, Alert Rate-Limiting, and Digest Management (Phase 8).

Prevents telemetry spam by enforcing:
1. Instant Discord/Telegram alerts ONLY for:
   - Candidate promotions (PROMOTED / OOS_VALIDATED)
   - Near-misses (>= 4 validation gates passed)
   - Critical system failures (SPRINT_TIMEOUT, SPRINT_ERROR, DATA_ERROR)
2. Hourly digest for routine rejected sprints.
3. Stale heartbeat and LLM failure rate watchdog with rate-limited alerts.
4. Exception stack-trace hashing and exponential backoff after consecutive errors.
"""

from __future__ import annotations

import hashlib
import logging
import time
import traceback
from dataclasses import dataclass
from datetime import UTC, datetime

from quantara.factory.heartbeat import FactoryHeartbeat

logger = logging.getLogger("quantara.factory.watchdog")


@dataclass
class SprintDigestEntry:
    sprint_id: int
    symbol: str
    timeframe: str
    theme: str
    verdict: str
    is_promoted: bool
    sharpe: float
    trades: int


class HourlyDigestBuffer:
    """Buffer sprint metrics and generate periodic summaries instead of spamming per sprint."""

    def __init__(self, interval_seconds: float = 3600.0, max_entries: int = 200) -> None:
        self.interval_seconds = interval_seconds
        self.max_entries = max_entries
        self.last_dispatched: float = time.time()
        self.entries: list[SprintDigestEntry] = []

    def record_sprint(
        self,
        sprint_id: int,
        symbol: str,
        timeframe: str,
        theme: str,
        verdict: str,
        is_promoted: bool,
        sharpe: float = 0.0,
        trades: int = 0,
    ) -> None:
        if len(self.entries) >= self.max_entries:
            # Drop oldest entry to prevent unbounded buffer growth
            self.entries.pop(0)

        self.entries.append(
            SprintDigestEntry(
                sprint_id=sprint_id,
                symbol=symbol,
                timeframe=timeframe,
                theme=theme,
                verdict=verdict,
                is_promoted=is_promoted,
                sharpe=sharpe,
                trades=trades,
            )
        )

    def should_dispatch(self) -> bool:
        return (time.time() - self.last_dispatched) >= self.interval_seconds and len(self.entries) > 0

    def generate_digest_message(self) -> str:
        now_utc = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
        total = len(self.entries)
        promoted = sum(1 for e in self.entries if e.is_promoted)
        rejected = total - promoted
        pairs_explored = sorted(list({e.symbol for e in self.entries}))

        msg = (
            f"📊 <b>[Hermes Alpha Lab] Hourly Sprint Digest ({now_utc})</b>\n\n"
            f"• <b>Total Sprints:</b> {total}\n"
            f"• <b>Promoted:</b> {promoted} | <b>Rejected:</b> {rejected}\n"
            f"• <b>Instruments Explored:</b> {', '.join(pairs_explored)}\n\n"
            f"<i>Routine sprint reporting throttled. Instant alerts active for champions and near-misses.</i>"
        )
        self.last_dispatched = time.time()
        self.entries.clear()
        return msg


class FactoryReliabilityWatchdog:
    """Monitors heartbeat freshness, LLM success ratios, and alert gating."""

    def __init__(
        self,
        heartbeat: FactoryHeartbeat | None = None,
        max_silence_seconds: float = 600.0,
        min_alert_interval_seconds: float = 1800.0,
    ) -> None:
        self.heartbeat = heartbeat or FactoryHeartbeat()
        self.max_silence_seconds = max_silence_seconds
        self.min_alert_interval_seconds = min_alert_interval_seconds
        self.last_watchdog_alert: float = 0.0
        self.llm_calls_window: list[tuple[float, bool]] = []  # (timestamp, is_success)
        self.consecutive_errors: int = 0

    def should_send_instant_alert(
        self,
        is_promoted: bool,
        outcome_class: str,
        gates_passed: int = 0,
    ) -> tuple[bool, str]:
        """Determine if a sprint outcome warrants an instant push alert."""
        if is_promoted:
            return True, "PROMOTION_CHAMPION"

        if outcome_class in ("SPRINT_ERROR", "SPRINT_TIMEOUT", "DATA_ERROR", "COMPILE_ERROR"):
            return True, f"SYSTEM_FAILURE_{outcome_class}"

        if gates_passed >= 4:
            return True, "NEAR_MISS_HIGH_POTENTIAL"

        return False, "ROUTINE_REJECTION"

    def record_llm_call(self, is_success: bool) -> None:
        """Record an LLM call attempt in the rolling 1-hour window."""
        now = time.time()
        self.llm_calls_window.append((now, is_success))
        # Prune calls older than 1 hour (3600s)
        cutoff = now - 3600.0
        self.llm_calls_window = [c for c in self.llm_calls_window if c[0] >= cutoff]

    def get_llm_failure_rate(self) -> float:
        """Return failure rate of LLM calls over the past hour."""
        if not self.llm_calls_window:
            return 0.0
        failures = sum(1 for _, ok in self.llm_calls_window if not ok)
        return round(failures / float(len(self.llm_calls_window)), 4)

    def check_watchdog_health(self) -> tuple[bool, str | None]:
        """Evaluate system health; returns (is_healthy, alert_message_if_breached)."""
        now = time.time()
        hb = self.heartbeat.read_heartbeat()

        # Check silence / stalled loop
        last_finished = hb.get("last_sprint_finished") if hb else None
        if last_finished:
            dt_finish = datetime.fromisoformat(str(last_finished))
            age_sec = (datetime.now(UTC) - dt_finish).total_seconds()
            if age_sec > self.max_silence_seconds and (now - self.last_watchdog_alert) >= self.min_alert_interval_seconds:
                self.last_watchdog_alert = now
                return False, f"WATCHDOG: Factory loop stalled! No sprint completed in {age_sec:.0f}s (threshold {self.max_silence_seconds:.0f}s)."

        # Check LLM failure rate (> 50% failures across >= 6 calls)
        if len(self.llm_calls_window) >= 6:
            fail_rate = self.get_llm_failure_rate()
            if fail_rate >= 0.50 and (now - self.last_watchdog_alert) >= self.min_alert_interval_seconds:
                self.last_watchdog_alert = now
                return False, f"WATCHDOG: High LLM failure rate in past hour: {fail_rate * 100:.1f}% ({len(self.llm_calls_window)} attempts)."

        return True, None

    def record_error_and_get_backoff(self, exc: Exception) -> tuple[str, float]:
        """Compute stack-trace hash for error deduplication and exponential backoff delay."""
        self.consecutive_errors += 1
        tb_str = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        stack_hash = hashlib.sha256(tb_str.encode()).hexdigest()[:12]

        # Exponential backoff capped at 60s: 2, 4, 8, 16, 32, 60...
        backoff_delay = min(60.0, float(2 ** min(self.consecutive_errors, 6)))
        return f"SPRINT_ERROR_{stack_hash}", backoff_delay

    def record_success(self) -> None:
        """Reset consecutive errors after successful sprint."""
        self.consecutive_errors = 0
