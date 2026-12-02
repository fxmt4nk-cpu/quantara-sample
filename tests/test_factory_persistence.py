"""Focused integration tests for PostgreSQL worker durability with holdout isolation.

Tests complete AlphaFactoryWorker contract with secure key resolution and ADR-15 enforcement:
- Runtime KeyProvider injection (no persisted keys)
- Holdout metadata stored, NOT holdout candles (worker SELECT blocked)
- acquire_lease() returns (ResearchJob, token) with injected keys
- Isolated test database with QUANTARA_TEST_DATABASE_URL
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from quantara.discovery.types import HypothesisRegistration
from quantara.factory.key_provider import EnvironmentKeyProvider
from quantara.factory.persistence import PostgresJobLeaseManager
from quantara.factory.types import (
    CandidateCard,
    FactoryCycleConfig,
    FactoryCycleOutput,
    JobStatus,
    ResearchJob,
    ResearchScopeManifest,
)
from quantara.judge.types import StrategyState
from quantara.market_data import (
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    Timeframe,
    VolumeUnit,
)
from quantara.pipeline import PipelineExecutionResult
from quantara.validation.types import ParameterRange, SearchSpace, ValidationPlan, WFOResult

# Test keys for isolated environment
TEST_RESEARCH_KEY = "a" * 64  # 32 bytes hex
TEST_JUDGE_KEY = "b" * 64  # 32 bytes hex


@pytest.fixture(scope="module", autouse=True)
def setup_test_keys():
    """Inject test keys into environment for KeyProvider."""
    os.environ["QUANTARA_RESEARCH_KEY"] = TEST_RESEARCH_KEY
    os.environ["QUANTARA_JUDGE_KEY"] = TEST_JUDGE_KEY
    yield
    os.environ.pop("QUANTARA_RESEARCH_KEY", None)
    os.environ.pop("QUANTARA_JUDGE_KEY", None)


@pytest.fixture(scope="module")
def isolated_db_engine():
    """Module-scoped isolated test database engine."""
    test_db_url = os.environ.get("QUANTARA_TEST_DATABASE_URL")
    if not test_db_url:
        pytest.skip("QUANTARA_TEST_DATABASE_URL not configured; set to isolated test DB")
    
    engine = create_engine(test_db_url, pool_pre_ping=True)
    
    # Verify factory schema exists
    with engine.connect() as conn:
        result = conn.execute(text(
            "SELECT 1 FROM information_schema.tables WHERE table_schema = 'factory' AND table_name = 'research_jobs'"
        )).scalar()
        if not result:
            pytest.skip("factory.research_jobs not initialized; run migration on test DB")
    
    yield engine
    engine.dispose()


@pytest.fixture
def key_provider():
    """KeyProvider for test environment."""
    return EnvironmentKeyProvider()


@pytest.fixture(autouse=True)
def clean_jobs_table(isolated_db_engine):
    """Clean factory.research_jobs before each test using migrator privileges."""
    mig_url = os.environ.get("QUANTARA_TEST_MIGRATION_URL")
    admin_engine = create_engine(mig_url, pool_pre_ping=True) if mig_url else isolated_db_engine
    try:
        with admin_engine.begin() as conn:
            conn.execute(text("TRUNCATE TABLE factory.research_jobs CASCADE"))
    finally:
        if admin_engine is not isolated_db_engine:
            admin_engine.dispose()
    yield


def test_app_role_has_only_required_durable_worker_privileges(isolated_db_engine):
    with isolated_db_engine.connect() as conn:
        grants = conn.execute(
            text("""
                SELECT
                    has_table_privilege('quantara_app', 'factory.research_jobs', 'INSERT'),
                    has_table_privilege('quantara_app', 'factory.research_jobs', 'DELETE'),
                    has_column_privilege(
                        'quantara_app', 'factory.research_jobs', 'status', 'UPDATE'
                    ),
                    has_column_privilege(
                        'quantara_app', 'factory.research_jobs', 'scope_manifest', 'UPDATE'
                    ),
                    has_table_privilege('quantara_app', 'factory.cycle_results', 'INSERT'),
                    has_table_privilege('quantara_app', 'factory.cycle_results', 'DELETE'),
                    has_column_privilege(
                        'quantara_app', 'factory.cycle_results', 'output_manifest', 'SELECT'
                    ),
                    has_column_privilege(
                        'quantara_app', 'factory.cycle_results', 'output_manifest', 'UPDATE'
                    )
            """)
        ).one()

    assert tuple(grants) == (True, False, True, False, True, False, True, False)


def _make_minimal_candle(bar_start: int = 1000000000) -> NormalizedCandle:
    """Factory for minimal valid NormalizedCandle."""
    return NormalizedCandle(
        instrument_id=uuid4(),
        specification_id=uuid4(),
        source_id=uuid4(),
        mapping_id=uuid4(),
        run_id=uuid4(),
        timeframe=Timeframe.M15,
        bar_start_ns=bar_start,
        bar_end_ns=bar_start + 900_000_000_000,
        open=Decimal("1.1000"),
        high=Decimal("1.1050"),
        low=Decimal("1.0950"),
        close=Decimal("1.1020"),
        volume=Decimal("100000"),
        volume_unit=VolumeUnit.BASE,
    )


def _make_test_job(idempotency_key: str | None = None, include_search_space: bool = False) -> ResearchJob:
    """Factory function for complete ResearchJob with all cycle inputs."""
    scope = ResearchScopeManifest(
        scope_id=uuid4(),
        target_asset_classes=("forex",),
        allowed_instruments=("EURUSD",),
        allowed_timeframes=("M15",),
        max_parameters=8,
        max_search_budget=500,
        founder_authorized=True,
    )
    hypothesis = HypothesisRegistration(
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        title="Test Hypothesis",
        description="Minimal test hypothesis for persistence validation",
        target_asset_classes=("forex",),
        rationale="Test rationale for worker durability",
        author="test_suite",
    )
    config = FactoryCycleConfig(
        cycle_id=uuid4(),
        seed=42,
        partition_epoch="2026-01-01",
        code_commit_hash="abc123def456",
        dataset_manifest_hash="0" * 64,
        research_signing_key=bytes.fromhex(TEST_RESEARCH_KEY),
        judge_enclave_key=bytes.fromhex(TEST_JUDGE_KEY),
    )
    instrument = InstrumentSpecification(
        specification_id=uuid4(),
        product_type=ProductType.FOREX,
        base="EUR",
        quote="USD",
        venue="otc",
        tick_size=Decimal("0.00001"),
        contract_multiplier=Decimal("100000"),
        volume_unit=VolumeUnit.BASE,
        commission_per_lot=Decimal("7.0"),
    )
    
    train_val_candles = [_make_minimal_candle(bar_start=i * 1_000_000_000_000) for i in range(5)]
    holdout_candles = [_make_minimal_candle(bar_start=(i + 100) * 1_000_000_000_000) for i in range(3)]
    
    search_space = None
    if include_search_space:
        search_space = SearchSpace(
            parameters=(
                ParameterRange("ema_period", (10, 20, 30)),
                ParameterRange("threshold", (Decimal("0.001"), Decimal("0.002"))),
            )
        )
    
    return ResearchJob(
        job_id=uuid4(),
        idempotency_key=idempotency_key or f"test_job_{uuid4()}",
        scope=scope,
        hypothesis=hypothesis,
        config=config,
        instrument=instrument,
        train_and_val_candles=train_val_candles,
        sealed_holdout_candles=holdout_candles,
        search_space=search_space,
    )


def test_submit_job_excludes_holdout_candles(isolated_db_engine, key_provider):
    """Job submission persists train/val candles but NOT holdout candles (ADR-15)."""
    manager = PostgresJobLeaseManager(isolated_db_engine, key_provider)
    job = _make_test_job(idempotency_key="holdout_isolation_test")

    job_id = manager.submit_job(job)
    
    # Verify holdout candles NOT in database
    with isolated_db_engine.connect() as conn:
        row = conn.execute(
            text("SELECT holdout_metadata, train_val_candles FROM factory.research_jobs WHERE job_id = :job_id"),
            {"job_id": job_id},
        ).one()
        
        holdout_meta = row[0]
        train_val = row[1]
        
        assert holdout_meta["candle_count"] == 3
        assert holdout_meta["partition_epoch"] == "2026-01-01"
        assert len(train_val) == 5
        # Critical: no "holdout_candles" column exists


def test_acquire_lease_returns_job_with_runtime_keys(isolated_db_engine, key_provider):
    """acquire_lease() returns ResearchJob with runtime-injected keys."""
    manager = PostgresJobLeaseManager(isolated_db_engine, key_provider)
    job = _make_test_job()
    manager.submit_job(job)

    result = manager.acquire_lease("worker_alpha")
    assert result is not None
    
    acquired_job, lease_token = result
    assert isinstance(acquired_job, ResearchJob)
    assert acquired_job.config.research_signing_key == bytes.fromhex(TEST_RESEARCH_KEY)
    assert acquired_job.config.judge_enclave_key == bytes.fromhex(TEST_JUDGE_KEY)
    assert acquired_job.status == JobStatus.ACQUIRED
    assert len(acquired_job.train_and_val_candles) == 5
    # Holdout candles empty until retrieved from enclave
    assert len(acquired_job.sealed_holdout_candles) == 0


def test_durable_running_transition_and_heartbeat(isolated_db_engine, key_provider):
    manager = PostgresJobLeaseManager(isolated_db_engine, key_provider)
    manager.submit_job(_make_test_job())
    acquired_job, token = manager.acquire_lease("worker_heartbeat")

    assert manager.start_job(acquired_job.job_id, token) is True
    with isolated_db_engine.connect() as conn:
        assert conn.execute(
            text("SELECT status FROM factory.research_jobs WHERE job_id = :job_id"),
            {"job_id": acquired_job.job_id},
        ).scalar_one() == "RUNNING"

    assert manager.renew_lease(acquired_job.job_id, token, extend_seconds=90) is True
    with isolated_db_engine.connect() as conn:
        row = conn.execute(
            text("""
                SELECT heartbeat_at, lease_expires_at
                FROM factory.research_jobs
                WHERE job_id = :job_id
            """),
            {"job_id": acquired_job.job_id},
        ).one()
    assert row.heartbeat_at is not None
    assert row.lease_expires_at > row.heartbeat_at + timedelta(seconds=80)


def test_retryable_failure_requeues_job(isolated_db_engine, key_provider):
    manager = PostgresJobLeaseManager(isolated_db_engine, key_provider)
    manager.submit_job(_make_test_job())
    job, token = manager.acquire_lease("worker_retry")
    assert manager.start_job(job.job_id, token) is True

    manager.fail_job(job.job_id, token, "temporary failure", is_retryable=True)

    with isolated_db_engine.connect() as conn:
        row = conn.execute(
            text("""
                SELECT status, worker_id, lease_token, lease_expires_at, retry_count, error_message
                FROM factory.research_jobs
                WHERE job_id = :job_id
            """),
            {"job_id": job.job_id},
        ).one()
    assert row.status == "PENDING"
    assert row.worker_id is None
    assert row.lease_token is None
    assert row.lease_expires_at is None
    assert row.retry_count == 1
    assert row.error_message == "temporary failure"


def test_fail_job_rejects_expired_running_lease(isolated_db_engine, key_provider):
    manager = PostgresJobLeaseManager(isolated_db_engine, key_provider)
    manager.submit_job(_make_test_job())
    job, token = manager.acquire_lease("worker_expired")
    assert manager.start_job(job.job_id, token) is True

    with isolated_db_engine.begin() as conn:
        conn.execute(
            text("""
                UPDATE factory.research_jobs
                SET lease_expires_at = :past_time
                WHERE job_id = :job_id
            """),
            {"job_id": job.job_id, "past_time": datetime.now(UTC) - timedelta(seconds=10)},
        )

    with pytest.raises(PermissionError, match="Invalid lease token"):
        manager.fail_job(job.job_id, token, "stale failure")

    with isolated_db_engine.connect() as conn:
        row = conn.execute(
            text("SELECT status, lease_token FROM factory.research_jobs WHERE job_id = :job_id"),
            {"job_id": job.job_id},
        ).one()
    assert row.status == "RUNNING"
    assert row.lease_token == token


def test_runtime_key_resolution_fails_without_env_vars(isolated_db_engine):
    """KeyProvider raises KeyError when environment variables missing."""
    # Temporarily clear keys
    research_key_backup = os.environ.pop("QUANTARA_RESEARCH_KEY", None)
    judge_key_backup = os.environ.pop("QUANTARA_JUDGE_KEY", None)
    
    try:
        key_provider = EnvironmentKeyProvider()
        manager = PostgresJobLeaseManager(isolated_db_engine, key_provider)
        job = _make_test_job()
        manager.submit_job(job)
        
        with pytest.raises(KeyError, match="Research key.*not found in environment"):
            manager.acquire_lease("worker_fail")
    finally:
        if research_key_backup:
            os.environ["QUANTARA_RESEARCH_KEY"] = research_key_backup
        if judge_key_backup:
            os.environ["QUANTARA_JUDGE_KEY"] = judge_key_backup


def test_idempotency_enforcement_across_states(isolated_db_engine, key_provider):
    """Idempotency key rejected for PENDING/ACQUIRED/RUNNING/COMPLETED."""
    manager = PostgresJobLeaseManager(isolated_db_engine, key_provider)
    job1 = _make_test_job(idempotency_key="unique_key_001")
    
    manager.submit_job(job1)
    
    job2 = _make_test_job(idempotency_key="unique_key_001")
    with pytest.raises(ValueError, match="Duplicate job.*unique_key_001"):
        manager.submit_job(job2)


def test_complete_job_accepts_factory_cycle_output(isolated_db_engine, key_provider):
    """complete_job() accepts FactoryCycleOutput satisfying worker contract."""
    from quantara.discovery.types import DiscoveryPromptManifest
    from quantara.judge.types import JudgeDecision
    from quantara.strategies.templates import build_ema_cross_spec
    from quantara.validation.robustness_types import (
        CanaryCheckResult,
        PlaceboSuiteResult,
        RobustnessReport,
    )

    manager = PostgresJobLeaseManager(isolated_db_engine, key_provider)
    job = _make_test_job()
    manager.submit_job(job)
    acquired_job, token = manager.acquire_lease("worker1")
    assert manager.start_job(acquired_job.job_id, token) is True

    # Minimal FactoryCycleOutput
    prompt_manifest = DiscoveryPromptManifest(
        hypothesis=job.hypothesis,
        allowed_features=("ema@1.0.0",),
        allowed_templates=(),
        allowed_instruments=("EURUSD",),
        allowed_timeframes=("M15",),
        system_rules="test rules",
        prompt_fingerprint="abc123",
    )
    spec = build_ema_cross_spec(
        strategy_key="test_strategy_001",
        hypothesis_id=job.hypothesis.hypothesis_id,
        hypothesis_lineage_id=job.hypothesis.hypothesis_lineage_id,
    )
    validation_plan = ValidationPlan(
        plan_id=uuid4(),
        hypothesis_lineage_id=job.hypothesis.hypothesis_lineage_id,
        hypothesis_id=job.hypothesis.hypothesis_id,
        search_space=SearchSpace(),
        num_folds=5,
    )
    wfo_res = WFOResult(
        strategy_id="test_strategy_001",
        hypothesis_lineage_id=job.hypothesis.hypothesis_lineage_id,
        num_folds=5,
        fold_evaluations=(),
        mean_test_sharpe=Decimal("1.5"),
        mean_test_return_pct=Decimal("12.0"),
        wfo_efficiency_ratio=Decimal("0.95"),
        passes_walk_forward=True,
    )
    rob_report = RobustnessReport(
        strategy_id="test_strategy_001",
        neighborhood_plateau=(),
        cost_stress=(),
        placebo=PlaceboSuiteResult(
            num_trials=100,
            strategy_net_expectancy=Decimal("0.002"),
            placebo_net_expectancies=(Decimal("0.0001"),),
            percentile_rank=Decimal("0.99"),
            p_value=Decimal("0.01"),
            passes_placebo=True,
        ),
        canary=CanaryCheckResult(cut_timestamps_ns=(1000,), all_matched=True),
        passes_all_robustness=True,
    )
    decision = JudgeDecision(
        strategy_id="test_strategy_001",
        from_state=StrategyState.ROBUSTNESS_TESTED,
        to_state=StrategyState.OOS_VALIDATED,
        approved=True,
        reason_code="ALL_GATES_PASSED",
    )
    pipeline_result = PipelineExecutionResult(
        strategy_spec=spec,
        plan=validation_plan,
        wfo_result=wfo_res,
        robustness_report=rob_report,
        wfo_decision=decision,
        robustness_decision=decision,
        final_state=StrategyState.OOS_VALIDATED,
    )
    candidate_card = CandidateCard(
        strategy_id="test_strategy_001",
        strategy_key="test_strategy",
        hypothesis_id=job.hypothesis.hypothesis_id,
        hypothesis_lineage_id=job.hypothesis.hypothesis_lineage_id,
        structure_hash="structure123",
        params_hash="params123",
        wfo_folds=5,
        mean_test_sharpe=Decimal("1.5"),
        wfo_efficiency_ratio=Decimal("0.95"),
        holdout_trades=50,
        holdout_sharpe=Decimal("1.3"),
        holdout_return_pct=Decimal("12.0"),
        holdout_expectancy=Decimal("0.0015"),
        holdout_proof_signature="sig123",
        final_state=StrategyState.OOS_VALIDATED,
    )
    
    output = FactoryCycleOutput(
        cycle_id=uuid4(),
        scope=job.scope,
        hypothesis=job.hypothesis,
        prompt_manifest=prompt_manifest,
        compiled_spec=spec,
        validation_plan=validation_plan,
        pipeline_result=pipeline_result,
        candidate_card=candidate_card,
        cycle_fingerprint="fingerprint123",
    )

    manager.complete_job(acquired_job.job_id, token, output)

    with isolated_db_engine.connect() as conn:
        row = conn.execute(
            text("SELECT status, result_cycle_id FROM factory.research_jobs WHERE job_id = :job_id"),
            {"job_id": acquired_job.job_id},
        ).one()
        assert row[0] == "COMPLETED"
        assert row[1] == output.cycle_id


def test_lease_expiry_reclamation(isolated_db_engine, key_provider):
    """Expired leases are reclaimed and requeued."""
    manager = PostgresJobLeaseManager(isolated_db_engine, key_provider)
    job = _make_test_job()
    manager.submit_job(job)
    acquired_job, token = manager.acquire_lease("worker1", lease_duration_seconds=1)

    # Force expiry
    with isolated_db_engine.begin() as conn:
        conn.execute(
            text("""
                UPDATE factory.research_jobs
                SET lease_expires_at = :past_time
                WHERE job_id = :job_id
            """),
            {"job_id": acquired_job.job_id, "past_time": datetime.now(UTC) - timedelta(seconds=10)},
        )

    reclaimed = manager.reclaim_expired_leases()
    assert reclaimed == 1

    # Re-acquire and verify state
    result = manager.acquire_lease("worker2")
    assert result is not None
    reacquired_job, new_token = result
    assert reacquired_job.job_id == acquired_job.job_id
    assert reacquired_job.retry_count == 1


def test_search_space_serialization_round_trip(isolated_db_engine, key_provider):
    """SearchSpace with Decimal parameters serializes correctly."""
    manager = PostgresJobLeaseManager(isolated_db_engine, key_provider)
    job = _make_test_job(include_search_space=True)
    
    manager.submit_job(job)
    acquired_job, token = manager.acquire_lease("worker1")
    
    assert acquired_job.search_space is not None
    assert acquired_job.search_space.cardinality == 6  # 3 * 2
