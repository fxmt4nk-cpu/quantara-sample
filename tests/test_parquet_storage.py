from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from quantara.datasets import (
    CANDLE_SCHEMA_VERSION,
    ParquetCandleStore,
    calculate_checksum,
)
from quantara.market_data import NormalizedCandle, Timeframe, VolumeUnit
from quantara.object_store import (
    FilesystemObjectStore,
    ObjectConflictError,
    ObjectIntegrityError,
)

INSTRUMENT_ID = UUID("11111111-1111-4111-8111-111111111111")
SPECIFICATION_ID = UUID("22222222-2222-4222-8222-222222222222")
SOURCE_ID = UUID("33333333-3333-4333-8333-333333333333")
MAPPING_ID = UUID("44444444-4444-4444-8444-444444444444")
RUN_ID = UUID("55555555-5555-4555-8555-555555555555")
BASE_TIME = datetime(2026, 1, 1, tzinfo=UTC)


def candle(
    *,
    bar_start_ns: int = 1_767_225_600_123_456_789,
    open_value: str = "1.000000000000000001",
    provider_record_id: str | None = "fixture-1",
    volume: str | None = "2.5",
    processing_time: datetime | None = None,
    revision_key: str | None = None,
    normalizer_version: str = "v1",
) -> NormalizedCandle:
    return NormalizedCandle(
        instrument_id=INSTRUMENT_ID,
        specification_id=SPECIFICATION_ID,
        source_id=SOURCE_ID,
        mapping_id=MAPPING_ID,
        run_id=RUN_ID,
        timeframe=Timeframe.M1,
        bar_start_ns=bar_start_ns,
        bar_end_ns=bar_start_ns + 60_000_000_000,
        open=open_value,
        high="1.100000000000000001",
        low="0.900000000000000001",
        close="1.050000000000000001",
        volume=volume,
        volume_unit=VolumeUnit.BASE if volume is not None else None,
        provider_sequence="seq-1",
        provider_record_id=provider_record_id,
        availability_time=BASE_TIME,
        ingestion_time=BASE_TIME,
        processing_time=processing_time,
        normalizer_version=normalizer_version,
        schema_version=CANDLE_SCHEMA_VERSION,
        raw_checksum="a" * 64,
        revision_key=revision_key,
    )


def test_parquet_round_trip_preserves_contract_and_decimal_nanos(tmp_path) -> None:
    store = ParquetCandleStore(FilesystemObjectStore(tmp_path))
    record = candle(processing_time=BASE_TIME, revision_key="rev-1")

    reference = store.write_shard([record])
    result = store.read_shard(reference)

    assert result == (record,)
    assert result[0].open == Decimal("1.000000000000000001")
    assert result[0].bar_start_ns == record.bar_start_ns
    assert result[0].availability_time == BASE_TIME
    assert reference.object.checksum == calculate_checksum(
        store.object_store.get(reference.object.key)
    )
    assert reference.object.byte_size == len(store.object_store.get(reference.object.key))
    inspection = store.inspect_shard(reference)
    assert inspection.schema_version == CANDLE_SCHEMA_VERSION
    assert inspection.record_count == 1
    assert inspection.checksum == reference.object.checksum


def test_parquet_has_versioned_explicit_schema_and_provider_neutral_columns(tmp_path) -> None:
    store = ParquetCandleStore(FilesystemObjectStore(tmp_path))
    reference = store.write_shard(
        [candle(normalizer_version="fixture.α")], normalizer_version="fixture.α"
    )
    payload = store.object_store.get(reference.object.key)
    schema = pq.read_schema(pa.BufferReader(payload))

    assert schema.names == [
        "instrument_id",
        "specification_id",
        "source_id",
        "mapping_id",
        "run_id",
        "timeframe",
        "bar_start_ns",
        "bar_end_ns",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "volume_unit",
        "provider_sequence",
        "provider_record_id",
        "availability_time",
        "ingestion_time",
        "processing_time",
        "normalizer_version",
        "schema_version",
        "raw_checksum",
        "revision_key",
        "observation_key",
    ]
    assert schema.field("open").type == pa.decimal128(38, 18)
    assert schema.field("volume").nullable
    assert schema.field("processing_time").type == pa.timestamp("us", tz="UTC")
    assert schema.metadata[b"quantara.schema_version"] == b"market.v1"
    assert schema.metadata[b"quantara.event_time_unit"] == b"unix_epoch_nanoseconds"
    assert schema.metadata[b"quantara.normalizer_version"] == "fixture.α".encode()
    assert not any("provider_name" in name for name in schema.names)


def test_serialization_is_byte_deterministic_and_sorts_out_of_order_records(tmp_path) -> None:
    store = ParquetCandleStore(FilesystemObjectStore(tmp_path))
    later = candle(bar_start_ns=1_767_225_660_000_000_000, provider_record_id="later")
    earlier = candle(bar_start_ns=1_767_225_600_000_000_000, provider_record_id="earlier")

    first = store.serialize([later, earlier])
    second = store.serialize([earlier, later])

    assert first == second
    assert hashlib.sha256(first).digest() == hashlib.sha256(second).digest()
    round_trip = store.read_shard(store.write_shard([later, earlier]))
    assert [item.bar_start_ns for item in round_trip] == sorted(
        [later.bar_start_ns, earlier.bar_start_ns]
    )


def test_empty_single_and_duplicate_rows_are_supported(tmp_path) -> None:
    store = ParquetCandleStore(FilesystemObjectStore(tmp_path))
    empty = store.write_shard(
        [],
        instrument_id=INSTRUMENT_ID,
        timeframe=Timeframe.M1,
        month="2026-01",
    )
    assert empty.record_count == 0
    assert store.read_shard(empty) == ()

    record = candle()
    duplicates = store.write_shard([record, record])
    assert duplicates.record_count == 2
    assert store.read_shard(duplicates) == (record, record)
    assert store.write_dataset([]) == ()


def test_dataset_partitioning_uses_only_canonical_instrument_and_time(tmp_path) -> None:
    store = ParquetCandleStore(FilesystemObjectStore(tmp_path))
    january = candle(bar_start_ns=1_767_225_600_000_000_000)
    february = candle(bar_start_ns=1_769_904_000_000_000_000)

    references = store.write_dataset([february, january])

    assert [reference.month for reference in references] == ["2026-01", "2026-02"]
    assert all(f"instrument={INSTRUMENT_ID}" in ref.object.key for ref in references)
    assert all("provider" not in ref.object.key.lower() for ref in references)
    assert all(".." not in ref.object.key for ref in references)


@pytest.mark.parametrize(
    "value",
    [
        "0.0000000000000000001",
        "100000000000000000000",
        "NaN",
    ],
)
def test_unrepresentable_or_nonfinite_decimal_is_rejected(tmp_path, value: str) -> None:
    store = ParquetCandleStore(FilesystemObjectStore(tmp_path))
    with pytest.raises(ValueError):
        store.serialize([candle(open_value=value)])


def test_decimal_trailing_zeroes_are_exactly_normalized(tmp_path) -> None:
    store = ParquetCandleStore(FilesystemObjectStore(tmp_path))
    record = candle(open_value="1.2300000000000000000")

    result = store.read_shard(store.write_shard([record]))

    assert result[0].open == Decimal("1.230000000000000000")


def test_extreme_decimal128_value_round_trips_exactly(tmp_path) -> None:
    store = ParquetCandleStore(FilesystemObjectStore(tmp_path))
    exact = "99999999999999999999.123456789012345678"
    result = store.read_shard(store.write_shard([candle(open_value=exact)]))

    assert result[0].open == Decimal(exact)


def test_nullable_fields_and_special_text_round_trip(tmp_path) -> None:
    store = ParquetCandleStore(FilesystemObjectStore(tmp_path))
    record = candle(
        volume=None,
        provider_record_id='candle/"雪"\nline',
        processing_time=None,
        revision_key="revision/β",
        normalizer_version="fixture.α",
    )
    result = store.read_shard(store.write_shard([record], normalizer_version="fixture.α"))

    assert result == (record,)
    assert result[0].volume is None
    assert result[0].volume_unit is None
    assert result[0].processing_time is None


def test_specification_changes_create_separate_catalogable_shards(tmp_path) -> None:
    store = ParquetCandleStore(FilesystemObjectStore(tmp_path))
    first = candle()
    second = NormalizedCandle(
        **{
            **first.__dict__,
            "specification_id": UUID("77777777-7777-4777-8777-777777777777"),
            "provider_record_id": "new-spec",
        }
    )
    references = store.write_dataset([first, second])

    assert len(references) == 2
    assert {reference.specification_id for reference in references} == {
        first.specification_id,
        second.specification_id,
    }


def test_key_components_reject_pathological_partition_metadata(tmp_path) -> None:
    store = ParquetCandleStore(FilesystemObjectStore(tmp_path))
    record = candle()

    with pytest.raises(ValueError):
        store.write_shard([record], schema_version="../v1")
    with pytest.raises(ValueError):
        store.write_shard([], instrument_id=INSTRUMENT_ID, timeframe=Timeframe.M1, month="../")
    with pytest.raises(ValueError):
        store.write_shard(
            [],
            instrument_id=INSTRUMENT_ID,
            timeframe=Timeframe.M1,
            month="2026-13",
        )


def test_store_rejects_mixed_partition_and_schema_records(tmp_path) -> None:
    store = ParquetCandleStore(FilesystemObjectStore(tmp_path))
    first = candle()
    other_instrument = NormalizedCandle(
        **{
            **first.__dict__,
            "instrument_id": UUID("66666666-6666-4666-8666-666666666666"),
        }
    )

    with pytest.raises(ValueError):
        store.write_shard([first, other_instrument])
    with pytest.raises(ValueError):
        store.serialize([first], schema_version="market.v2")


def test_corrupted_and_missing_objects_fail_without_repair(tmp_path) -> None:
    object_store = FilesystemObjectStore(tmp_path)
    store = ParquetCandleStore(object_store)
    reference = store.write_shard([candle()])
    object_path = tmp_path / reference.object.key
    original = object_path.read_bytes()
    object_path.write_bytes(original[:-1] + bytes([original[-1] ^ 0x01]))

    with pytest.raises(ObjectIntegrityError):
        store.verify_shard(reference)
    assert object_path.read_bytes() != original

    object_path.unlink()
    with pytest.raises(FileNotFoundError):
        store.read_shard(reference)


def test_identical_object_is_idempotent_and_conflicting_object_is_rejected(tmp_path) -> None:
    object_store = FilesystemObjectStore(tmp_path)
    store = ParquetCandleStore(object_store)
    record = candle()

    first = store.write_shard([record])
    second = store.write_shard([record])

    assert first.object == second.object
    key = first.object.key
    with pytest.raises(ObjectConflictError):
        object_store.put(key, b"different bytes")


class FailingObjectStore:
    def put(self, key: str, content: bytes):
        raise OSError("simulated publication failure")

    def get(self, key: str) -> bytes:
        raise AssertionError("get must not run after a failed put")


def test_object_store_write_failure_is_reported(tmp_path) -> None:
    store = ParquetCandleStore(FailingObjectStore())

    with pytest.raises(OSError, match="simulated publication failure"):
        store.write_shard([candle()])


class CorruptingReadObjectStore:
    def __init__(self, delegate: FilesystemObjectStore) -> None:
        self.delegate = delegate

    def put(self, key: str, content: bytes):
        return self.delegate.put(key, content)

    def get(self, key: str) -> bytes:
        content = self.delegate.get(key)
        return content[:-1] + bytes([content[-1] ^ 1])


def test_read_back_checksum_mismatch_fails_after_atomic_put(tmp_path) -> None:
    filesystem_store = FilesystemObjectStore(tmp_path)
    store = ParquetCandleStore(CorruptingReadObjectStore(filesystem_store))

    with pytest.raises(ObjectIntegrityError, match="integrity verification failed"):
        store.write_shard([candle()])

    stored_objects = list(tmp_path.rglob("*.parquet"))
    assert len(stored_objects) == 1
    assert stored_objects[0].read_bytes()


class InterruptedAfterPutObjectStore:
    def __init__(self, delegate: FilesystemObjectStore) -> None:
        self.delegate = delegate

    def put(self, key: str, content: bytes):
        self.delegate.put(key, content)
        raise OSError("simulated interruption after atomic publication")

    def get(self, key: str) -> bytes:
        return self.delegate.get(key)


def test_interruption_after_object_publication_leaves_only_an_orphan(tmp_path) -> None:
    filesystem_store = FilesystemObjectStore(tmp_path)
    store = ParquetCandleStore(InterruptedAfterPutObjectStore(filesystem_store))

    with pytest.raises(OSError, match="simulated interruption"):
        store.write_shard([candle()])

    objects = list(tmp_path.rglob("*.parquet"))
    assert len(objects) == 1
    assert objects[0].read_bytes().startswith(b"PAR1")


def test_corrupt_parquet_metadata_fails_schema_validation(tmp_path) -> None:
    store = ParquetCandleStore(FilesystemObjectStore(tmp_path))
    reference = store.write_shard([candle()])
    original_bytes = store.object_store.get(reference.object.key)
    table = pq.read_table(pa.BufferReader(original_bytes))
    changed_schema = table.schema.with_metadata({b"quantara.schema_version": b"market.v999"})
    changed_bytes_sink = pa.BufferOutputStream()
    pq.write_table(pa.Table.from_arrays(table.columns, schema=changed_schema), changed_bytes_sink)
    changed_bytes = changed_bytes_sink.getvalue().to_pybytes()
    conflicting_reference = store.object_store.put("tampered.parquet", changed_bytes)
    changed = type(reference)(
        object=conflicting_reference,
        schema_version=reference.schema_version,
        normalizer_version=reference.normalizer_version,
        instrument_id=reference.instrument_id,
        specification_id=reference.specification_id,
        timeframe=reference.timeframe,
        month=reference.month,
        record_count=reference.record_count,
        coverage_start_ns=reference.coverage_start_ns,
        coverage_end_ns=reference.coverage_end_ns,
    )

    with pytest.raises(ObjectIntegrityError, match="schema mismatch"):
        store.verify_shard(changed)
