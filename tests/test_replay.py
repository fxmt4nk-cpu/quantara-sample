"""3H replay tests: pinned determinism, verify-chain, as-known-at (fake fixtures)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from quantara.datasets import ParquetCandleStore
from quantara.market_data import NormalizedCandle, Timeframe, VolumeUnit
from quantara.object_store import FilesystemObjectStore
from quantara.replay import (
    PinnedReader,
    ReplayQuarantinedError,
    StrictReplayReader,
    as_known_at,
    verify_chain,
)

SOURCE_ID = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
INSTRUMENT_ID = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
SPECIFICATION_ID = UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc")
MAPPING_ID = UUID("dddddddd-dddd-4ddd-8ddd-dddddddddddd")
RUN_ID = UUID("eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee")
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def epoch_ns(value: datetime) -> int:
    return int((value - EPOCH).total_seconds() * 1_000_000_000)


def candle(
    start: datetime,
    *,
    run_id: UUID = RUN_ID,
    available: datetime | None = None,
    close: str = "1.05",
) -> NormalizedCandle:
    start_ns = epoch_ns(start)
    moment = available or start
    return NormalizedCandle(
        instrument_id=INSTRUMENT_ID,
        specification_id=SPECIFICATION_ID,
        source_id=SOURCE_ID,
        mapping_id=MAPPING_ID,
        run_id=run_id,
        timeframe=Timeframe.M1,
        bar_start_ns=start_ns,
        bar_end_ns=start_ns + 60_000_000_000,
        open=Decimal("1.00"),
        high=Decimal("1.10"),
        low=Decimal("0.90"),
        close=Decimal(close),
        volume=Decimal("2.5"),
        volume_unit=VolumeUnit.BASE,
        availability_time=moment,
        ingestion_time=moment,
        normalizer_version="v1",
        schema_version="market.v1",
    )


@pytest.fixture
def store(tmp_path: Path) -> ParquetCandleStore:
    return ParquetCandleStore(FilesystemObjectStore(tmp_path))


JAN = datetime(2026, 1, 1, tzinfo=UTC)
FEB = datetime(2026, 2, 1, tzinfo=UTC)


def test_pinned_stream_is_deterministic(store: ParquetCandleStore) -> None:
    shards = store.write_dataset((candle(JAN), candle(FEB)))
    first = PinnedReader(shards, store).stream()
    second = PinnedReader(shards, store).stream()
    assert first == second
    assert len(first) == 2


def test_same_checksum_same_stream(store: ParquetCandleStore, tmp_path: Path) -> None:
    shards = store.write_dataset((candle(JAN),))
    other = ParquetCandleStore(FilesystemObjectStore(tmp_path / "replica"))
    replica = other.write_dataset((candle(JAN),))
    assert replica[0].object.checksum == shards[0].object.checksum
    assert PinnedReader(replica, other).stream() == PinnedReader(shards, store).stream()


def test_verify_chain_clean(store: ParquetCandleStore) -> None:
    shards = store.write_dataset((candle(JAN),))
    assert verify_chain(shards, store, "market.v1", "v1") == ()


def test_verify_chain_flags_tampered_shard(store: ParquetCandleStore) -> None:
    shards = store.write_dataset((candle(JAN),))
    path = store.object_store._path_for(shards[0].object.key)
    original = path.read_bytes()
    path.write_bytes(b"tampered:" + original)
    try:
        (evidence,) = verify_chain(shards, store, "market.v1", "v1")
        assert evidence.shard_key == shards[0].object.key
        assert evidence.expected_hash == shards[0].object.checksum
        assert evidence.actual_hash != shards[0].object.checksum
        assert evidence.reason == "hash_mismatch"
    finally:
        path.write_bytes(original)


def test_stream_aborts_on_corruption(store: ParquetCandleStore) -> None:
    shards = store.write_dataset((candle(JAN),))
    path = store.object_store._path_for(shards[0].object.key)
    original = path.read_bytes()
    path.write_bytes(b"tampered:" + original)
    try:
        with pytest.raises(ReplayQuarantinedError) as exc_info:
            PinnedReader(shards, store).stream()
        assert len(exc_info.value.evidence) == 1
    finally:
        path.write_bytes(original)


def test_resume_after_reverify(store: ParquetCandleStore) -> None:
    shards = store.write_dataset((candle(JAN),))
    path = store.object_store._path_for(shards[0].object.key)
    original = path.read_bytes()
    path.write_bytes(b"tampered:" + original)
    with pytest.raises(ReplayQuarantinedError):
        PinnedReader(shards, store).stream()
    path.write_bytes(original)
    assert verify_chain(shards, store, "market.v1", "v1") == ()
    assert len(PinnedReader(shards, store).stream()) == 1


def test_empty_shards_stream_empty(store: ParquetCandleStore) -> None:
    assert PinnedReader((), store).stream() == ()


def test_as_known_at_excludes_future_correction(store: ParquetCandleStore) -> None:
    old = candle(JAN, available=JAN)
    new = candle(JAN, run_id=uuid4(), available=FEB, close="1.06")
    stream = (old, new)
    assert as_known_at(stream, JAN) == (old,)
    assert as_known_at(stream, FEB) == stream


def test_as_known_at_empty_before_all_availability() -> None:
    assert as_known_at((candle(JAN),), datetime(2025, 1, 1, tzinfo=UTC)) == ()


def test_as_known_at_rejects_naive_datetime() -> None:
    with pytest.raises(ValueError):
        as_known_at((candle(JAN),), datetime(2026, 1, 1))


def test_duplicate_keys_collapse_deterministically(
    store: ParquetCandleStore,
) -> None:
    (shard,) = store.write_dataset((candle(JAN),))
    doubled = PinnedReader((shard, shard), store).stream()
    assert len(doubled) == 1
    assert doubled == PinnedReader((shard,), store).stream()


def test_stream_is_independent_of_shard_order(
    store: ParquetCandleStore,
) -> None:
    shards = store.write_dataset((candle(JAN), candle(FEB)))
    assert (
        PinnedReader(tuple(reversed(shards)), store).stream()
        == PinnedReader(shards, store).stream()
    )


def test_superseded_manifests_stay_queryable(store: ParquetCandleStore) -> None:
    old_shards = store.write_dataset((candle(JAN, available=JAN),))
    new_shards = store.write_dataset((candle(JAN, run_id=uuid4(), available=FEB),))
    assert len(PinnedReader(old_shards, store).stream()) == 1
    assert len(PinnedReader(new_shards, store).stream()) == 1


def test_version_mismatch_carries_structured_fields(
    store: ParquetCandleStore,
) -> None:
    foreign = candle(JAN, run_id=uuid4())
    object.__setattr__(foreign, "normalizer_version", "v2")
    shards = store.write_dataset((foreign,), normalizer_version="v2")
    (evidence,) = verify_chain(shards, store, "market.v1", "v1")
    assert evidence.expected_version == "market.v1/v1"
    assert evidence.actual_version == "market.v1/v2"
    assert evidence.reason == "version_mismatch"


def test_verify_chain_flags_missing_object(store: ParquetCandleStore) -> None:
    shards = store.write_dataset((candle(JAN),))
    path = store.object_store._path_for(shards[0].object.key)
    original = path.read_bytes()
    path.unlink()
    try:
        (evidence,) = verify_chain(shards, store, "market.v1", "v1")
        assert evidence.shard_key == shards[0].object.key
        assert evidence.reason == "missing_object"
        with pytest.raises(ReplayQuarantinedError) as exc_info:
            PinnedReader(shards, store).stream()
        assert exc_info.value.evidence[0].reason == "missing_object"
    finally:
        path.write_bytes(original)


def test_verify_chain_flags_unsupported_schema(store: ParquetCandleStore) -> None:
    from dataclasses import replace

    shards = store.write_dataset((candle(JAN),))
    bad_shard = replace(shards[0], schema_version="market.v99")
    (evidence,) = verify_chain((bad_shard,), store, "market.v1", "v1")
    assert evidence.reason == "schema_mismatch"
    with pytest.raises(ReplayQuarantinedError) as exc_info:
        PinnedReader((bad_shard,), store).stream()
    assert exc_info.value.evidence[0].reason == "schema_mismatch"


def test_verify_chain_flags_escaping_key(store: ParquetCandleStore) -> None:
    from dataclasses import replace

    shards = store.write_dataset((candle(JAN),))
    evil_obj = replace(shards[0].object, key="../evil.parquet")
    evil_shard = replace(shards[0], object=evil_obj)
    (evidence,) = verify_chain((evil_shard,), store, "market.v1", "v1")
    assert evidence.reason == "unreadable"
    with pytest.raises(ReplayQuarantinedError) as exc_info:
        PinnedReader((evil_shard,), store).stream()
    assert exc_info.value.evidence[0].reason == "unreadable"


def test_replayable_statuses_gate() -> None:
    from quantara.replay import REPLAYABLE_STATUSES

    assert REPLAYABLE_STATUSES == ("verified", "available")


def test_strict_replay_reader_enforces_partition_epoch_and_closed_bars(
    store: ParquetCandleStore,
) -> None:
    # Shards in month 2026-01
    shards = store.write_dataset((candle(JAN), candle(FEB)))

    # Mismatched partition epoch raises ReplayQuarantinedError
    strict_bad_epoch = StrictReplayReader(
        shards,
        store,
        expected_partition_epoch="2025-12",
    )
    with pytest.raises(ReplayQuarantinedError) as exc_info:
        strict_bad_epoch.stream()
    assert exc_info.value.evidence[0].reason == "partition_epoch_mismatch"

    # With matching epoch and as_of moment at JAN + 2 minutes
    strict_valid = StrictReplayReader(
        (shards[0],),
        store,
        expected_partition_epoch="2026-01",
        as_of=JAN + timedelta(minutes=2),
        closed_bars_only=True,
    )
    streamed = strict_valid.stream()
    assert len(streamed) == 1
    assert streamed[0].bar_start_ns == epoch_ns(JAN)
