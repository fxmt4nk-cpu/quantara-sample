"""SQLAlchemy repository for Phase 3B ingestion runs and page evidence."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from quantara.datasets import DatasetPublication, ParquetCandleStore, publish_candle_dataset
from quantara.ingestion.errors import IngestionError, IngestionErrorCategory
from quantara.ingestion.protocols import MappingResolution
from quantara.market_data import InstrumentMapping, NormalizedCandle
from quantara.object_store import ObjectConflictError, ObjectIntegrityError


@dataclass(frozen=True)
class IngestionRun:
    run_id: UUID
    status: str
    manifest_id: UUID | None = None


@dataclass(frozen=True)
class StoredCheckpoint:
    request_key: str
    page_number: int
    cursor_in: str | None
    cursor_out: str | None
    page_sha256: str
    coverage_start: datetime
    coverage_end: datetime
    checkpointed_at: datetime


class SQLAlchemyIngestionRepository:
    """Use short explicit transactions for each durable run/attempt/checkpoint step."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def resolve_mappings(
        self,
        source_id: UUID,
        instrument_id: UUID,
        start_time: datetime,
        end_time: datetime,
    ) -> tuple[MappingResolution, ...]:
        try:
            with self.engine.connect() as connection:
                rows = connection.execute(
                    text(
                        """
                        SELECT id, instrument_id, source_id, provider_symbol, valid_from, valid_to
                        FROM market.instrument_provider_mappings
                        WHERE source_id = :source_id
                          AND instrument_id = :instrument_id
                          AND valid_from < :end_time
                          AND (valid_to IS NULL OR valid_to > :start_time)
                        ORDER BY valid_from, id
                        """
                    ),
                    {
                        "source_id": source_id,
                        "instrument_id": instrument_id,
                        "start_time": start_time,
                        "end_time": end_time,
                    },
                ).all()
            return tuple(
                MappingResolution(
                    mapping=InstrumentMapping(
                        mapping_id=row.id,
                        instrument_id=row.instrument_id,
                        source_id=row.source_id,
                        provider_symbol=row.provider_symbol,
                        effective_start=row.valid_from,
                        effective_end=row.valid_to,
                    ),
                    valid_from=row.valid_from,
                    valid_to=row.valid_to,
                )
                for row in rows
            )
        except SQLAlchemyError as error:
            raise IngestionError(
                IngestionErrorCategory.DATABASE_ERROR, "mapping lookup failed"
            ) from error

    def start_or_resume_run(
        self,
        source_id: UUID,
        idempotency_key: str,
        availability_time: datetime,
    ) -> IngestionRun:
        try:
            with self.engine.begin() as connection:
                connection.execute(
                    text(
                        """
                        INSERT INTO market.ingestion_runs (
                            source_id, idempotency_key, status, availability_time
                        ) VALUES (:source_id, :idempotency_key, 'started', :availability_time)
                        ON CONFLICT (source_id, idempotency_key) DO NOTHING
                        """
                    ),
                    {
                        "source_id": source_id,
                        "idempotency_key": idempotency_key,
                        "availability_time": availability_time,
                    },
                )
                row = connection.execute(
                    text(
                        """
                        SELECT id, status FROM market.ingestion_runs
                        WHERE source_id = :source_id AND idempotency_key = :idempotency_key
                        FOR UPDATE
                        """
                    ),
                    {"source_id": source_id, "idempotency_key": idempotency_key},
                ).one()
                if row.status in {"failed", "partial"}:
                    connection.execute(
                        text(
                            """
                            UPDATE market.ingestion_runs
                            SET status = 'started', started_at = :started_at,
                                finished_at = NULL, error_summary = NULL
                            WHERE id = :run_id
                            """
                        ),
                        {"run_id": row.id, "started_at": availability_time},
                    )
                    return IngestionRun(run_id=row.id, status="started")
                if row.status == "completed":
                    manifest_id = connection.execute(
                        text(
                            """
                            SELECT id FROM market.dataset_manifests
                            WHERE ingestion_run_id = :run_id AND status = 'available'
                            ORDER BY created_at DESC, id DESC LIMIT 1
                            """
                        ),
                        {"run_id": row.id},
                    ).scalar_one_or_none()
                    if manifest_id is None:
                        raise IngestionError(
                            IngestionErrorCategory.DATABASE_ERROR,
                            "completed ingestion run has no available dataset manifest",
                        )
                    return IngestionRun(
                        run_id=row.id,
                        status="completed",
                        manifest_id=manifest_id,
                    )
                return IngestionRun(run_id=row.id, status=row.status)
        except SQLAlchemyError as error:
            raise IngestionError(
                IngestionErrorCategory.DATABASE_ERROR, "ingestion run creation failed"
            ) from error

    def checkpoints(self, run_id: UUID, request_key: str) -> tuple[StoredCheckpoint, ...]:
        try:
            with self.engine.connect() as connection:
                rows = connection.execute(
                    text(
                        """
                        SELECT request_key, page_number, cursor_in_redacted,
                               cursor_out_redacted, page_sha256, coverage_start,
                               coverage_end, checkpointed_at
                        FROM market.ingestion_checkpoints
                        WHERE ingestion_run_id = :run_id AND request_key = :request_key
                        ORDER BY page_number
                        """
                    ),
                    {"run_id": run_id, "request_key": request_key},
                ).all()
            return tuple(
                StoredCheckpoint(
                    request_key=row.request_key,
                    page_number=row.page_number,
                    cursor_in=row.cursor_in_redacted,
                    cursor_out=row.cursor_out_redacted,
                    page_sha256=row.page_sha256,
                    coverage_start=row.coverage_start,
                    coverage_end=row.coverage_end,
                    checkpointed_at=row.checkpointed_at,
                )
                for row in rows
            )
        except SQLAlchemyError as error:
            raise IngestionError(
                IngestionErrorCategory.CHECKPOINT_ERROR, "checkpoint lookup failed"
            ) from error

    def record_page(
        self,
        run_id: UUID,
        checkpoint: StoredCheckpoint,
        *,
        attempt_started_at: datetime,
        received_count: int,
        accepted_count: int,
        rejected_count: int,
    ) -> int:
        try:
            with self.engine.begin() as connection:
                status = connection.execute(
                    text("SELECT status FROM market.ingestion_runs WHERE id = :run_id FOR UPDATE"),
                    {"run_id": run_id},
                ).scalar_one_or_none()
                if status != "started":
                    raise IngestionError(
                        IngestionErrorCategory.CHECKPOINT_ERROR,
                        "page evidence can only be recorded for a started ingestion run",
                    )
                attempt_number = int(
                    connection.execute(
                        text(
                            """
                        SELECT COALESCE(MAX(attempt_number), 0) + 1
                        FROM market.ingestion_attempts
                        WHERE ingestion_run_id = :run_id
                        """
                        ),
                        {"run_id": run_id},
                    ).scalar_one()
                )
                connection.execute(
                    text(
                        """
                        INSERT INTO market.ingestion_attempts (
                            ingestion_run_id, attempt_number, started_at, finished_at,
                            status, received_count, accepted_count, rejected_count
                        ) VALUES (
                            :run_id, :attempt_number, :started_at, :finished_at,
                            'completed', :received_count, :accepted_count, :rejected_count
                        )
                        """
                    ),
                    {
                        "run_id": run_id,
                        "attempt_number": attempt_number,
                        "started_at": attempt_started_at,
                        "finished_at": checkpoint.checkpointed_at,
                        "received_count": received_count,
                        "accepted_count": accepted_count,
                        "rejected_count": rejected_count,
                    },
                )
                connection.execute(
                    text(
                        """
                        INSERT INTO market.ingestion_checkpoints (
                            ingestion_run_id, request_key, page_number,
                            cursor_in_redacted, cursor_out_redacted, page_sha256,
                            coverage_start, coverage_end, checkpointed_at
                        ) VALUES (
                            :run_id, :request_key, :page_number, :cursor_in, :cursor_out,
                            :page_sha256, :coverage_start, :coverage_end, :checkpointed_at
                        )
                        """
                    ),
                    {
                        "run_id": run_id,
                        "request_key": checkpoint.request_key,
                        "page_number": checkpoint.page_number,
                        "cursor_in": checkpoint.cursor_in,
                        "cursor_out": checkpoint.cursor_out,
                        "page_sha256": checkpoint.page_sha256,
                        "coverage_start": checkpoint.coverage_start,
                        "coverage_end": checkpoint.coverage_end,
                        "checkpointed_at": checkpoint.checkpointed_at,
                    },
                )
                connection.execute(
                    text(
                        """
                        UPDATE market.ingestion_runs
                        SET received_count = received_count + :received_count,
                            accepted_count = accepted_count + :accepted_count,
                            rejected_count = rejected_count + :rejected_count
                        WHERE id = :run_id AND status = 'started'
                        """
                    ),
                    {
                        "run_id": run_id,
                        "received_count": received_count,
                        "accepted_count": accepted_count,
                        "rejected_count": rejected_count,
                    },
                )
            return attempt_number
        except SQLAlchemyError as error:
            raise IngestionError(
                IngestionErrorCategory.CHECKPOINT_ERROR,
                "page attempt and checkpoint could not be committed",
            ) from error

    def record_failed_attempt(
        self,
        run_id: UUID,
        *,
        attempt_started_at: datetime,
        finished_at: datetime,
        category: IngestionErrorCategory,
        retryable: bool,
        retry_after_seconds: int | None,
    ) -> int:
        error_class = {
            IngestionErrorCategory.AUTHENTICATION: "authentication",
            IngestionErrorCategory.AUTHORIZATION: "entitlement",
            IngestionErrorCategory.RATE_LIMIT: "rate_limit",
            IngestionErrorCategory.TRANSIENT_PROVIDER: "network",
            IngestionErrorCategory.PROVIDER_DATA_ERROR: "parse",
            IngestionErrorCategory.STORAGE_ERROR: "object_store",
            IngestionErrorCategory.DATABASE_ERROR: "database",
            IngestionErrorCategory.CHECKPOINT_ERROR: "database",
        }.get(category, "unknown")
        try:
            with self.engine.begin() as connection:
                attempt_number = int(
                    connection.execute(
                        text(
                            """
                        SELECT COALESCE(MAX(attempt_number), 0) + 1
                        FROM market.ingestion_attempts
                        WHERE ingestion_run_id = :run_id
                        """
                        ),
                        {"run_id": run_id},
                    ).scalar_one()
                )
                connection.execute(
                    text(
                        """
                        INSERT INTO market.ingestion_attempts (
                            ingestion_run_id, attempt_number, started_at, finished_at,
                            status, error_class, retryable, retry_after_seconds
                        ) VALUES (
                            :run_id, :attempt_number, :started_at, :finished_at,
                            'failed', :error_class, :retryable, :retry_after_seconds
                        )
                        """
                    ),
                    {
                        "run_id": run_id,
                        "attempt_number": attempt_number,
                        "started_at": attempt_started_at,
                        "finished_at": finished_at,
                        "error_class": error_class,
                        "retryable": retryable,
                        "retry_after_seconds": retry_after_seconds,
                    },
                )
            return attempt_number
        except SQLAlchemyError as error:
            raise IngestionError(
                IngestionErrorCategory.DATABASE_ERROR, "failed attempt could not be recorded"
            ) from error

    def record_rejections(
        self,
        run_id: UUID,
        source_id: UUID,
        schema_version_id: UUID,
        request_key: str,
        page_number: int,
        errors: Sequence[Exception],
        availability_time: datetime,
    ) -> None:
        if not errors:
            return
        import hashlib
        import json

        identity = json.dumps(
            [
                "rejection",
                str(run_id),
                request_key,
                page_number,
            ],
            separators=(",", ":"),
            ensure_ascii=False,
        )
        idempotency_key = hashlib.sha256(identity.encode("utf-8")).hexdigest()

        details = [str(error) for error in errors]

        try:
            with self.engine.begin() as connection:
                connection.execute(
                    text(
                        """
                        INSERT INTO journal.records (
                            record_type,
                            idempotency_key,
                            event_time,
                            availability_time,
                            schema_version_id,
                            source_id,
                            ingestion_run_id,
                            details
                        ) VALUES (
                            'rejection',
                            :idempotency_key,
                            :event_time,
                            :availability_time,
                            :schema_version_id,
                            :source_id,
                            :run_id,
                            :details
                        )
                        ON CONFLICT (idempotency_key) DO NOTHING
                        """
                    ),
                    {
                        "idempotency_key": idempotency_key,
                        "event_time": availability_time,
                        "availability_time": availability_time,
                        "schema_version_id": schema_version_id,
                        "source_id": source_id,
                        "run_id": run_id,
                        "details": json.dumps(details),
                    },
                )
        except SQLAlchemyError as error:
            raise IngestionError(
                IngestionErrorCategory.DATABASE_ERROR,
                "rejections could not be recorded",
            ) from error

    def fail_run(
        self,
        run_id: UUID,
        *,
        finished_at: datetime,
        category: IngestionErrorCategory,
    ) -> None:
        try:
            with self.engine.begin() as connection:
                connection.execute(
                    text(
                        """
                        UPDATE market.ingestion_runs
                        SET status = 'failed', finished_at = :finished_at,
                            error_summary = :error_summary
                        WHERE id = :run_id AND status = 'started'
                        """
                    ),
                    {
                        "run_id": run_id,
                        "finished_at": finished_at,
                        "error_summary": category.value,
                    },
                )
        except SQLAlchemyError as error:
            raise IngestionError(
                IngestionErrorCategory.DATABASE_ERROR, "failed run state could not be recorded"
            ) from error

    def complete_run(
        self,
        run_id: UUID,
        *,
        finished_at: datetime,
        candles: tuple[NormalizedCandle, ...],
        storage: ParquetCandleStore,
        dataset_name: str,
        source_id: UUID,
        schema_version_id: UUID,
        data_version_id: UUID,
        license_reference: str,
        retention_reference: str,
        normalizer_version: str,
        configuration_version_id: UUID | None = None,
        normalization_configuration_hash: str | None = None,
    ) -> DatasetPublication:
        try:
            with self.engine.begin() as connection:
                status = connection.execute(
                    text("SELECT status FROM market.ingestion_runs WHERE id = :run_id FOR UPDATE"),
                    {"run_id": run_id},
                ).scalar_one_or_none()
                if status != "started":
                    raise IngestionError(
                        IngestionErrorCategory.DATABASE_ERROR,
                        "only a started ingestion run can be completed",
                    )
                result = publish_candle_dataset(
                    connection,
                    storage,
                    candles,
                    dataset_name=dataset_name,
                    source_id=source_id,
                    ingestion_run_id=run_id,
                    schema_version_id=schema_version_id,
                    data_version_id=data_version_id,
                    license_reference=license_reference,
                    retention_reference=retention_reference,
                    normalizer_version=normalizer_version,
                    configuration_version_id=configuration_version_id,
                    normalization_configuration_hash=normalization_configuration_hash,
                )
                updated = connection.execute(
                    text(
                        """
                        UPDATE market.ingestion_runs
                        SET status = 'completed', finished_at = :finished_at,
                            processing_time = :finished_at, error_summary = NULL
                        WHERE id = :run_id AND status = 'started'
                        """
                    ),
                    {"run_id": run_id, "finished_at": finished_at},
                )
                if updated.rowcount != 1:
                    raise IngestionError(
                        IngestionErrorCategory.DATABASE_ERROR,
                        "ingestion run completion update affected no row",
                    )
            return result
        except (ObjectConflictError, ObjectIntegrityError, OSError) as error:
            raise IngestionError(
                IngestionErrorCategory.STORAGE_ERROR, "dataset objects could not be published"
            ) from error
        except ValueError as error:
            raise IngestionError(
                IngestionErrorCategory.PROVIDER_DATA_ERROR,
                "canonical records could not be stored as the requested dataset",
            ) from error
        except SQLAlchemyError as error:
            raise IngestionError(
                IngestionErrorCategory.DATABASE_ERROR,
                "dataset catalog and run completion transaction failed",
            ) from error
