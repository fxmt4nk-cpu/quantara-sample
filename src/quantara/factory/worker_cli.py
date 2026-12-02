"""Runnable PostgreSQL-backed Alpha Factory worker entrypoint."""

from __future__ import annotations

import argparse
import signal
import socket
from pathlib import Path
from threading import Event

from quantara.factory.bootstrap import create_durable_worker
from quantara.factory.worker import AlphaFactoryWorker


def run_worker(
    worker: AlphaFactoryWorker,
    stop_event: Event,
    idle_seconds: float = 1.0,
    max_jobs: int | None = None,
) -> int:
    """Audit and process durable jobs until stopped or the completed-job limit is reached."""
    if idle_seconds <= 0 or (max_jobs is not None and max_jobs <= 0):
        raise ValueError("idle_seconds and max_jobs must be positive")

    worker.startup_audit()
    completed_jobs = 0
    while (
        not stop_event.is_set()
        and not worker.halted
        and (max_jobs is None or completed_jobs < max_jobs)
    ):
        if worker.process_one_job() is None:
            stop_event.wait(idle_seconds)
        else:
            completed_jobs += 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the PostgreSQL-backed Alpha Factory worker")
    parser.add_argument("--worker-id", default=socket.gethostname())
    parser.add_argument("--idle-seconds", type=float, default=1.0)
    parser.add_argument("--max-jobs", type=int)
    parser.add_argument("--kill-switch-sentinel", type=Path)
    args = parser.parse_args(argv)
    if args.idle_seconds <= 0 or (args.max_jobs is not None and args.max_jobs <= 0):
        parser.error("--idle-seconds and --max-jobs must be positive")

    worker = create_durable_worker(
        worker_id=args.worker_id,
        kill_switch_sentinel=args.kill_switch_sentinel,
    )
    stop_event = Event()
    signal.signal(signal.SIGINT, lambda *_: stop_event.set())
    signal.signal(signal.SIGTERM, lambda *_: stop_event.set())
    return run_worker(worker, stop_event, args.idle_seconds, args.max_jobs)


if __name__ == "__main__":
    raise SystemExit(main())
