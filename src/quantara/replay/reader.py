"""Deterministic replay readers over immutable Parquet candle shards."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from quantara.datasets import ParquetCandleStore, ShardReference, calculate_checksum
from quantara.market_data import NormalizedCandle
from quantara.object_store import ObjectIntegrityError


@dataclass(frozen=True)
class QuarantineEvidence:
    """Corruption evidence returned to the caller; never written anywhere."""

    shard_key: str
    expected_hash: str | None = None
    actual_hash: str | None = None
    expected_version: str | None = None
    actual_version: str | None = None
    reason: str = "hash_mismatch"


#: Manifest statuses eligible as replay sources. Catalog fetches backing a
#: replay must filter with `status IN REPLAYABLE_STATUSES`.
REPLAYABLE_STATUSES: tuple[str, ...] = ("verified", "available")


class ReplayQuarantinedError(RuntimeError):
    """Raised when a replay is halted because shard verification failed."""

    def __init__(self, evidence: tuple[QuarantineEvidence, ...]) -> None:
        super().__init__(
            f"Replay quarantined {len(evidence)} shard(s): "
            + ", ".join(item.shard_key for item in evidence)
        )
        self.evidence = evidence


def verify_chain(
    shards: tuple[ShardReference, ...] | list[ShardReference],
    store: ParquetCandleStore,
    schema_version: str,
    normalizer_version: str,
) -> tuple[QuarantineEvidence, ...]:
    """Verify one manifest's shards: checksum, row count, and schema versions."""
    findings: list[QuarantineEvidence] = []
    for shard in shards:
        try:
            inspection = store.inspect_shard(shard)
        except ObjectIntegrityError as err:
            err_msg = str(err)
            actual: str | None = None
            try:
                actual = calculate_checksum(store.object_store.get(shard.object.key))
            except (OSError, ValueError):
                actual = None
            if "schema mismatch" in err_msg:
                reason = "schema_mismatch"
            elif "row count mismatch" in err_msg:
                reason = "row_count_mismatch"
            elif "unreadable" in err_msg:
                reason = "unreadable"
            else:
                reason = "hash_mismatch"
            findings.append(
                QuarantineEvidence(
                    shard_key=shard.object.key,
                    expected_hash=shard.object.checksum if reason == "hash_mismatch" else None,
                    actual_hash=actual if reason == "hash_mismatch" else None,
                    reason=reason,
                )
            )
            continue
        except FileNotFoundError:
            findings.append(
                QuarantineEvidence(
                    shard_key=shard.object.key,
                    expected_hash=shard.object.checksum,
                    actual_hash=None,
                    reason="missing_object",
                )
            )
            continue
        except ValueError as err:
            reason = "schema_mismatch" if "schema" in str(err).lower() else "unreadable"
            findings.append(
                QuarantineEvidence(
                    shard_key=shard.object.key,
                    expected_hash=shard.object.checksum,
                    actual_hash=None,
                    reason=reason,
                )
            )
            continue
        except OSError:
            findings.append(
                QuarantineEvidence(
                    shard_key=shard.object.key,
                    expected_hash=shard.object.checksum,
                    actual_hash=None,
                    reason="unreadable",
                )
            )
            continue

        if (
            inspection.schema_version != schema_version
            or inspection.normalizer_version != normalizer_version
        ):
            findings.append(
                QuarantineEvidence(
                    shard_key=shard.object.key,
                    expected_hash=None,
                    actual_hash=None,
                    expected_version=f"{schema_version}/{normalizer_version}",
                    actual_version=f"{inspection.schema_version}/{inspection.normalizer_version}",
                    reason="version_mismatch",
                )
            )
    return tuple(findings)


def _sort_key(
    record: NormalizedCandle, shard_index: int, object_key: str
) -> tuple[int, int, str, int, str, str]:
    return (
        record.bar_start_ns,
        record.bar_end_ns,
        str(record.instrument_id),
        shard_index,
        record.observation_key,
        object_key,
    )


class PinnedReader:
    """Stream a pinned shard set deterministically (verify-then-stream)."""

    def __init__(
        self,
        shards: tuple[ShardReference, ...] | list[ShardReference],
        store: ParquetCandleStore,
    ) -> None:
        self._shards = tuple(shards)
        self._store = store

    def stream(self) -> tuple[NormalizedCandle, ...]:
        """Return canonical candles; halt with evidence on any corruption."""
        ordered = sorted(self._shards, key=lambda shard: shard.object.key)
        if ordered:
            evidence = verify_chain(
                ordered,
                self._store,
                ordered[0].schema_version,
                ordered[0].normalizer_version,
            )
            if evidence:
                raise ReplayQuarantinedError(evidence)
        records: list[tuple[NormalizedCandle, int, str]] = []
        for index, shard in enumerate(ordered):
            for record in self._store.read_shard(shard):
                records.append((record, index, shard.object.key))
        records.sort(key=lambda item: _sort_key(item[0], item[1], item[2]))
        deduplicated: dict[tuple[str, int, int], NormalizedCandle] = {}
        for record, _, _ in records:
            key = (
                record.observation_key,
                record.bar_start_ns,
                record.bar_end_ns,
            )
            if key not in deduplicated:
                deduplicated[key] = record
        return tuple(
            sorted(
                deduplicated.values(),
                key=lambda record: (
                    record.bar_start_ns,
                    record.bar_end_ns,
                    str(record.instrument_id),
                    record.observation_key,
                ),
            )
        )


def as_known_at(
    candles: tuple[NormalizedCandle, ...] | list[NormalizedCandle],
    as_of: datetime,
    closed_bars_only: bool = False,
) -> tuple[NormalizedCandle, ...]:
    """Keep only records available at or before the as-of moment."""
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware")
    if closed_bars_only:
        EPOCH = datetime(1970, 1, 1, tzinfo=as_of.tzinfo)
        as_of_ns = int((as_of - EPOCH).total_seconds() * 1_000_000_000)
        return tuple(
            record
            for record in candles
            if record.availability_time <= as_of and record.bar_end_ns <= as_of_ns
        )
    return tuple(record for record in candles if record.availability_time <= as_of)


class StrictReplayReader:
    """Stream a pinned shard set with strict point-in-time and closed-bar guarantees."""

    def __init__(
        self,
        shards: tuple[ShardReference, ...] | list[ShardReference],
        store: ParquetCandleStore,
        expected_manifest_hash: str | None = None,
        expected_partition_epoch: str | int | None = None,
        as_of: datetime | None = None,
        closed_bars_only: bool = True,
    ) -> None:
        self._shards = tuple(shards)
        self._store = store
        self._expected_manifest_hash = expected_manifest_hash
        self._expected_partition_epoch = (
            str(expected_partition_epoch) if expected_partition_epoch is not None else None
        )
        self._as_of = as_of
        self._closed_bars_only = closed_bars_only

    def stream(self) -> tuple[NormalizedCandle, ...]:
        """Verify chain integrity and stream candles strictly known at as_of."""
        if self._as_of is not None and (
            self._as_of.tzinfo is None or self._as_of.utcoffset() is None
        ):
            raise ValueError("as_of must be timezone-aware")

        if self._expected_partition_epoch is not None:
            for shard in self._shards:
                if shard.month != self._expected_partition_epoch:
                    raise ReplayQuarantinedError(
                        (
                            QuarantineEvidence(
                                shard_key=shard.object.key,
                                expected_version=self._expected_partition_epoch,
                                actual_version=shard.month,
                                reason="partition_epoch_mismatch",
                            ),
                        )
                    )

        pinned = PinnedReader(self._shards, self._store)
        candles = pinned.stream()

        if self._as_of is not None:
            candles = as_known_at(
                candles,
                as_of=self._as_of,
                closed_bars_only=self._closed_bars_only,
            )

        return candles
