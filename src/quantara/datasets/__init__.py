"""Immutable Parquet storage for canonical market-data datasets."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any
from uuid import UUID

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
from sqlalchemy import text
from sqlalchemy.engine import Connection

from quantara.market_data import NormalizedCandle, Timeframe, VolumeUnit
from quantara.object_store import (
    ObjectIntegrityError,
    ObjectReference,
    ObjectStore,
)

__all__ = [
    "CANDLE_SCHEMA_VERSION",
    "CANDLE_SCHEMA_NAME",
    "ShardReference",
    "ShardInspection",
    "DatasetPublication",
    "ParquetCandleStore",
    "publish_candle_dataset",
    "calculate_checksum",
]

CANDLE_SCHEMA_NAME = "quantara.market.candles"
CANDLE_SCHEMA_VERSION = "market.v1"
_DECIMAL_TYPE = pa.decimal128(38, 18)
_TIMESTAMP_TYPE = pa.timestamp("us", tz="UTC")
_KEY_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_MONTH_FORMAT = "%Y-%m"
_MICROSECONDS_PER_SECOND = 1_000_000
_NANOSECONDS_PER_MICROSECOND = 1_000


def _candle_schema(schema_version: str, normalizer_version: str) -> pa.Schema:
    if schema_version != CANDLE_SCHEMA_VERSION:
        raise ValueError(f"Unsupported candle schema version: {schema_version}")
    if not normalizer_version or len(normalizer_version.encode("utf-8")) > 256:
        raise ValueError("normalizer_version must contain 1 to 256 UTF-8 bytes")
    metadata = {
        b"quantara.schema_name": CANDLE_SCHEMA_NAME.encode("ascii"),
        b"quantara.schema_version": schema_version.encode("ascii"),
        b"quantara.normalizer_version": normalizer_version.encode("utf-8"),
        b"quantara.event_time_unit": b"unix_epoch_nanoseconds",
        b"quantara.decimal_representation": b"decimal128(38,18); exact; no rounding",
        b"quantara.timestamp_timezone": b"UTC",
    }
    return pa.schema(
        [
            pa.field("instrument_id", pa.string(), nullable=False),
            pa.field("specification_id", pa.string(), nullable=False),
            pa.field("source_id", pa.string(), nullable=False),
            pa.field("mapping_id", pa.string(), nullable=False),
            pa.field("run_id", pa.string(), nullable=False),
            pa.field("timeframe", pa.string(), nullable=False),
            pa.field("bar_start_ns", pa.int64(), nullable=False),
            pa.field("bar_end_ns", pa.int64(), nullable=False),
            pa.field("open", _DECIMAL_TYPE, nullable=False),
            pa.field("high", _DECIMAL_TYPE, nullable=False),
            pa.field("low", _DECIMAL_TYPE, nullable=False),
            pa.field("close", _DECIMAL_TYPE, nullable=False),
            pa.field("volume", _DECIMAL_TYPE, nullable=True),
            pa.field("volume_unit", pa.string(), nullable=True),
            pa.field("provider_sequence", pa.string(), nullable=True),
            pa.field("provider_record_id", pa.string(), nullable=True),
            pa.field("availability_time", _TIMESTAMP_TYPE, nullable=False),
            pa.field("ingestion_time", _TIMESTAMP_TYPE, nullable=False),
            pa.field("processing_time", _TIMESTAMP_TYPE, nullable=True),
            pa.field("normalizer_version", pa.string(), nullable=False),
            pa.field("schema_version", pa.string(), nullable=False),
            pa.field("raw_checksum", pa.string(), nullable=True),
            pa.field("revision_key", pa.string(), nullable=True),
            pa.field("observation_key", pa.string(), nullable=False),
        ],
        metadata=metadata,
    )


def calculate_checksum(content: bytes) -> str:
    """Return the lowercase SHA-256 digest for object bytes."""
    return hashlib.sha256(content).hexdigest()


def _decimal128_exact(value: Decimal, *, field_name: str) -> Decimal:
    scale = 18
    if not value.is_finite():
        raise ValueError(f"{field_name} must be finite")
    if value != 0 and (value.adjusted() >= 20 or value.adjusted() < -scale):
        raise ValueError(f"{field_name} cannot be represented as decimal128(38,18)")
    try:
        with localcontext() as context:
            context.prec = 60
            converted = value.quantize(Decimal(1).scaleb(-scale))
    except InvalidOperation as error:
        raise ValueError(f"{field_name} cannot be represented as decimal128(38,18)") from error
    if converted != value:
        raise ValueError(f"{field_name} cannot be represented exactly at scale 18")
    return converted


def _to_row(candle: NormalizedCandle) -> dict[str, Any]:
    if not -(2**63) <= candle.bar_start_ns < 2**63:
        raise ValueError("bar_start_ns must fit a signed 64-bit integer")
    if not -(2**63) <= candle.bar_end_ns < 2**63:
        raise ValueError("bar_end_ns must fit a signed 64-bit integer")
    return {
        "instrument_id": str(candle.instrument_id),
        "specification_id": str(candle.specification_id),
        "source_id": str(candle.source_id),
        "mapping_id": str(candle.mapping_id),
        "run_id": str(candle.run_id),
        "timeframe": candle.timeframe.value,
        "bar_start_ns": candle.bar_start_ns,
        "bar_end_ns": candle.bar_end_ns,
        "open": _decimal128_exact(Decimal(candle.open), field_name="open"),
        "high": _decimal128_exact(Decimal(candle.high), field_name="high"),
        "low": _decimal128_exact(Decimal(candle.low), field_name="low"),
        "close": _decimal128_exact(Decimal(candle.close), field_name="close"),
        "volume": (
            _decimal128_exact(Decimal(candle.volume), field_name="volume")
            if candle.volume is not None
            else None
        ),
        "volume_unit": candle.volume_unit.value if candle.volume_unit is not None else None,
        "provider_sequence": candle.provider_sequence,
        "provider_record_id": candle.provider_record_id,
        "availability_time": candle.availability_time,
        "ingestion_time": candle.ingestion_time,
        "processing_time": candle.processing_time,
        "normalizer_version": candle.normalizer_version,
        "schema_version": candle.schema_version,
        "raw_checksum": candle.raw_checksum,
        "revision_key": candle.revision_key,
        "observation_key": candle.observation_key,
    }


def _canonical_row_key(row: dict[str, Any]) -> tuple[int, int, str, str]:
    stable_json = json.dumps(row, sort_keys=True, separators=(",", ":"), default=str)
    return (
        row["bar_start_ns"],
        row["bar_end_ns"],
        row["observation_key"],
        stable_json,
    )


def _month_for_epoch_ns(value: int) -> str:
    seconds = value // 1_000_000_000
    try:
        return datetime.fromtimestamp(seconds, UTC).strftime(_MONTH_FORMAT)
    except (OverflowError, OSError, ValueError) as error:
        raise ValueError("bar timestamp is outside the supported UTC calendar range") from error


def _validate_month(month: str) -> str:
    if not isinstance(month, str) or not re.fullmatch(r"\d{4}-\d{2}", month):
        raise ValueError("month must use the canonical YYYY-MM format")
    try:
        parsed = datetime.strptime(month, _MONTH_FORMAT)
    except ValueError as error:
        raise ValueError("month must be a valid UTC calendar month") from error
    if parsed.strftime(_MONTH_FORMAT) != month:
        raise ValueError("month must use the canonical YYYY-MM format")
    return month


def _safe_key_segment(value: str, *, field_name: str) -> str:
    if not _KEY_SEGMENT.fullmatch(value) or value in {".", ".."}:
        raise ValueError(f"{field_name} is not a safe object-key component")
    return value


def _datetime_from_epoch_ns(value: int, *, round_up: bool = False) -> datetime:
    microseconds = value // _NANOSECONDS_PER_MICROSECOND
    if round_up and value % _NANOSECONDS_PER_MICROSECOND:
        microseconds += 1
    seconds, remainder = divmod(microseconds, _MICROSECONDS_PER_SECOND)
    try:
        return datetime.fromtimestamp(seconds, UTC).replace(microsecond=remainder)
    except (OverflowError, OSError, ValueError) as error:
        raise ValueError("coverage timestamp is outside PostgreSQL TIMESTAMPTZ bounds") from error


def _from_row(row: dict[str, Any]) -> NormalizedCandle:
    volume_unit = row["volume_unit"]
    return NormalizedCandle(
        instrument_id=UUID(row["instrument_id"]),
        specification_id=UUID(row["specification_id"]),
        source_id=UUID(row["source_id"]),
        mapping_id=UUID(row["mapping_id"]),
        run_id=UUID(row["run_id"]),
        timeframe=Timeframe(row["timeframe"]),
        bar_start_ns=row["bar_start_ns"],
        bar_end_ns=row["bar_end_ns"],
        open=row["open"],
        high=row["high"],
        low=row["low"],
        close=row["close"],
        volume=row["volume"],
        volume_unit=VolumeUnit(volume_unit) if volume_unit is not None else None,
        provider_sequence=row["provider_sequence"],
        provider_record_id=row["provider_record_id"],
        availability_time=row["availability_time"],
        ingestion_time=row["ingestion_time"],
        processing_time=row["processing_time"],
        normalizer_version=row["normalizer_version"],
        schema_version=row["schema_version"],
        raw_checksum=row["raw_checksum"],
        revision_key=row["revision_key"],
    )


@dataclass(frozen=True)
class ShardReference:
    """Catalog-ready reference to a verified immutable Parquet shard."""

    object: ObjectReference
    schema_version: str
    normalizer_version: str
    instrument_id: UUID
    specification_id: UUID | None
    timeframe: Timeframe
    month: str
    record_count: int
    coverage_start_ns: int | None
    coverage_end_ns: int | None


@dataclass(frozen=True)
class ShardInspection:
    """Verified Parquet schema and storage metadata for a shard."""

    schema: pa.Schema
    schema_version: str
    normalizer_version: str
    record_count: int
    checksum: str


@dataclass(frozen=True)
class DatasetPublication:
    """Result of writing verified shard/root objects and cataloging a manifest."""

    manifest_id: UUID
    root_manifest: ObjectReference
    shards: tuple[ShardReference, ...]
    record_count: int
    coverage_start: datetime | None
    coverage_end: datetime | None


class ParquetCandleStore:
    """Serialize canonical candles and publish immutable Parquet shards."""

    def __init__(self, object_store: ObjectStore) -> None:
        self.object_store = object_store

    def serialize(
        self,
        candles: list[NormalizedCandle] | tuple[NormalizedCandle, ...],
        *,
        schema_version: str = CANDLE_SCHEMA_VERSION,
        normalizer_version: str = "v1",
    ) -> bytes:
        """Return deterministic Parquet bytes for a canonical candle sequence."""
        rows = [_to_row(candle) for candle in candles]
        if any(row["schema_version"] != schema_version for row in rows):
            raise ValueError("all candles must use the requested schema_version")
        if any(row["normalizer_version"] != normalizer_version for row in rows):
            raise ValueError("all candles must use the requested normalizer_version")
        rows.sort(key=_canonical_row_key)
        schema = _candle_schema(schema_version, normalizer_version)
        table = pa.Table.from_pylist(rows, schema=schema)
        sink = pa.BufferOutputStream()
        pq.write_table(
            table,
            sink,
            version="2.6",
            compression="zstd",
            compression_level=9,
            use_dictionary=False,
            write_statistics=True,
            row_group_size=65_536,
            data_page_version="1.0",
            store_schema=True,
        )
        payload: bytes = sink.getvalue().to_pybytes()
        return payload

    def write_shard(
        self,
        candles: list[NormalizedCandle] | tuple[NormalizedCandle, ...],
        *,
        instrument_id: UUID | None = None,
        timeframe: Timeframe | None = None,
        month: str | None = None,
        schema_version: str = CANDLE_SCHEMA_VERSION,
        normalizer_version: str = "v1",
    ) -> ShardReference:
        """Serialize, publish, and read-back verify one instrument/spec/month shard."""
        records = tuple(candles)
        if records:
            first = records[0]
            derived_instrument_id = first.instrument_id
            derived_specification_id = first.specification_id
            derived_timeframe = first.timeframe
            derived_month = _month_for_epoch_ns(first.bar_start_ns)
            if any(
                candle.instrument_id != derived_instrument_id
                or candle.specification_id != derived_specification_id
                or candle.timeframe != derived_timeframe
                or _month_for_epoch_ns(candle.bar_start_ns) != derived_month
                for candle in records
            ):
                raise ValueError(
                    "a shard must contain one instrument specification, timeframe, and UTC month"
                )
            instrument_id = instrument_id or derived_instrument_id
            timeframe = Timeframe(timeframe or derived_timeframe)
            month = month or derived_month
            if (
                instrument_id != derived_instrument_id
                or timeframe != derived_timeframe
                or month != derived_month
            ):
                raise ValueError("provided shard partition must match its canonical records")
        elif instrument_id is None or timeframe is None or month is None:
            raise ValueError("empty shards require instrument_id, timeframe, and month")

        assert instrument_id is not None
        assert timeframe is not None
        assert month is not None
        month = _validate_month(month)
        if any(candle.schema_version != schema_version for candle in records):
            raise ValueError("all candles must use the requested schema_version")
        if any(candle.normalizer_version != normalizer_version for candle in records):
            raise ValueError("all candles must use the requested normalizer_version")

        payload = self.serialize(
            records,
            schema_version=schema_version,
            normalizer_version=normalizer_version,
        )
        digest = calculate_checksum(payload)
        key = (
            f"normalized/schema={_safe_key_segment(schema_version, field_name='schema_version')}"
            f"/kind=candle/instrument={instrument_id}"
            f"/specification={derived_specification_id if records else 'unscoped'}"
            f"/timeframe={timeframe.value}"
            f"/month={month}/part={digest}.parquet"
        )
        object_reference = self.object_store.put(key, payload)
        reference = ShardReference(
            object=object_reference,
            schema_version=schema_version,
            normalizer_version=normalizer_version,
            instrument_id=instrument_id,
            specification_id=derived_specification_id if records else None,
            timeframe=timeframe,
            month=month,
            record_count=len(records),
            coverage_start_ns=min((c.bar_start_ns for c in records), default=None),
            coverage_end_ns=max((c.bar_end_ns for c in records), default=None),
        )
        self.verify_shard(reference)
        expected_records = tuple(
            sorted(records, key=lambda item: _canonical_row_key(_to_row(item)))
        )
        if self.read_shard(reference) != expected_records:
            raise ObjectIntegrityError(f"Parquet read-back mismatch: {reference.object.key}")
        return reference

    def write_dataset(
        self,
        candles: list[NormalizedCandle] | tuple[NormalizedCandle, ...],
        *,
        schema_version: str = CANDLE_SCHEMA_VERSION,
        normalizer_version: str = "v1",
    ) -> tuple[ShardReference, ...]:
        """Partition by instrument/specification/timeframe and UTC month."""
        partitions: dict[tuple[UUID, UUID, Timeframe, str], list[NormalizedCandle]] = defaultdict(
            list
        )
        for candle in candles:
            if candle.schema_version != schema_version:
                raise ValueError("all candles must use the requested schema_version")
            if candle.normalizer_version != normalizer_version:
                raise ValueError("all candles must use the requested normalizer_version")
            _to_row(candle)
            partitions[
                (
                    candle.instrument_id,
                    candle.specification_id,
                    candle.timeframe,
                    _month_for_epoch_ns(candle.bar_start_ns),
                )
            ].append(candle)
        return tuple(
            self.write_shard(
                partition_records,
                instrument_id=instrument_id,
                timeframe=timeframe,
                month=month,
                schema_version=schema_version,
                normalizer_version=normalizer_version,
            )
            for (instrument_id, _, timeframe, month), partition_records in sorted(
                partitions.items(),
                key=lambda item: (
                    str(item[0][0]),
                    str(item[0][1]),
                    item[0][2].value,
                    item[0][3],
                ),
            )
        )

    def _verified_file(self, reference: ShardReference) -> tuple[bytes, pq.ParquetFile]:
        payload = self.object_store.get(reference.object.key)
        if (
            calculate_checksum(payload) != reference.object.checksum
            or len(payload) != reference.object.byte_size
        ):
            raise ObjectIntegrityError(
                f"Object integrity verification failed: {reference.object.key}"
            )
        expected_schema = _candle_schema(reference.schema_version, reference.normalizer_version)
        try:
            parquet_file = pq.ParquetFile(pa.BufferReader(payload))
        except (pa.ArrowException, OSError) as error:
            raise ObjectIntegrityError(
                f"Parquet file is unreadable: {reference.object.key}"
            ) from error
        actual_schema = parquet_file.schema_arrow
        if not actual_schema.equals(expected_schema, check_metadata=True):
            raise ObjectIntegrityError(f"Parquet schema mismatch: {reference.object.key}")
        if parquet_file.metadata.num_rows != reference.record_count:
            raise ObjectIntegrityError(f"Parquet row count mismatch: {reference.object.key}")
        return payload, parquet_file

    def inspect_shard(self, reference: ShardReference) -> ShardInspection:
        """Verify a shard and expose its versioned logical schema."""
        _, parquet_file = self._verified_file(reference)
        return ShardInspection(
            schema=parquet_file.schema_arrow,
            schema_version=reference.schema_version,
            normalizer_version=reference.normalizer_version,
            record_count=parquet_file.metadata.num_rows,
            checksum=reference.object.checksum,
        )

    def verify_shard(self, reference: ShardReference) -> None:
        """Verify object bytes, Parquet readability, exact schema metadata, and row count."""
        self._verified_file(reference)

    def read_shard(self, reference: ShardReference) -> tuple[NormalizedCandle, ...]:
        """Read verified canonical candle records from one immutable shard."""
        _, parquet_file = self._verified_file(reference)
        try:
            records = tuple(_from_row(row) for row in parquet_file.read().to_pylist())
        except (pa.ArrowException, ValueError, TypeError) as error:
            raise ObjectIntegrityError(
                f"Parquet records are invalid: {reference.object.key}"
            ) from error
        if len(records) != reference.record_count:
            raise ObjectIntegrityError(f"Parquet row count mismatch: {reference.object.key}")
        if records and any(
            candle.instrument_id != reference.instrument_id
            or candle.specification_id != reference.specification_id
            or candle.timeframe != reference.timeframe
            or _month_for_epoch_ns(candle.bar_start_ns) != reference.month
            for candle in records
        ):
            raise ObjectIntegrityError(f"Parquet partition mismatch: {reference.object.key}")
        return records


def publish_candle_dataset(
    connection: Connection,
    store: ParquetCandleStore,
    candles: list[NormalizedCandle] | tuple[NormalizedCandle, ...],
    *,
    dataset_name: str,
    source_id: UUID,
    ingestion_run_id: UUID | None,
    schema_version_id: UUID,
    data_version_id: UUID,
    license_reference: str,
    retention_reference: str,
    normalizer_version: str = "v1",
    configuration_version_id: UUID | None = None,
    normalization_configuration_hash: str | None = None,
    supersedes_manifest_id: UUID | None = None,
) -> DatasetPublication:
    """Write immutable objects then catalog/publish them in the caller's DB transaction.

    Object-store writes precede catalog rows and cannot participate in the
    PostgreSQL transaction. A failed database transaction may leave unreferenced
    immutable objects that require explicit reconciliation.
    """
    if candles:
        if any(c.source_id != source_id for c in candles):
            raise ValueError("all candles must belong to the catalog source_id")
        if ingestion_run_id is None or any(c.run_id != ingestion_run_id for c in candles):
            raise ValueError("all candles must belong to the catalog ingestion_run_id")
        if any(c.normalizer_version != normalizer_version for c in candles):
            raise ValueError("all candles must use the catalog normalizer_version")
    if normalization_configuration_hash is not None and not re.fullmatch(
        r"[0-9a-f]{64}", normalization_configuration_hash
    ):
        raise ValueError("normalization_configuration_hash must be a lowercase SHA-256 digest")

    shards = store.write_dataset(candles, normalizer_version=normalizer_version)
    coverage_start_ns = min(
        (shard.coverage_start_ns for shard in shards if shard.coverage_start_ns is not None),
        default=None,
    )
    coverage_end_ns = max(
        (shard.coverage_end_ns for shard in shards if shard.coverage_end_ns is not None),
        default=None,
    )
    coverage_start = (
        _datetime_from_epoch_ns(coverage_start_ns) if coverage_start_ns is not None else None
    )
    coverage_end = (
        _datetime_from_epoch_ns(coverage_end_ns, round_up=True)
        if coverage_end_ns is not None
        else None
    )
    manifest_description = {
        "dataset_name": dataset_name,
        "schema_name": CANDLE_SCHEMA_NAME,
        "schema_version": CANDLE_SCHEMA_VERSION,
        "normalizer_version": normalizer_version,
        "record_count": len(candles),
        "files": [
            {
                "object_key": shard.object.key,
                "checksum": shard.object.checksum,
                "byte_size": shard.object.byte_size,
                "record_count": shard.record_count,
                "instrument_id": str(shard.instrument_id),
                "specification_id": (
                    str(shard.specification_id) if shard.specification_id is not None else None
                ),
                "timeframe": shard.timeframe.value,
                "coverage_start_ns": shard.coverage_start_ns,
                "coverage_end_ns": shard.coverage_end_ns,
            }
            for shard in shards
        ],
    }
    if configuration_version_id is not None:
        manifest_description["configuration_version_id"] = str(configuration_version_id)
    if normalization_configuration_hash is not None:
        manifest_description["normalization_configuration_hash"] = normalization_configuration_hash
    root_bytes = json.dumps(
        manifest_description,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    root_checksum = calculate_checksum(root_bytes)
    root_key = (
        f"normalized/schema={CANDLE_SCHEMA_VERSION}/kind=candle/manifest={root_checksum}.json"
    )
    root_reference = store.object_store.put(root_key, root_bytes)
    root_readback = store.object_store.get(root_reference.key)
    if (
        calculate_checksum(root_readback) != root_reference.checksum
        or len(root_readback) != root_reference.byte_size
    ):
        raise ObjectIntegrityError(f"Root manifest integrity verification failed: {root_key}")

    manifest_id: UUID = connection.execute(
        text(
            """
            INSERT INTO market.dataset_manifests (
                dataset_name, source_id, ingestion_run_id, object_uri, checksum,
                byte_size, record_count, range_start, range_end, schema_version_id,
                data_version_id, license_reference, retention_reference, status,
                supersedes_manifest_id, normalizer_version, configuration_version_id,
                coverage_summary, metadata
            ) VALUES (
                :dataset_name, :source_id, :ingestion_run_id, :object_uri, :checksum,
                :byte_size, :record_count, :range_start, :range_end, :schema_version_id,
                :data_version_id, :license_reference, :retention_reference, 'staged',
                :supersedes_manifest_id, :normalizer_version, :configuration_version_id,
                CAST(:coverage_summary AS JSONB), CAST(:metadata AS JSONB)
            )
            RETURNING id
            """
        ),
        {
            "dataset_name": dataset_name,
            "source_id": source_id,
            "ingestion_run_id": ingestion_run_id,
            "object_uri": root_reference.uri,
            "checksum": root_reference.checksum,
            "byte_size": root_reference.byte_size,
            "record_count": len(candles),
            "range_start": coverage_start,
            "range_end": coverage_end,
            "schema_version_id": schema_version_id,
            "data_version_id": data_version_id,
            "license_reference": license_reference,
            "retention_reference": retention_reference,
            "supersedes_manifest_id": supersedes_manifest_id,
            "normalizer_version": normalizer_version,
            "configuration_version_id": configuration_version_id,
            "metadata": json.dumps(
                (
                    {
                        "normalization_configuration_hash": normalization_configuration_hash,
                    }
                    if normalization_configuration_hash is not None
                    else {}
                ),
                sort_keys=True,
                separators=(",", ":"),
            ),
            "coverage_summary": json.dumps(
                {"state": "unknown", "record_count": len(candles)},
                sort_keys=True,
                separators=(",", ":"),
            ),
        },
    ).scalar_one()

    for shard in shards:
        connection.execute(
            text(
                """
                INSERT INTO market.dataset_manifest_files (
                    manifest_id, object_key, checksum, byte_size, record_count,
                    schema_version_id, instrument_id, event_type, timeframe,
                    instrument_spec_id, coverage_start, coverage_end
                ) VALUES (
                    :manifest_id, :object_key, :checksum, :byte_size, :record_count,
                    :schema_version_id, :instrument_id, 'candle', :timeframe,
                    :instrument_spec_id,
                    :coverage_start, :coverage_end
                )
                """
            ),
            {
                "manifest_id": manifest_id,
                "object_key": shard.object.key,
                "checksum": shard.object.checksum,
                "byte_size": shard.object.byte_size,
                "record_count": shard.record_count,
                "schema_version_id": schema_version_id,
                "instrument_id": shard.instrument_id,
                "instrument_spec_id": shard.specification_id,
                "timeframe": shard.timeframe.value,
                "coverage_start": (
                    _datetime_from_epoch_ns(shard.coverage_start_ns)
                    if shard.coverage_start_ns is not None
                    else None
                ),
                "coverage_end": (
                    _datetime_from_epoch_ns(shard.coverage_end_ns, round_up=True)
                    if shard.coverage_end_ns is not None
                    else None
                ),
            },
        )
        if shard.coverage_start_ns is not None and shard.coverage_end_ns is not None:
            connection.execute(
                text(
                    """
                    INSERT INTO market.dataset_coverage (
                        manifest_id, instrument_id, timeframe, coverage_start,
                        coverage_end, observed_start, observed_end,
                        observed_record_count, completeness
                    ) VALUES (
                        :manifest_id, :instrument_id, :timeframe, :coverage_start,
                        :coverage_end, :coverage_start, :coverage_end,
                        :record_count, 'unknown'
                    )
                    """
                ),
                {
                    "manifest_id": manifest_id,
                    "instrument_id": shard.instrument_id,
                    "timeframe": shard.timeframe.value,
                    "coverage_start": _datetime_from_epoch_ns(shard.coverage_start_ns),
                    "coverage_end": _datetime_from_epoch_ns(shard.coverage_end_ns, round_up=True),
                    "record_count": shard.record_count,
                },
            )

    connection.execute(
        text("UPDATE market.dataset_manifests SET status = 'verified' WHERE id = :id"),
        {"id": manifest_id},
    )
    connection.execute(
        text("UPDATE market.dataset_manifests SET status = 'available' WHERE id = :id"),
        {"id": manifest_id},
    )
    return DatasetPublication(
        manifest_id=manifest_id,
        root_manifest=root_reference,
        shards=shards,
        record_count=len(candles),
        coverage_start=coverage_start,
        coverage_end=coverage_end,
    )
