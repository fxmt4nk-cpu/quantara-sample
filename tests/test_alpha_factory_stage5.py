"""Stage 5 Verification: Unattended Research Node (RESEARCH_NODE_APPROVED).

Tests durable worker controls, physical boundaries, and failure injection drills:
1. Environment security audit: Zero broker credentials in worker environment.
2. Network egress firewall: Blocking Live Gateway (203.0.113.10) and broker ports (8001, 5035).
3. Duplicate job & idempotency key deduplication.
4. Worker crash simulation & expired lease reclamation.
5. Task execution timeout (poison pill quarantine).
6. Factory-wide emergency kill switch & 2GB RAM watchdog.
7. Full headless smoke cycle execution to JobStatus.COMPLETED.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from quantara.discovery.types import HypothesisRegistration
from quantara.factory import (
    AlphaFactoryCycleRunner,
    AlphaFactoryWorker,
    FactoryCycleConfig,
    JobLeaseManager,
    JobStatus,
    KillSwitch,
    MemoryWatchdog,
    NetworkEgressPolicy,
    ResearchJob,
    ResearchScopeManifest,
    assert_clean_worker_environment,
)
from quantara.market_data import (
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    Timeframe,
    VolumeUnit,
)
from quantara.validation.types import ParameterRange, SearchSpace


def _make_candles(
    count: int = 150, base_price: Decimal = Decimal("100.0")
) -> tuple[NormalizedCandle, ...]:
    candles = []
    base_dt = datetime(2026, 1, 1, 8, 0, tzinfo=UTC)
    price = base_price

    for i in range(count):
        if (i // 8) % 2 == 0:
            price += Decimal("3.0")
        else:
            price -= Decimal("1.0")

        bar_start = base_dt + timedelta(hours=i)
        bar_end = bar_start + timedelta(hours=1)

        c = NormalizedCandle(
            instrument_id=UUID("11111111-1111-4111-8111-111111111111"),
            specification_id=UUID("22222222-2222-4222-8222-222222222222"),
            source_id=UUID("33333333-3333-4333-8333-333333333333"),
            mapping_id=UUID("44444444-4444-4444-8444-444444444444"),
            run_id=UUID("55555555-5555-4555-8555-555555555555"),
            timeframe=Timeframe.H1,
            bar_start_ns=int(bar_start.timestamp() * 1e9),
            bar_end_ns=int(bar_end.timestamp() * 1e9),
            open=price,
            high=price + Decimal("1.0"),
            low=price - Decimal("1.0"),
            close=price + Decimal("0.5"),
            volume=Decimal("100.0"),
            volume_unit=VolumeUnit.BASE,
            availability_time=bar_end,
            ingestion_time=bar_end,
        )
        candles.append(c)
    return tuple(candles)


@pytest.fixture
def btc_instrument() -> InstrumentSpecification:
    return InstrumentSpecification(
        specification_id=UUID("22222222-2222-4222-8222-222222222222"),
        product_type=ProductType.CRYPTO,
        base="BTC",
        quote="USD",
        venue="coinbase",
        tick_size=Decimal("0.1"),
        contract_multiplier=Decimal("1"),
        volume_unit=VolumeUnit.BASE,
    )


@pytest.fixture
def authorized_scope() -> ResearchScopeManifest:
    return ResearchScopeManifest(
        scope_id=UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
        target_asset_classes=("CRYPTO",),
        allowed_instruments=("BTC/USD", "ETH/USD"),
        allowed_timeframes=("H1", "H4"),
        max_parameters=6,
        max_search_budget=50,
        min_wfo_folds=5,
        min_placebo_trials=1000,
        founder_authorized=True,
    )


@pytest.fixture
def valid_cycle_config() -> FactoryCycleConfig:
    return FactoryCycleConfig(
        cycle_id=UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"),
        seed=42,
        partition_epoch="2026-H1",
        code_commit_hash="0ae10ed3ab47dc33e66e63970033b3492a39103f",
        dataset_manifest_hash="d5f309a60e0a582312b93475cd1d2bf26090fba4bf02e862ecff876a1656b25d",
        research_signing_key=b"research-secret-signing-key-test-32b!",
        judge_enclave_key=b"judge-secret-kms-enclave-key-test-32b!",
        allow_test_shortfall=True,
    )


@pytest.fixture
def sample_hypothesis() -> HypothesisRegistration:
    return HypothesisRegistration(
        hypothesis_id=UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc"),
        hypothesis_lineage_id=UUID("dddddddd-dddd-4ddd-8ddd-dddddddddddd"),
        title="EMA Momentum Premise",
        description="Fast EMA crossing slow EMA indicates persistent directional flow.",
        target_asset_classes=("crypto",),
        rationale="Crypto liquidity momentum on Coinbase H1",
        author="PROMETHEUS",
    )


def test_environment_guard_rejects_broker_credentials():
    """Failure injection drill: detect presence of broker credentials and abort worker startup."""
    # Clean environment passes
    assert_clean_worker_environment({})

    # Forbidden MT5 password present
    with pytest.raises(PermissionError, match="forbidden broker/live credentials.*MT5_PASSWORD"):
        assert_clean_worker_environment({"MT5_PASSWORD": "secret_demo_pwd"})

    # Forbidden cTrader token present
    with pytest.raises(PermissionError, match="forbidden broker/live credentials.*CTRADER_TOKEN"):
        assert_clean_worker_environment({"CTRADER_TOKEN": "demo_ctrader_jwt"})

    # Forbidden live gateway URL present
    with pytest.raises(
        PermissionError, match="forbidden broker/live credentials.*LIVE_GATEWAY_URL"
    ):
        assert_clean_worker_environment({"LIVE_GATEWAY_URL": "http://203.0.113.10:8000"})


def test_network_egress_blocks_forbidden_ips_and_broker_ports():
    """Failure injection drill: verify network egress firewall blocks live broker and live gateway targets."""
    policy = NetworkEgressPolicy()

    # Prohibit direct egress to Live Gateway VPS IP
    with pytest.raises(
        PermissionError, match="Live Gateway IP '203.0.113.10' is strictly prohibited"
    ):
        policy.validate_destination("203.0.113.10", 443)

    # Prohibit MT5 Wine execution bridge port
    with pytest.raises(PermissionError, match="broker execution port 8001 is strictly prohibited"):
        policy.validate_destination("127.0.0.1", 8001)

    # Prohibit cTrader live trading port
    with pytest.raises(PermissionError, match="broker execution port 5035 is strictly prohibited"):
        policy.validate_destination("127.0.0.1", 5035)

    # Prohibit unallowlisted external host under strict allowlist
    with pytest.raises(
        PermissionError, match="Destination 'unapproved-data-host.com' is not on the approved"
    ):
        policy.validate_destination("unapproved-data-host.com", 443)

    # Allowlisted endpoints permitted
    assert policy.validate_destination("judge.quantara.internal", 8443) is True
    assert policy.validate_destination("market-data.quantara.internal", 443) is True
    assert policy.validate_destination("localhost", 9000) is True


def test_duplicate_job_submission_rejection(
    authorized_scope: ResearchScopeManifest,
    valid_cycle_config: FactoryCycleConfig,
    sample_hypothesis: HypothesisRegistration,
    btc_instrument: InstrumentSpecification,
):
    """Failure injection drill: duplicate job with identical idempotency key is rejected."""
    manager = JobLeaseManager()
    candles = _make_candles(150)

    job1 = ResearchJob(
        job_id=uuid4(),
        idempotency_key="idemp_key_run_001",
        scope=authorized_scope,
        hypothesis=sample_hypothesis,
        config=valid_cycle_config,
        instrument=btc_instrument,
        train_and_val_candles=candles[:100],
        sealed_holdout_candles=candles[100:],
    )

    manager.submit_job(job1)

    # Attempt to submit duplicate job with same idempotency key
    job2 = ResearchJob(
        job_id=uuid4(),
        idempotency_key="idemp_key_run_001",
        scope=authorized_scope,
        hypothesis=sample_hypothesis,
        config=valid_cycle_config,
        instrument=btc_instrument,
        train_and_val_candles=candles[:100],
        sealed_holdout_candles=candles[100:],
    )

    with pytest.raises(
        ValueError, match="Duplicate job: Idempotency key 'idemp_key_run_001' is already active"
    ):
        manager.submit_job(job2)


def test_worker_crash_and_expired_lease_reclamation(
    authorized_scope: ResearchScopeManifest,
    valid_cycle_config: FactoryCycleConfig,
    sample_hypothesis: HypothesisRegistration,
    btc_instrument: InstrumentSpecification,
):
    """Failure injection drill: Worker A crashes; Worker B reclaims expired lease and finishes job."""
    manager = JobLeaseManager()
    candles = _make_candles(150)

    job = ResearchJob(
        job_id=uuid4(),
        idempotency_key="idemp_key_crash_test",
        scope=authorized_scope,
        hypothesis=sample_hypothesis,
        config=valid_cycle_config,
        instrument=btc_instrument,
        train_and_val_candles=candles[:100],
        sealed_holdout_candles=candles[100:],
    )
    manager.submit_job(job)

    # Worker A acquires lease for 1 second
    acquired = manager.acquire_lease("worker_node_A", lease_duration_seconds=1)
    assert acquired is not None
    job_a, lease_token_a = acquired
    assert job_a.status == JobStatus.ACQUIRED
    assert job_a.worker_id == "worker_node_A"

    # Worker A simulates crash (sleeps or fails to heartbeat; lease artificially expired)
    job.lease_expires_at = datetime.now(UTC) - timedelta(seconds=5)

    # Worker B comes online and requests next job
    acquired_b = manager.acquire_lease("worker_node_B", lease_duration_seconds=60)
    assert acquired_b is not None
    job_b, lease_token_b = acquired_b

    # Verifies Worker B reclaimed the exact job from crashed Worker A
    assert job_b.job_id == job.job_id
    assert job_b.worker_id == "worker_node_B"
    assert job_b.lease_token == lease_token_b
    assert job_b.lease_token != lease_token_a
    assert job_b.retry_count == 1  # Incremented due to expired lease reclamation


def test_task_timeout_poison_pill_quarantine(
    authorized_scope: ResearchScopeManifest,
    valid_cycle_config: FactoryCycleConfig,
    sample_hypothesis: HypothesisRegistration,
    btc_instrument: InstrumentSpecification,
):
    """Failure injection drill: hard timeout quarantines runaway tasks without retrying forever."""
    manager = JobLeaseManager()
    candles = _make_candles(150)

    job = ResearchJob(
        job_id=uuid4(),
        idempotency_key="idemp_key_timeout_test",
        scope=authorized_scope,
        hypothesis=sample_hypothesis,
        config=valid_cycle_config,
        instrument=btc_instrument,
        train_and_val_candles=candles[:100],
        sealed_holdout_candles=candles[100:],
    )
    manager.submit_job(job)

    # Mock runner that hangs / sleeps
    class SlowMockRunner(AlphaFactoryCycleRunner):
        def run_cycle(self, *args, **kwargs):
            time.sleep(0.5)
            raise RuntimeError("Should have timed out")

    worker = AlphaFactoryWorker(
        worker_id="worker_node_timeout_test",
        lease_manager=manager,
        cycle_runner=SlowMockRunner(),
        task_timeout_seconds=0.1,  # Fast 100ms timeout representing the 60s hard limit
    )

    result = worker.process_one_job()
    assert result is None

    # Job is marked FAILED (quarantined) because timeout is non-retryable poison pill
    failed_job = manager.get_job(job.job_id)
    assert failed_job is not None
    assert failed_job.status == JobStatus.FAILED
    assert "Task execution timeout: exceeded 0.1s limit" in (failed_job.error_message or "")


def test_worker_marks_running_and_renews_lease_during_cycle(
    authorized_scope: ResearchScopeManifest,
    valid_cycle_config: FactoryCycleConfig,
    sample_hypothesis: HypothesisRegistration,
    btc_instrument: InstrumentSpecification,
):
    manager = JobLeaseManager()
    job = ResearchJob(
        job_id=uuid4(),
        idempotency_key="lease_heartbeat_test",
        scope=authorized_scope,
        hypothesis=sample_hypothesis,
        config=valid_cycle_config,
        instrument=btc_instrument,
        train_and_val_candles=_make_candles(30),
        sealed_holdout_candles=(),
    )
    manager.submit_job(job)
    observed_states: list[JobStatus] = []
    renew_count = 0
    renew = manager.renew_lease

    def record_renewal(job_id, lease_token, extend_seconds=60):
        nonlocal renew_count
        renew_count += 1
        return renew(job_id, lease_token, extend_seconds)

    manager.renew_lease = record_renewal

    class SlowRunner:
        def run_cycle(self, **kwargs):
            current = manager.get_job(job.job_id)
            assert current is not None
            observed_states.append(current.status)
            time.sleep(0.04)
            return SimpleNamespace(cycle_id=job.config.cycle_id)

    worker = AlphaFactoryWorker(
        worker_id="heartbeat_worker",
        lease_manager=manager,
        cycle_runner=SlowRunner(),
        task_timeout_seconds=1,
        lease_heartbeat_interval_seconds=0.005,
    )

    assert worker.process_one_job() is not None
    assert observed_states == [JobStatus.RUNNING]
    assert renew_count > 0
    assert job.status == JobStatus.COMPLETED


def test_worker_timeout_does_not_wait_for_uninterruptible_cycle(
    authorized_scope: ResearchScopeManifest,
    valid_cycle_config: FactoryCycleConfig,
    sample_hypothesis: HypothesisRegistration,
    btc_instrument: InstrumentSpecification,
):
    manager = JobLeaseManager()
    job = ResearchJob(
        job_id=uuid4(),
        idempotency_key="lease_timeout_test",
        scope=authorized_scope,
        hypothesis=sample_hypothesis,
        config=valid_cycle_config,
        instrument=btc_instrument,
        train_and_val_candles=_make_candles(30),
        sealed_holdout_candles=(),
    )
    manager.submit_job(job)
    queued_job = ResearchJob(
        job_id=uuid4(),
        idempotency_key="queued_after_timeout",
        scope=authorized_scope,
        hypothesis=sample_hypothesis,
        config=valid_cycle_config,
        instrument=btc_instrument,
        train_and_val_candles=_make_candles(30),
        sealed_holdout_candles=(),
    )
    manager.submit_job(queued_job)
    started = Event()
    release = Event()

    class BlockedRunner:
        def run_cycle(self, **kwargs):
            started.set()
            release.wait(timeout=2)
            return SimpleNamespace(cycle_id=job.config.cycle_id)

    worker = AlphaFactoryWorker(
        worker_id="timeout_worker",
        lease_manager=manager,
        cycle_runner=BlockedRunner(),
        task_timeout_seconds=0.03,
        lease_heartbeat_interval_seconds=0.005,
    )
    try:
        result = worker.process_one_job()
        assert started.is_set()
        assert result is None
        assert job.status == JobStatus.FAILED
        assert job.lease_token is None
        assert worker.halted
        assert worker.process_one_job() is None
        assert queued_job.status == JobStatus.PENDING
    finally:
        release.set()


def test_factory_wide_kill_switch_and_memory_watchdog(tmp_path: Path):
    """Failure injection drill: kill switch and memory watchdog halt worker loop cleanly."""
    manager = JobLeaseManager()
    sentinel = tmp_path / "factory.kill"
    kill_switch = KillSwitch(sentinel_path=sentinel)

    worker = AlphaFactoryWorker(
        worker_id="worker_node_kill_test",
        lease_manager=manager,
        kill_switch=kill_switch,
    )

    # Normal state: not tripped
    assert kill_switch.is_tripped() is False

    # Trip via in-memory trip or file
    kill_switch.trip("Emergency market closure")
    assert kill_switch.is_tripped() is True
    assert sentinel.exists()
    assert "Emergency market closure" in sentinel.read_text(encoding="utf-8")

    # Worker respects kill switch: processes zero jobs
    assert worker.process_one_job() is None

    # Reset kill switch
    kill_switch.reset()
    assert kill_switch.is_tripped() is False
    assert not sentinel.exists()

    # Memory watchdog limit drill
    low_mem_watchdog = MemoryWatchdog(max_memory_bytes=100)  # Unrealistic 100-byte cap
    assert low_mem_watchdog.check_memory() is False

    worker_low_mem = AlphaFactoryWorker(
        worker_id="worker_node_low_mem",
        lease_manager=manager,
        memory_watchdog=low_mem_watchdog,
    )
    with pytest.raises(MemoryError, match="RSS exceeds 2GB memory boundary"):
        worker_low_mem.process_one_job()


def test_headless_smoke_run_completes_job_end_to_end(
    authorized_scope: ResearchScopeManifest,
    valid_cycle_config: FactoryCycleConfig,
    sample_hypothesis: HypothesisRegistration,
    btc_instrument: InstrumentSpecification,
):
    """End-to-end smoke run: unattended worker audits environment, acquires lease, and executes cycle."""
    manager = JobLeaseManager()
    candles = _make_candles(150)

    job = ResearchJob(
        job_id=uuid4(),
        idempotency_key="idemp_key_headless_smoke_001",
        scope=authorized_scope,
        hypothesis=sample_hypothesis,
        config=valid_cycle_config,
        instrument=btc_instrument,
        train_and_val_candles=candles[:100],
        sealed_holdout_candles=candles[100:],
        search_space=SearchSpace(
            parameters=(
                ParameterRange("fast_period", (3,)),
                ParameterRange("slow_period", (8,)),
            )
        ),
    )
    manager.submit_job(job)

    worker = AlphaFactoryWorker(
        worker_id="headless_worker_01",
        lease_manager=manager,
        cycle_runner=AlphaFactoryCycleRunner(),
        task_timeout_seconds=30.0,
    )

    # Startup audit verifies clean environment
    worker.startup_audit(environ={})

    # Process the job
    output = worker.process_one_job()

    assert output is not None
    assert output.cycle_fingerprint != ""
    assert output.candidate_card.is_enrolled_in_paper is False
    assert output.candidate_card.is_enrolled_in_live is False

    # Check job state in registry
    completed_job = manager.get_job(job.job_id)
    assert completed_job is not None
    assert completed_job.status == JobStatus.COMPLETED
    assert completed_job.result is not None
    assert completed_job.lease_token is None
    assert completed_job.completed_at is not None
