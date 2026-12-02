from __future__ import annotations

from quantara.factory import worker_cli


def test_worker_cli_bootstraps_durable_worker_and_processes_requested_jobs(monkeypatch):
    class FakeWorker:
        def __init__(self):
            self.audited = False
            self.processed = 0
            self.halted = False

        def startup_audit(self):
            self.audited = True

        def process_one_job(self):
            self.processed += 1
            return object()

    worker = FakeWorker()
    created: list[str] = []

    def create_worker(worker_id, kill_switch_sentinel=None):
        created.append(worker_id)
        return worker

    monkeypatch.setattr(worker_cli, "create_durable_worker", create_worker)
    monkeypatch.setattr(worker_cli.signal, "signal", lambda *_args: None)
    assert worker_cli.main(["--worker-id", "cli-worker", "--max-jobs", "1"]) == 0
    assert created == ["cli-worker"]
    assert worker.audited is True
    assert worker.processed == 1
