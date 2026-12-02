"""PostgreSQL-backed worker persistence with holdout isolation and summary-only results."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Engine, text
from sqlalchemy.exc import IntegrityError

from quantara.discovery.types import HypothesisRegistration
from quantara.factory.key_provider import KeyProvider
from quantara.factory.types import (
    FactoryCycleConfig,
    FactoryCycleOutput,
    JobStatus,
    ResearchJob,
    ResearchScopeManifest,
)
from quantara.market_data import InstrumentSpecification, NormalizedCandle
from quantara.validation.types import ParameterRange, SearchSpace

__all__ = ["PostgresJobLeaseManager", "serialize_research_job_for_worker"]


def _serialize_cycle_result_summary(output: FactoryCycleOutput) -> dict[str, object]:
    """Serialize the documented summary contract, not a recoverable FactoryCycleOutput."""
    return {
        "contract": "factory-cycle-summary/v1",
        "cycle_id": str(output.cycle_id),
        "scope": {
            "scope_id": str(output.scope.scope_id),
            "target_asset_classes": list(output.scope.target_asset_classes),
            "allowed_instruments": list(output.scope.allowed_instruments),
            "allowed_timeframes": list(output.scope.allowed_timeframes),
            "max_parameters": output.scope.max_parameters,
            "max_search_budget": output.scope.max_search_budget,
            "min_wfo_folds": output.scope.min_wfo_folds,
            "min_placebo_trials": output.scope.min_placebo_trials,
            "founder_authorized": output.scope.founder_authorized,
            "scope_signature": output.scope.scope_signature,
        },
        "hypothesis": {
            "hypothesis_id": str(output.hypothesis.hypothesis_id),
            "hypothesis_lineage_id": str(output.hypothesis.hypothesis_lineage_id),
            "title": output.hypothesis.title,
            "description": output.hypothesis.description,
            "target_asset_classes": list(output.hypothesis.target_asset_classes),
            "rationale": output.hypothesis.rationale,
            "author": output.hypothesis.author,
        },
        "strategy_id": output.compiled_spec.strategy_id,
        "strategy_key": output.compiled_spec.strategy_key,
        "mean_test_sharpe": str(output.candidate_card.mean_test_sharpe),
        "holdout_sharpe": str(output.candidate_card.holdout_sharpe),
        "holdout_trades": output.candidate_card.holdout_trades,
        "wfo_folds": output.candidate_card.wfo_folds,
        "final_state": output.candidate_card.final_state.value,
        "cycle_fingerprint": output.cycle_fingerprint,
    }


def _candle_to_dict(candle: NormalizedCandle) -> dict[str, Any]:
    """Serialize NormalizedCandle to JSON-compatible dict."""
    return {
        "instrument_id": str(candle.instrument_id),
        "specification_id": str(candle.specification_id),
        "source_id": str(candle.source_id),
        "mapping_id": str(candle.mapping_id),
        "run_id": str(candle.run_id),
        "timeframe": candle.timeframe.value,
        "bar_start_ns": candle.bar_start_ns,
        "bar_end_ns": candle.bar_end_ns,
        "open": str(candle.open),
        "high": str(candle.high),
        "low": str(candle.low),
        "close": str(candle.close),
        "volume": str(candle.volume) if candle.volume is not None else None,
        "volume_unit": candle.volume_unit.value if candle.volume_unit else None,
        "provider_sequence": candle.provider_sequence,
        "provider_record_id": candle.provider_record_id,
        "availability_time": candle.availability_time.isoformat(),
        "ingestion_time": candle.ingestion_time.isoformat(),
    }


def _dict_to_candle(d: dict[str, Any]) -> NormalizedCandle:
    """Deserialize NormalizedCandle from dict."""
    from quantara.market_data import Timeframe, VolumeUnit

    return NormalizedCandle(
        instrument_id=UUID(d["instrument_id"]),
        specification_id=UUID(d["specification_id"]),
        source_id=UUID(d["source_id"]),
        mapping_id=UUID(d["mapping_id"]),
        run_id=UUID(d["run_id"]),
        timeframe=Timeframe(d["timeframe"]),
        bar_start_ns=d["bar_start_ns"],
        bar_end_ns=d["bar_end_ns"],
        open=Decimal(d["open"]),
        high=Decimal(d["high"]),
        low=Decimal(d["low"]),
        close=Decimal(d["close"]),
        volume=Decimal(d["volume"]) if d.get("volume") else None,
        volume_unit=VolumeUnit(d["volume_unit"]) if d.get("volume_unit") else None,
        provider_sequence=d.get("provider_sequence"),
        provider_record_id=d.get("provider_record_id"),
        availability_time=datetime.fromisoformat(d["availability_time"]),
        ingestion_time=datetime.fromisoformat(d["ingestion_time"]),
    )


def serialize_research_job_for_worker(job: ResearchJob) -> dict[str, Any]:
    """Serialize ResearchJob to database-ready dict WITHOUT sealed holdout candles.
    
    Holdout candles are excluded from worker-accessible storage per ADR-15.
    Holdout execution must occur via separate JUDGE enclave service call.
    """
    scope_dict = {
        "scope_id": str(job.scope.scope_id),
        "target_asset_classes": list(job.scope.target_asset_classes),
        "allowed_instruments": list(job.scope.allowed_instruments),
        "allowed_timeframes": list(job.scope.allowed_timeframes),
        "max_parameters": job.scope.max_parameters,
        "max_search_budget": job.scope.max_search_budget,
        "min_wfo_folds": job.scope.min_wfo_folds,
        "min_placebo_trials": job.scope.min_placebo_trials,
        "founder_authorized": job.scope.founder_authorized,
        "scope_signature": job.scope.scope_signature,
    }

    hypothesis_dict = {
        "hypothesis_id": str(job.hypothesis.hypothesis_id),
        "hypothesis_lineage_id": str(job.hypothesis.hypothesis_lineage_id),
        "title": job.hypothesis.title,
        "description": job.hypothesis.description,
        "target_asset_classes": list(job.hypothesis.target_asset_classes),
        "rationale": job.hypothesis.rationale,
        "author": job.hypothesis.author,
    }

    config_dict = {
        "cycle_id": str(job.config.cycle_id),
        "seed": job.config.seed,
        "partition_epoch": job.config.partition_epoch,
        "code_commit_hash": job.config.code_commit_hash,
        "dataset_manifest_hash": job.config.dataset_manifest_hash,
        "research_key_id": job.config.research_key_id,
        "judge_key_id": job.config.judge_key_id,
        "allow_test_shortfall": job.config.allow_test_shortfall,
    }

    instrument_dict = {
        "specification_id": str(job.instrument.specification_id),
        "product_type": job.instrument.product_type.value,
        "base": job.instrument.base,
        "quote": job.instrument.quote,
        "venue": job.instrument.venue,
        "tick_size": str(job.instrument.tick_size),
        "contract_multiplier": str(job.instrument.contract_multiplier),
        "volume_unit": job.instrument.volume_unit.value,
        "calendar_version": job.instrument.calendar_version,
        "effective_start": job.instrument.effective_start.isoformat(),
        "effective_end": job.instrument.effective_end.isoformat() if job.instrument.effective_end else None,
        "commission_per_lot": str(job.instrument.commission_per_lot),
        "commission_type": job.instrument.commission_type,
    }

    search_space_dict = None
    if job.search_space:
        search_space_dict = {
            "parameters": [
                {
                    "name": p.name,
                    "values": [str(v) if isinstance(v, Decimal) else v for v in p.values],
                }
                for p in job.search_space.parameters
            ]
        }

    # CRITICAL: Holdout candle count persisted for verification, but NOT the candles themselves
    holdout_metadata = {
        "candle_count": len(job.sealed_holdout_candles),
        "partition_epoch": job.config.partition_epoch,
    }

    return {
        "job_id": job.job_id,
        "idempotency_key": job.idempotency_key,
        "status": job.status.value,
        "worker_id": job.worker_id,
        "lease_token": job.lease_token,
        "lease_expires_at": job.lease_expires_at,
        "heartbeat_at": job.heartbeat_at,
        "retry_count": job.retry_count,
        "max_retries": job.max_retries,
        "error_message": job.error_message,
        "result_cycle_id": job.result.cycle_id if job.result else None,
        "created_at": job.created_at,
        "completed_at": job.completed_at,
        "scope_manifest": scope_dict,
        "hypothesis_manifest": hypothesis_dict,
        "config_manifest": config_dict,
        "instrument_spec": instrument_dict,
        "train_val_candles": [_candle_to_dict(c) for c in job.train_and_val_candles],
        "holdout_metadata": holdout_metadata,  # Metadata only, not candles
        "search_space": search_space_dict,
    }


def _deserialize_partial_job(row: dict[str, Any], key_provider: KeyProvider) -> ResearchJob:
    """Reconstruct ResearchJob from database row with runtime key injection.
    
    Returns job with empty sealed_holdout_candles per ADR-15.
    Worker executes through WFO/SENTINEL; holdout execution via separate JUDGE service.
    """
    from quantara.market_data import ProductType, VolumeUnit

    scope_data = row["scope_manifest"]
    scope = ResearchScopeManifest(
        scope_id=UUID(scope_data["scope_id"]),
        target_asset_classes=tuple(scope_data["target_asset_classes"]),
        allowed_instruments=tuple(scope_data["allowed_instruments"]),
        allowed_timeframes=tuple(scope_data["allowed_timeframes"]),
        max_parameters=scope_data["max_parameters"],
        max_search_budget=scope_data["max_search_budget"],
        min_wfo_folds=scope_data["min_wfo_folds"],
        min_placebo_trials=scope_data["min_placebo_trials"],
        founder_authorized=scope_data["founder_authorized"],
        scope_signature=scope_data["scope_signature"],
    )

    hyp_data = row["hypothesis_manifest"]
    hypothesis = HypothesisRegistration(
        hypothesis_id=UUID(hyp_data["hypothesis_id"]),
        hypothesis_lineage_id=UUID(hyp_data["hypothesis_lineage_id"]),
        title=hyp_data["title"],
        description=hyp_data["description"],
        target_asset_classes=tuple(hyp_data["target_asset_classes"]),
        rationale=hyp_data["rationale"],
        author=hyp_data["author"],
    )

    config_data = row["config_manifest"]
    # Resolve keys at runtime via KeyProvider with ID validation
    research_key, judge_key = key_provider.resolve_keys(
        config_data["research_key_id"], config_data["judge_key_id"]
    )

    config = FactoryCycleConfig(
        cycle_id=UUID(config_data["cycle_id"]),
        seed=config_data["seed"],
        partition_epoch=config_data["partition_epoch"],
        code_commit_hash=config_data["code_commit_hash"],
        dataset_manifest_hash=config_data["dataset_manifest_hash"],
        research_signing_key=research_key,
        judge_enclave_key=judge_key,
        research_key_id=config_data["research_key_id"],
        judge_key_id=config_data["judge_key_id"],
        allow_test_shortfall=config_data["allow_test_shortfall"],
    )

    inst_data = row["instrument_spec"]
    instrument = InstrumentSpecification(
        specification_id=UUID(inst_data["specification_id"]),
        product_type=ProductType(inst_data["product_type"]),
        base=inst_data["base"],
        quote=inst_data["quote"],
        venue=inst_data["venue"],
        tick_size=Decimal(inst_data["tick_size"]),
        contract_multiplier=Decimal(inst_data["contract_multiplier"]),
        volume_unit=VolumeUnit(inst_data["volume_unit"]),
        calendar_version=inst_data["calendar_version"],
        effective_start=datetime.fromisoformat(inst_data["effective_start"]),
        effective_end=datetime.fromisoformat(inst_data["effective_end"]) if inst_data.get("effective_end") else None,
        commission_per_lot=Decimal(inst_data["commission_per_lot"]),
        commission_type=inst_data["commission_type"],
    )

    train_val_candles = [_dict_to_candle(c) for c in row["train_val_candles"]]

    # Holdout candles empty per ADR-15 — worker cannot access
    # Holdout execution delegated to separate HoldoutEnclaveService call
    holdout_candles: list[NormalizedCandle] = []

    search_space = None
    if row.get("search_space"):
        ss_data = row["search_space"]
        parameters = tuple(
            ParameterRange(
                name=p["name"],
                values=tuple(Decimal(v) if isinstance(v, str) and "." in v else v for v in p["values"]),
            )
            for p in ss_data["parameters"]
        )
        search_space = SearchSpace(parameters=parameters)

    return ResearchJob(
        job_id=row["job_id"],
        idempotency_key=row["idempotency_key"],
        scope=scope,
        hypothesis=hypothesis,
        config=config,
        instrument=instrument,
        train_and_val_candles=train_val_candles,
        sealed_holdout_candles=holdout_candles,  # Empty per ADR-15
        search_space=search_space,
        status=JobStatus(row["status"]),
        worker_id=row["worker_id"],
        lease_token=row["lease_token"],
        lease_expires_at=row["lease_expires_at"],
        heartbeat_at=row["heartbeat_at"],
        retry_count=row["retry_count"],
        max_retries=row["max_retries"],
        error_message=row["error_message"],
        result=None,
        created_at=row["created_at"],
        completed_at=row["completed_at"],
    )


class PostgresJobLeaseManager:
    """Durable job registry with holdout isolation, runtime keys, and transactional leases."""

    def __init__(self, engine: Engine, key_provider: KeyProvider) -> None:
        self.engine = engine
        self.key_provider = key_provider

    def submit_job(self, job: ResearchJob) -> UUID:
        """Register a new research job WITHOUT persisting sealed holdout candles."""
        serialized = serialize_research_job_for_worker(job)

        try:
            with self.engine.begin() as conn:
                conn.execute(
                    text("""
                        INSERT INTO factory.research_jobs (
                            job_id, idempotency_key, status, worker_id, lease_token,
                            lease_expires_at, heartbeat_at, retry_count, max_retries,
                            error_message, result_cycle_id, created_at, completed_at,
                            scope_manifest, hypothesis_manifest, config_manifest,
                            instrument_spec, train_val_candles, holdout_metadata, search_space
                        ) VALUES (
                            :job_id, :idempotency_key, :status, :worker_id, :lease_token,
                            :lease_expires_at, :heartbeat_at, :retry_count, :max_retries,
                            :error_message, :result_cycle_id, :created_at, :completed_at,
                            CAST(:scope_manifest AS jsonb), CAST(:hypothesis_manifest AS jsonb), CAST(:config_manifest AS jsonb),
                            CAST(:instrument_spec AS jsonb), CAST(:train_val_candles AS jsonb), CAST(:holdout_metadata AS jsonb),
                            CAST(:search_space AS jsonb)
                        )
                    """),
                    {
                        **serialized,
                        "scope_manifest": json.dumps(serialized["scope_manifest"]),
                        "hypothesis_manifest": json.dumps(serialized["hypothesis_manifest"]),
                        "config_manifest": json.dumps(serialized["config_manifest"]),
                        "instrument_spec": json.dumps(serialized["instrument_spec"]),
                        "train_val_candles": json.dumps(serialized["train_val_candles"]),
                        "holdout_metadata": json.dumps(serialized["holdout_metadata"]),
                        "search_space": json.dumps(serialized["search_space"]) if serialized["search_space"] else None,
                    },
                )
            return job.job_id
        except IntegrityError as e:
            if "idempotency_key" in str(e):
                with self.engine.connect() as conn:
                    row = conn.execute(
                        text("""
                            SELECT job_id, status
                            FROM factory.research_jobs
                            WHERE idempotency_key = :key
                        """),
                        {"key": job.idempotency_key},
                    ).one()
                    existing_id, status = row
                    if status in {"PENDING", "ACQUIRED", "RUNNING", "COMPLETED"}:
                        raise ValueError(
                            f"Duplicate job: Idempotency key '{job.idempotency_key}' "
                            f"is already active or completed (job_id={existing_id})."
                        ) from e
            raise

    def acquire_lease(
        self, worker_id: str, lease_duration_seconds: int = 60
    ) -> tuple[ResearchJob, UUID] | None:
        """Acquire lease and reconstruct job with runtime keys.
        
        Returns job with empty sealed_holdout_candles. Worker executes through WFO;
        holdout execution remains separate JUDGE enclave service call per ADR-15.
        """
        self.reclaim_expired_leases()

        now = datetime.now(UTC)
        expires_at = now + timedelta(seconds=lease_duration_seconds)
        lease_token = uuid4()

        with self.engine.begin() as conn:
            result = conn.execute(
                text("""
                    UPDATE factory.research_jobs
                    SET status = 'ACQUIRED',
                        worker_id = :worker_id,
                        lease_token = :lease_token,
                        lease_expires_at = :expires_at,
                        heartbeat_at = :now
                    WHERE job_id = (
                        SELECT job_id
                        FROM factory.research_jobs
                        WHERE status = 'PENDING'
                        ORDER BY created_at
                        FOR UPDATE SKIP LOCKED
                        LIMIT 1
                    )
                    RETURNING 
                        job_id, idempotency_key, status, worker_id, lease_token,
                        lease_expires_at, heartbeat_at, retry_count, max_retries,
                        error_message, result_cycle_id, created_at, completed_at,
                        scope_manifest, hypothesis_manifest, config_manifest,
                        instrument_spec, train_val_candles, holdout_metadata, search_space
                """),
                {
                    "worker_id": worker_id,
                    "lease_token": lease_token,
                    "expires_at": expires_at,
                    "now": now,
                },
            ).one_or_none()

            if result is None:
                return None

            row = dict(result._mapping)
            job = _deserialize_partial_job(row, self.key_provider)
            
            return job, lease_token

    def start_job(self, job_id: UUID, lease_token: UUID) -> bool:
        """Persist RUNNING only for a currently valid acquired lease."""
        now = datetime.now(UTC)
        with self.engine.begin() as conn:
            result = conn.execute(
                text("""
                    UPDATE factory.research_jobs
                    SET status = 'RUNNING', heartbeat_at = :now
                    WHERE job_id = :job_id
                      AND lease_token = :lease_token
                      AND status = 'ACQUIRED'
                      AND lease_expires_at >= :now
                """),
                {"job_id": job_id, "lease_token": lease_token, "now": now},
            )
            return result.rowcount > 0

    def renew_lease(self, job_id: UUID, lease_token: UUID, extend_seconds: int = 60) -> bool:
        """Heartbeat to renew an active lease."""
        now = datetime.now(UTC)
        expires_at = now + timedelta(seconds=extend_seconds)

        with self.engine.begin() as conn:
            result = conn.execute(
                text("""
                    UPDATE factory.research_jobs
                    SET heartbeat_at = :now,
                        lease_expires_at = :expires_at
                    WHERE job_id = :job_id
                      AND lease_token = :lease_token
                      AND status IN ('ACQUIRED', 'RUNNING')
                      AND lease_expires_at >= :now
                """),
                {
                    "job_id": job_id,
                    "lease_token": lease_token,
                    "now": now,
                    "expires_at": expires_at,
                },
            )
            return result.rowcount > 0

    def complete_job(self, job_id: UUID, lease_token: UUID, result: FactoryCycleOutput) -> None:
        """Complete a job and persist its summary metadata."""
        now = datetime.now(UTC)
        
        summary_manifest = _serialize_cycle_result_summary(result)

        with self.engine.begin() as conn:
            # Update job status
            update_result = conn.execute(
                text("""
                    UPDATE factory.research_jobs
                    SET status = 'COMPLETED',
                        result_cycle_id = :result_cycle_id,
                        completed_at = :now,
                        lease_token = NULL,
                        lease_expires_at = NULL
                    WHERE job_id = :job_id
                      AND lease_token = :lease_token
                      AND status = 'RUNNING'
                      AND lease_expires_at >= :now
                """),
                {
                    "job_id": job_id,
                    "lease_token": lease_token,
                    "result_cycle_id": result.cycle_id,
                    "now": now,
                },
            )
            if update_result.rowcount == 0:
                raise PermissionError(f"Invalid lease token for job {job_id}")
            
            # Store the versioned cycle summary for metadata recovery
            conn.execute(
                text("""
                    INSERT INTO factory.cycle_results (
                        cycle_id, job_id, output_manifest,
                        strategy_id, hypothesis_id, mean_test_sharpe, holdout_sharpe, final_state
                    ) VALUES (
                        :cycle_id, :job_id, CAST(:output_manifest AS jsonb),
                        :strategy_id, :hypothesis_id, :mean_test_sharpe, :holdout_sharpe, :final_state
                    )
                """),
                {
                    "cycle_id": result.cycle_id,
                    "job_id": job_id,
                    "output_manifest": json.dumps(summary_manifest),
                    "strategy_id": result.compiled_spec.strategy_id,
                    "hypothesis_id": result.hypothesis.hypothesis_id,
                    "mean_test_sharpe": result.candidate_card.mean_test_sharpe,
                    "holdout_sharpe": result.candidate_card.holdout_sharpe,
                    "final_state": result.candidate_card.final_state.value,
                },
            )
    
    def get_cycle_result_metadata(self, cycle_id: UUID) -> dict[str, Any] | None:
        """Read the persisted summary metadata; this cannot reconstruct FactoryCycleOutput."""
        with self.engine.connect() as conn:
            row = conn.execute(
                text("""
                    SELECT output_manifest, strategy_id, mean_test_sharpe, 
                           holdout_sharpe, final_state, stored_at
                    FROM factory.cycle_results
                    WHERE cycle_id = :cycle_id
                """),
                {"cycle_id": cycle_id},
            ).one_or_none()
            
            if row is None:
                return None
            
            return {
                "cycle_id": cycle_id,
                "output_manifest": row[0],
                "strategy_id": row[1],
                "mean_test_sharpe": row[2],
                "holdout_sharpe": row[3],
                "final_state": row[4],
                "stored_at": row[5],
            }
    
    def fail_job(
        self,
        job_id: UUID,
        lease_token: UUID,
        error: str,
        is_retryable: bool = True,
    ) -> None:
        """Record job failure with bounded retries."""
        now = datetime.now(UTC)

        with self.engine.begin() as conn:
            row = conn.execute(
                text("""
                    SELECT retry_count, max_retries
                    FROM factory.research_jobs
                    WHERE job_id = :job_id
                      AND lease_token = :lease_token
                      AND status IN ('ACQUIRED', 'RUNNING')
                      AND lease_expires_at >= :now
                    FOR UPDATE
                """),
                {"job_id": job_id, "lease_token": lease_token, "now": now},
            ).one_or_none()

            if row is None:
                raise PermissionError(f"Invalid lease token for job {job_id}")

            retry_count, max_retries = row
            new_retry_count = retry_count + 1

            if not is_retryable or new_retry_count >= max_retries:
                conn.execute(
                    text("""
                        UPDATE factory.research_jobs
                        SET status = 'FAILED',
                            error_message = :error,
                            retry_count = :new_retry_count,
                            completed_at = :now,
                            lease_token = NULL,
                            lease_expires_at = NULL
                        WHERE job_id = :job_id
                          AND lease_token = :lease_token
                          AND status IN ('ACQUIRED', 'RUNNING')
                          AND lease_expires_at >= :now
                    """),
                    {
                        "job_id": job_id,
                        "lease_token": lease_token,
                        "error": error,
                        "new_retry_count": new_retry_count,
                        "now": now,
                    },
                )
            else:
                conn.execute(
                    text("""
                        UPDATE factory.research_jobs
                        SET status = 'PENDING',
                            error_message = :error,
                            retry_count = :new_retry_count,
                            worker_id = NULL,
                            lease_token = NULL,
                            lease_expires_at = NULL
                        WHERE job_id = :job_id
                          AND lease_token = :lease_token
                          AND status IN ('ACQUIRED', 'RUNNING')
                          AND lease_expires_at >= :now
                    """),
                    {
                        "job_id": job_id,
                        "lease_token": lease_token,
                        "error": error,
                        "new_retry_count": new_retry_count,
                        "now": now,
                    },
                )

    def reclaim_expired_leases(self) -> int:
        """Reclaim expired leases for crash recovery."""
        now = datetime.now(UTC)

        with self.engine.begin() as conn:
            result = conn.execute(
                text("""
                    WITH expired_jobs AS (
                        SELECT job_id, retry_count, max_retries, worker_id
                        FROM factory.research_jobs
                        WHERE status IN ('ACQUIRED', 'RUNNING')
                          AND lease_expires_at < :now
                        FOR UPDATE
                    )
                    UPDATE factory.research_jobs rj
                    SET status = CASE
                            WHEN ej.retry_count + 1 >= ej.max_retries THEN 'FAILED'
                            ELSE 'PENDING'
                        END,
                        retry_count = ej.retry_count + 1,
                        error_message = CASE
                            WHEN ej.retry_count + 1 >= ej.max_retries
                                THEN 'Job lease expired; max retries (' || ej.max_retries || ') exhausted.'
                            ELSE 'Lease expired from worker ' || COALESCE(ej.worker_id, 'unknown') || '; requeued.'
                        END,
                        completed_at = CASE
                            WHEN ej.retry_count + 1 >= ej.max_retries THEN :now
                            ELSE NULL
                        END,
                        worker_id = CASE
                            WHEN ej.retry_count + 1 < ej.max_retries THEN NULL
                            ELSE rj.worker_id
                        END,
                        lease_token = NULL,
                        lease_expires_at = NULL
                    FROM expired_jobs ej
                    WHERE rj.job_id = ej.job_id
                    RETURNING rj.job_id
                """),
                {"now": now},
            )
            return result.rowcount
