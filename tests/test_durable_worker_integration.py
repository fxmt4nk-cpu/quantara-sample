"""Integration test for PostgreSQL worker durability with full cycle execution.

Tests complete worker lifecycle: submit → acquire → execute → complete → recover.
Requires QUANTARA_TEST_DATABASE_URL to run; skips cleanly when unavailable.
"""

from __future__ import annotations

import os
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError

from quantara.discovery.types import HypothesisRegistration
from quantara.factory.bootstrap import create_durable_worker
from quantara.factory.key_provider import EnvironmentKeyProvider
from quantara.factory.persistence import PostgresJobLeaseManager
from quantara.factory.types import (
    FactoryCycleConfig,
    ResearchJob,
    ResearchScopeManifest,
)
from quantara.market_data import (
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    Timeframe,
    VolumeUnit,
)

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
    
    # Verify factory schema and tables exist
    with engine.connect() as conn:
        result = conn.execute(text(
            "SELECT 1 FROM information_schema.tables WHERE table_schema = 'factory' AND table_name = 'research_jobs'"
        )).scalar()
        if not result:
            pytest.skip("factory.research_jobs not initialized; run migration 001")
        
        result = conn.execute(text(
            "SELECT 1 FROM information_schema.tables WHERE table_schema = 'factory' AND table_name = 'cycle_results'"
        )).scalar()
        if not result:
            pytest.skip("factory.cycle_results not initialized; run migration 001")
    
    yield engine
    engine.dispose()


@pytest.fixture
def key_provider():
    """KeyProvider for test environment."""
    return EnvironmentKeyProvider()


@pytest.fixture(autouse=True)
def clean_tables(isolated_db_engine):
    """Clean factory tables before each test using table-owner role when configured."""
    migrator_url = os.environ.get("QUANTARA_TEST_MIGRATION_URL")
    clean_engine = create_engine(migrator_url, pool_pre_ping=True) if migrator_url else isolated_db_engine
    try:
        with clean_engine.begin() as conn:
            conn.execute(text("TRUNCATE TABLE factory.cycle_results CASCADE"))
            conn.execute(text("TRUNCATE TABLE factory.research_jobs CASCADE"))
    finally:
        if migrator_url:
            clean_engine.dispose()
    yield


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


def _make_test_job_with_empty_holdout() -> ResearchJob:
    """Factory for ResearchJob with empty sealed_holdout_candles (worker-side pattern)."""
    scope = ResearchScopeManifest(
        scope_id=uuid4(),
        target_asset_classes=("forex",),
        allowed_instruments=("EUR/USD",),
        allowed_timeframes=("M15",),
        max_parameters=8,
        max_search_budget=500,
        founder_authorized=True,
    )
    hypothesis = HypothesisRegistration(
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        title="Test Hypothesis",
        description="Minimal test hypothesis for durable worker validation",
        target_asset_classes=("forex",),
        rationale="Test rationale for PostgreSQL durability",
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
    
    train_val_candles = [_make_minimal_candle(bar_start=i * 1_000_000_000_000) for i in range(100)]
    # ADR-15: Holdout candles empty in worker-accessible job
    holdout_candles: list[NormalizedCandle] = []
    
    return ResearchJob(
        job_id=uuid4(),
        idempotency_key=f"test_job_{uuid4()}",
        scope=scope,
        hypothesis=hypothesis,
        config=config,
        instrument=instrument,
        train_and_val_candles=train_val_candles,
        sealed_holdout_candles=holdout_candles,
        search_space=None,
    )


@pytest.mark.slow
def test_durable_worker_full_cycle_with_recovery(isolated_db_engine, key_provider):
    """Full worker lifecycle: submit → acquire → execute → complete → recover.
    
    Proves PostgreSQL worker can:
    1. Submit job
    2. Acquire lease
    3. Execute WFO cycle
    4. Complete with durable output storage
    5. Recover stored output by cycle_id
    """
    manager = PostgresJobLeaseManager(isolated_db_engine, key_provider)
    worker = create_durable_worker(
        worker_id="test_worker_durable",
        database_url=isolated_db_engine.url.render_as_string(hide_password=False),
        key_provider=key_provider,
    )
    
    # 1. Submit job
    job = _make_test_job_with_empty_holdout()
    manager.submit_job(job)
    
    # 2. Worker acquires and executes
    result = worker.process_one_job()
    
    # 3. Verify completion
    assert result is not None
    assert result.cycle_id == job.config.cycle_id
    
    # 4. Verify job marked completed in DB
    with isolated_db_engine.connect() as conn:
        row = conn.execute(
            text("SELECT status, result_cycle_id FROM factory.research_jobs WHERE job_id = :job_id"),
            {"job_id": job.job_id},
        ).one()
        assert row[0] == "COMPLETED"
        assert row[1] == result.cycle_id
    
    # 5. Verify cycle output stored in DB
    with isolated_db_engine.connect() as conn:
        row = conn.execute(
            text("""
                SELECT cycle_id, strategy_id, mean_test_sharpe, final_state
                FROM factory.cycle_results
                WHERE cycle_id = :cycle_id
            """),
            {"cycle_id": result.cycle_id},
        ).one()
        assert row[0] == result.cycle_id
        assert row[1] == result.compiled_spec.strategy_id
        assert row[2] is not None  # mean_test_sharpe stored
        assert row[3] == result.candidate_card.final_state.value
    
    # 6. Test recovery API: get_cycle_result_metadata() returns stored metadata
    metadata = manager.get_cycle_result_metadata(result.cycle_id)
    assert metadata is not None
    assert metadata["cycle_id"] == result.cycle_id
    assert metadata["strategy_id"] == result.compiled_spec.strategy_id
    assert metadata["output_manifest"]["contract"] == "factory-cycle-summary/v1"
    assert metadata["output_manifest"]["cycle_id"] == str(result.cycle_id)
    assert metadata["output_manifest"]["strategy_id"] == result.compiled_spec.strategy_id
    assert metadata["output_manifest"]["mean_test_sharpe"] == str(result.candidate_card.mean_test_sharpe)


def test_cycle_output_storage_prevents_orphan_results(isolated_db_engine, key_provider):
    """Cycle results table enforces foreign key to research_jobs."""
    manager = PostgresJobLeaseManager(isolated_db_engine, key_provider)
    job = _make_test_job_with_empty_holdout()
    manager.submit_job(job)
    
    acquired_job, token = manager.acquire_lease("worker1")
    
    # Attempt to store cycle result for non-existent job fails
    orphan_cycle_id = uuid4()
    with isolated_db_engine.begin() as conn, pytest.raises(IntegrityError):
        conn.execute(
            text("""
                INSERT INTO factory.cycle_results (
                    cycle_id, job_id, output_manifest,
                    strategy_id, hypothesis_id, mean_test_sharpe, holdout_sharpe, final_state
                ) VALUES (
                    :cycle_id, :job_id, :manifest,
                    'test_strat', :hyp_id, 1.0, 0.0, 'READY_FOR_BACKTEST'
                )
            """),
            {
                "cycle_id": orphan_cycle_id,
                "job_id": uuid4(),  # Non-existent job
                "manifest": '{}',
                "hyp_id": uuid4(),
            },
        )
