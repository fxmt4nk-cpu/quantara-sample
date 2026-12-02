"""Unit tests for AlphaFactoryWorker integration with PostgresJobLeaseManager.

Tests the ADR-15 compliant worker execution path WITHOUT requiring database setup:
- Worker executes WFO validation cycle with empty holdout candles
- Holdout evaluation delegated to separate JUDGE enclave service invocation
- FactoryCycleOutput completion path with cycle_id reference
"""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest

from quantara.discovery.types import HypothesisRegistration
from quantara.factory.cycle import AlphaFactoryCycleRunner
from quantara.factory.types import (
    FactoryCycleConfig,
    JobStatus,
    ResearchJob,
    ResearchScopeManifest,
)
from quantara.factory.worker import AlphaFactoryWorker, JobLeaseManager
from quantara.market_data import InstrumentSpecification, NormalizedCandle, ProductType, Timeframe, VolumeUnit


# Test keys for isolated environment
TEST_RESEARCH_KEY = "a" * 64  # 32 bytes hex
TEST_JUDGE_KEY = "b" * 64  # 32 bytes hex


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
        description="Minimal test hypothesis for worker validation",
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
        sealed_holdout_candles=holdout_candles,  # Empty per ADR-15
        search_space=None,
    )


@pytest.mark.slow
def test_worker_executes_wfo_without_holdout_data():
    """Worker executes WFO validation cycle when sealed_holdout_candles is empty (ADR-15).
    
    This is a slow integration test (~10-20s) as it runs full WFO validation.
    """
    lease_manager = JobLeaseManager()
    cycle_runner = AlphaFactoryCycleRunner()
    worker = AlphaFactoryWorker(
        worker_id="test_worker",
        lease_manager=lease_manager,
        cycle_runner=cycle_runner,
        task_timeout_seconds=120.0,  # Allow sufficient time for WFO
    )
    
    job = _make_test_job_with_empty_holdout()
    lease_manager.submit_job(job)
    
    # Worker acquires and executes job with empty holdout
    result = worker.process_one_job()
    
    # Verify WFO cycle completed without holdout evaluation
    assert result is not None
    assert result.cycle_id == job.config.cycle_id
    assert result.candidate_card.holdout_trades == 0  # No holdout execution
    assert result.candidate_card.holdout_sharpe == Decimal("0")
    
    # Job marked completed with cycle_id reference
    completed_job = lease_manager.get_job(job.job_id)
    assert completed_job is not None
    assert completed_job.status == JobStatus.COMPLETED
    assert completed_job.result is not None
    assert completed_job.result.cycle_id == result.cycle_id


@pytest.mark.slow
def test_run_cycle_with_none_holdout_candles():
    """run_cycle() accepts None for sealed_holdout_candles and skips holdout evaluation.
    
    This is a slow integration test (~10-20s) as it runs full WFO validation.
    """
    runner = AlphaFactoryCycleRunner()
    job = _make_test_job_with_empty_holdout()
    
    output = runner.run_cycle(
        scope=job.scope,
        hypothesis=job.hypothesis,
        config=job.config,
        train_and_val_candles=job.train_and_val_candles,
        sealed_holdout_candles=None,  # Explicit None
        instrument=job.instrument,
        search_space=None,
    )
    
    assert output.cycle_id == job.config.cycle_id
    assert output.candidate_card.holdout_trades == 0
    assert output.candidate_card.holdout_sharpe == Decimal("0")
    # WFO validation still executed
    assert output.pipeline_result.wfo_result.num_folds >= 5
    assert output.pipeline_result.wfo_result.total_test_trades >= 0


@pytest.mark.slow
def test_run_cycle_with_empty_holdout_candles():
    """run_cycle() accepts empty list for sealed_holdout_candles and skips holdout evaluation.
    
    This is a slow integration test (~10-20s) as it runs full WFO validation.
    """
    runner = AlphaFactoryCycleRunner()
    job = _make_test_job_with_empty_holdout()
    
    output = runner.run_cycle(
        scope=job.scope,
        hypothesis=job.hypothesis,
        config=job.config,
        train_and_val_candles=job.train_and_val_candles,
        sealed_holdout_candles=[],  # Empty list
        instrument=job.instrument,
        search_space=None,
    )
    
    assert output.cycle_id == job.config.cycle_id
    assert output.candidate_card.holdout_trades == 0
    # WFO validation still executed
    assert output.pipeline_result.wfo_result.num_folds >= 5
    assert output.pipeline_result.wfo_result.total_test_trades >= 0


def test_run_cycle_requires_instrument_parameter():
    """run_cycle() raises ValueError when instrument is None."""
    runner = AlphaFactoryCycleRunner()
    job = _make_test_job_with_empty_holdout()
    
    with pytest.raises(ValueError, match="instrument parameter is required"):
        runner.run_cycle(
            scope=job.scope,
            hypothesis=job.hypothesis,
            config=job.config,
            train_and_val_candles=job.train_and_val_candles,
            sealed_holdout_candles=None,
            instrument=None,  # Invalid
            search_space=None,
        )
