"""Append-only persistence for deterministic market-data quality results."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import Connection, Engine, text

from quantara.quality.checks import QualityReport

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class SQLAlchemyQualityRepository:
    """Persist one evaluation; supplied connections keep their caller-owned transaction."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def append(
        self,
        report: QualityReport,
        *,
        connection: Connection | None = None,
    ) -> tuple[UUID, ...]:
        if connection is not None:
            return self._append_with_connection(connection, report)
        with self._engine.begin() as owned_connection:
            return self._append_with_connection(owned_connection, report)

    def _append_with_connection(
        self,
        connection: Connection,
        report: QualityReport,
    ) -> tuple[UUID, ...]:
        provenance = _provenance_summary(report)
        references_by_key: dict[str, list[dict[str, object]]] = defaultdict(list)
        for reference in report.provenance_references:
            references_by_key[str(reference["observation_key"])].append(dict(reference))
        result_ids: list[UUID] = []
        for result in report.results:
            details = {
                **dict(result.details),
                "decision": result.severity.value,
                "affected_observation_keys": list(result.affected_observation_keys),
                "affected_observations": [
                    reference
                    for key in sorted(set(result.affected_observation_keys))
                    for reference in references_by_key.get(key, [])
                ],
                "affected_range_ns": {
                    "start": result.affected_range_start_ns,
                    "end": result.affected_range_end_ns,
                },
                "run_id": str(report.run_id),
                "manifest_id": (
                    str(report.manifest_id) if report.manifest_id is not None else None
                ),
                "policy_version": report.policy_version,
                "policy_fingerprint": report.policy_fingerprint,
                "provenance": provenance,
            }
            result_id: UUID = connection.execute(
                text(
                    """
                    INSERT INTO market.data_quality_results (
                        ingestion_run_id,
                        manifest_id,
                        check_name,
                        passed,
                        severity,
                        check_version,
                        evaluated_count,
                        affected_count,
                        affected_range_start,
                        affected_range_end,
                        details
                    )
                    VALUES (
                        :run_id,
                        :manifest_id,
                        :check_name,
                        :passed,
                        :severity,
                        :check_version,
                        :evaluated_count,
                        :affected_count,
                        :range_start,
                        :range_end,
                        CAST(:details AS jsonb)
                    )
                    RETURNING id
                    """
                ),
                {
                    "run_id": report.run_id,
                    "manifest_id": report.manifest_id,
                    "check_name": result.check_name,
                    "passed": result.passed,
                    "severity": result.severity.value,
                    "check_version": result.check_version,
                    "evaluated_count": result.evaluated_count,
                    "affected_count": result.affected_count,
                    "range_start": _timestamp_floor(result.affected_range_start_ns),
                    "range_end": _timestamp_ceil(result.affected_range_end_ns),
                    "details": json.dumps(
                        details,
                        sort_keys=True,
                        separators=(",", ":"),
                        ensure_ascii=True,
                    ),
                },
            ).scalar_one()
            result_ids.append(result_id)
        return tuple(result_ids)


def _timestamp_floor(epoch_ns: int | None) -> datetime | None:
    if epoch_ns is None:
        return None
    return _EPOCH + timedelta(microseconds=epoch_ns // 1_000)


def _timestamp_ceil(epoch_ns: int | None) -> datetime | None:
    if epoch_ns is None:
        return None
    microseconds = -((-epoch_ns) // 1_000)
    return _EPOCH + timedelta(microseconds=microseconds)


def _provenance_summary(report: QualityReport) -> dict[str, object]:
    observations = report.accepted_observations
    return {
        "source_ids": sorted({str(item.source_id) for item in observations}),
        "mapping_ids": sorted({str(item.mapping_id) for item in observations}),
        "specification_ids": sorted({str(item.specification_id) for item in observations}),
        "normalizer_versions": sorted({item.normalizer_version for item in observations}),
        "schema_versions": sorted({item.schema_version for item in observations}),
        "raw_checksums": sorted(
            {item.raw_checksum for item in observations if item.raw_checksum is not None}
        ),
        "evaluated_observation_count": len(report.provenance_references),
    }


__all__ = ["SQLAlchemyQualityRepository"]
