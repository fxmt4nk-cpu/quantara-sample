"""Unattended Research Node Worker and Lease Manager (Phase 5, Stage 5).

Provides durable worker controls for continuous autonomous research:
1. Job lease acquisition, renewal, and crash reclamation.
2. Idempotency key tracking preventing duplicate executions.
3. Bounded retries (max 3) with poison-pill quarantine.
4. Hard task timeouts (60s maximum per candidate cycle).
5. 2GB RAM memory watchdog.
6. Factory-wide kill switch with immediate fail-closed loop cessation.
"""

from __future__ import annotations

import concurrent.futures
import resource
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic
from typing import Protocol
from uuid import UUID, uuid4

from quantara.factory.cycle import AlphaFactoryCycleRunner
from quantara.factory.network_guard import NetworkEgressPolicy, assert_clean_worker_environment
from quantara.factory.types import (
    FactoryCycleOutput,
    JobStatus,
    ResearchJob,
)

__all__ = [
    "AlphaFactoryWorker",
    "JobLeaseManager",
    "KillSwitch",
    "MemoryWatchdog",
]


class JobLeaseManagerProtocol(Protocol):
    """Lease operations required by the worker from either persistence backend."""

    def acquire_lease(
        self, worker_id: str, lease_duration_seconds: int = 60
    ) -> tuple[ResearchJob, UUID] | None: ...

    def start_job(self, job_id: UUID, lease_token: UUID) -> bool: ...

    def renew_lease(self, job_id: UUID, lease_token: UUID, extend_seconds: int = 60) -> bool: ...

    def complete_job(self, job_id: UUID, lease_token: UUID, result: FactoryCycleOutput) -> None: ...

    def fail_job(
        self, job_id: UUID, lease_token: UUID, error: str, is_retryable: bool = True
    ) -> None: ...


class KillSwitch:
    """Factory-wide emergency kill switch for immediate worker cessation."""

    def __init__(self, sentinel_path: Path | None = None) -> None:
        self.sentinel_path = sentinel_path
        self._tripped: bool = False
        self._trip_reason: str = ""

    def is_tripped(self) -> bool:
        """Check if kill switch has been activated via memory or file sentinel."""
        if self._tripped:
            return True
        return bool(self.sentinel_path and self.sentinel_path.exists())

    def trip(self, reason: str = "Manual emergency kill switch activated") -> None:
        """Trip the kill switch, writing the sentinel file if configured."""
        self._tripped = True
        self._trip_reason = reason
        if self.sentinel_path:
            self.sentinel_path.write_text(f"TRIPPED: {reason}\n", encoding="utf-8")

    def reset(self) -> None:
        """Reset the kill switch."""
        self._tripped = False
        self._trip_reason = ""
        if self.sentinel_path and self.sentinel_path.exists():
            self.sentinel_path.unlink()

    @property
    def trip_reason(self) -> str:
        return self._trip_reason


class MemoryWatchdog:
    """Enforces strict process RAM constraints (default 2GB limit)."""

    def __init__(self, max_memory_bytes: int = 2 * 1024 * 1024 * 1024) -> None:
        self.max_memory_bytes = max_memory_bytes

    def get_current_rss_bytes(self) -> int:
        """Return the current resident set size (RSS) in bytes."""
        try:
            # /proc/self/status on Linux reports VmRSS in kB
            with open("/proc/self/status", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        parts = line.split()
                        return int(parts[1]) * 1024
        except (OSError, IndexError, ValueError):
            pass

        # Fallback to resource.getrusage
        usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return usage * 1024

    def check_memory(self) -> bool:
        """Return True if memory usage is within bounds; False if exceeded."""
        return self.get_current_rss_bytes() <= self.max_memory_bytes


class JobLeaseManager:
    """Durable job registry managing distributed leases, retries, and idempotency."""

    def __init__(self) -> None:
        self._jobs: dict[UUID, ResearchJob] = {}
        self._idempotency_keys: dict[str, UUID] = {}

    def submit_job(self, job: ResearchJob) -> UUID:
        """Register a new research job. Rejects duplicate idempotency keys."""
        if job.idempotency_key in self._idempotency_keys:
            existing_id = self._idempotency_keys[job.idempotency_key]
            existing_job = self._jobs[existing_id]
            if existing_job.status in {
                JobStatus.PENDING,
                JobStatus.ACQUIRED,
                JobStatus.RUNNING,
                JobStatus.COMPLETED,
            }:
                raise ValueError(
                    f"Duplicate job: Idempotency key '{job.idempotency_key}' "
                    f"is already active or completed (job_id={existing_id})."
                )
        self._jobs[job.job_id] = job
        self._idempotency_keys[job.idempotency_key] = job.job_id
        return job.job_id

    def get_job(self, job_id: UUID) -> ResearchJob | None:
        """Retrieve job by internal ID."""
        return self._jobs.get(job_id)

    def acquire_lease(
        self, worker_id: str, lease_duration_seconds: int = 60
    ) -> tuple[ResearchJob, UUID] | None:
        """Acquire a lease on the next pending or expired job."""
        self.reclaim_expired_leases()

        now = datetime.now(UTC)
        for job in self._jobs.values():
            if job.status == JobStatus.PENDING:
                lease_token = uuid4()
                job.status = JobStatus.ACQUIRED
                job.worker_id = worker_id
                job.lease_token = lease_token
                job.lease_expires_at = now + timedelta(seconds=lease_duration_seconds)
                job.heartbeat_at = now
                return job, lease_token

        return None

    def renew_lease(self, job_id: UUID, lease_token: UUID, extend_seconds: int = 60) -> bool:
        """Heartbeat to renew an active lease."""
        job = self._jobs.get(job_id)
        now = datetime.now(UTC)
        if (
            not job
            or job.lease_token != lease_token
            or job.status not in {JobStatus.ACQUIRED, JobStatus.RUNNING}
            or job.lease_expires_at is None
            or job.lease_expires_at < now
        ):
            return False

        job.heartbeat_at = now
        job.lease_expires_at = now + timedelta(seconds=extend_seconds)
        return True

    def start_job(self, job_id: UUID, lease_token: UUID) -> bool:
        """Mark an acquired job as running while its lease is still valid."""
        job = self._jobs.get(job_id)
        if (
            not job
            or job.lease_token != lease_token
            or job.status != JobStatus.ACQUIRED
            or job.lease_expires_at is None
            or job.lease_expires_at < datetime.now(UTC)
        ):
            return False
        job.status = JobStatus.RUNNING
        return True

    def complete_job(self, job_id: UUID, lease_token: UUID, result: FactoryCycleOutput) -> None:
        """Mark job as successfully completed and clear the lease."""
        job = self._jobs.get(job_id)
        if not job:
            raise KeyError(f"Job {job_id} not found")
        if (
            job.lease_token != lease_token
            or job.status != JobStatus.RUNNING
            or job.lease_expires_at is None
            or job.lease_expires_at < datetime.now(UTC)
        ):
            raise PermissionError(f"Invalid lease token for job {job_id}")

        job.status = JobStatus.COMPLETED
        job.result = result
        job.completed_at = datetime.now(UTC)
        job.lease_token = None
        job.lease_expires_at = None

    def fail_job(
        self,
        job_id: UUID,
        lease_token: UUID,
        error: str,
        is_retryable: bool = True,
    ) -> None:
        """Record job failure, managing bounded retries and poison pills."""
        job = self._jobs.get(job_id)
        if not job:
            raise KeyError(f"Job {job_id} not found")
        if (
            job.lease_token != lease_token
            or job.status not in {JobStatus.ACQUIRED, JobStatus.RUNNING}
            or job.lease_expires_at is None
            or job.lease_expires_at < datetime.now(UTC)
        ):
            raise PermissionError(f"Invalid lease token for job {job_id}")

        job.error_message = error
        job.retry_count += 1
        job.lease_token = None
        job.lease_expires_at = None

        if not is_retryable or job.retry_count >= job.max_retries:
            job.status = JobStatus.FAILED
            job.completed_at = datetime.now(UTC)
        else:
            job.status = JobStatus.PENDING
            job.worker_id = None

    def reclaim_expired_leases(self) -> int:
        """Reclaim leases that have expired due to worker crash or network timeout."""
        now = datetime.now(UTC)
        reclaimed_count = 0

        for job in self._jobs.values():
            if (
                job.status in {JobStatus.ACQUIRED, JobStatus.RUNNING}
                and job.lease_expires_at is not None
                and job.lease_expires_at < now
            ):
                job.retry_count += 1
                job.lease_token = None
                job.lease_expires_at = None

                if job.retry_count >= job.max_retries:
                    job.status = JobStatus.FAILED
                    job.error_message = (
                        f"Job lease expired; max retries ({job.max_retries}) exhausted."
                    )
                    job.completed_at = now
                else:
                    job.status = JobStatus.PENDING
                    job.error_message = f"Lease expired from worker {job.worker_id}; requeued."
                    job.worker_id = None

                reclaimed_count += 1

        return reclaimed_count


class AlphaFactoryWorker:
    """Continuous unattended Alpha Factory research runner executing bounded cycles."""

    def __init__(
        self,
        worker_id: str,
        lease_manager: JobLeaseManagerProtocol,
        cycle_runner: AlphaFactoryCycleRunner | None = None,
        kill_switch: KillSwitch | None = None,
        memory_watchdog: MemoryWatchdog | None = None,
        egress_policy: NetworkEgressPolicy | None = None,
        task_timeout_seconds: float = 60.0,
        lease_heartbeat_interval_seconds: float = 15.0,
    ) -> None:
        if task_timeout_seconds <= 0 or lease_heartbeat_interval_seconds <= 0:
            raise ValueError("task timeout and lease heartbeat interval must be positive")
        self.worker_id = worker_id
        self.lease_manager = lease_manager
        self.cycle_runner = cycle_runner or AlphaFactoryCycleRunner()
        self.kill_switch = kill_switch or KillSwitch()
        self.memory_watchdog = memory_watchdog or MemoryWatchdog()
        self.egress_policy = egress_policy or NetworkEgressPolicy()
        self.task_timeout_seconds = task_timeout_seconds
        self.lease_heartbeat_interval_seconds = lease_heartbeat_interval_seconds
        self._halted = False

    @property
    def halted(self) -> bool:
        """Whether the worker must stop after timing out or losing an active lease."""
        return self._halted

    def startup_audit(self, environ: dict[str, str] | None = None) -> None:
        """Audit environment and security posture before accepting work."""
        assert_clean_worker_environment(environ)
        if self.kill_switch.is_tripped():
            raise RuntimeError(
                f"Worker startup aborted: Kill switch is active ({self.kill_switch.trip_reason})"
            )
        if not self.memory_watchdog.check_memory():
            raise MemoryError("Worker startup aborted: RAM consumption exceeds 2GB limit")

    def process_one_job(self) -> FactoryCycleOutput | None:
        """Acquire, execute, and record exactly one research job with hard guardrails."""
        if self._halted:
            return None

        # 1. Kill switch check
        if self.kill_switch.is_tripped():
            return None

        # 2. Memory check
        if not self.memory_watchdog.check_memory():
            raise MemoryError(f"Worker {self.worker_id} halted: RSS exceeds 2GB memory boundary")

        # 3. Lease acquisition
        lease_duration_seconds = int(self.task_timeout_seconds) + 15
        lease_info = self.lease_manager.acquire_lease(
            worker_id=self.worker_id, lease_duration_seconds=lease_duration_seconds
        )
        if lease_info is None:
            return None

        job, lease_token = lease_info
        if not self.lease_manager.start_job(job.job_id, lease_token):
            return None
        job.status = JobStatus.RUNNING

        # 4. Execute with heartbeat and a hard timeout. A timed-out Python thread
        # cannot be killed safely; its durable job is quarantined before returning.
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        future: concurrent.futures.Future[FactoryCycleOutput] | None = None
        try:
            future = executor.submit(
                self.cycle_runner.run_cycle,
                scope=job.scope,
                hypothesis=job.hypothesis,
                config=job.config,
                train_and_val_candles=job.train_and_val_candles,
                sealed_holdout_candles=None,  # ADR-15: Holdout data excluded from worker path
                instrument=job.instrument,
                search_space=job.search_space,
            )
            deadline = monotonic() + self.task_timeout_seconds
            while True:
                try:
                    output = future.result(
                        timeout=min(
                            self.lease_heartbeat_interval_seconds,
                            max(0.0, deadline - monotonic()),
                        )
                    )
                    break
                except concurrent.futures.TimeoutError:
                    if monotonic() >= deadline:
                        self._halted = True
                        self.lease_manager.fail_job(
                            job_id=job.job_id,
                            lease_token=lease_token,
                            error=(
                                f"Task execution timeout: exceeded "
                                f"{self.task_timeout_seconds}s limit"
                            ),
                            is_retryable=False,
                        )
                        return None
                    if not self.lease_manager.renew_lease(
                        job.job_id, lease_token, extend_seconds=lease_duration_seconds
                    ):
                        self._halted = True
                        return None
                    job.heartbeat_at = datetime.now(UTC)
                    job.lease_expires_at = job.heartbeat_at + timedelta(
                        seconds=lease_duration_seconds
                    )

            # 5. Success completion
            self.lease_manager.complete_job(job.job_id, lease_token, output)
            return output

        except Exception as exc:
            self.lease_manager.fail_job(
                job_id=job.job_id,
                lease_token=lease_token,
                error=str(exc),
                is_retryable=True,
            )
            return None
        finally:
            if future is not None and not future.done():
                future.cancel()
            executor.shutdown(wait=False, cancel_futures=True)
