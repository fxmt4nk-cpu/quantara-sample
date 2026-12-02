"""Point-in-time read gate and seeded deterministic draws (Phase 4 rulings R2, R6).

Research reads are never "latest data": every read states the moment it pretends
to be, and every stochastic draw is reproducible from its seed and provably
bounded so an experiment cannot silently keep sampling until it wins.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from quantara.market_data import NormalizedCandle
from quantara.replay import as_known_at

__all__ = [
    "PointInTimeQuery",
    "PointInTimeRecord",
    "PointInTimeViolationError",
    "SeededDraws",
    "query_pit_records",
    "read_as_of",
]


@dataclass(frozen=True, slots=True)
class PointInTimeRecord:
    """Bi-temporal research record binding effective time and known-at time (Stage 1)."""

    effective_time: datetime
    known_at: datetime
    value: Any
    revision_id: str
    source: str
    dataset_manifest_hash: str
    availability_policy: str = "strict_cutoff"
    partition_epoch: str | int | None = None

    def __post_init__(self) -> None:
        if self.effective_time.tzinfo is None or self.effective_time.utcoffset() is None:
            raise ValueError("effective_time must be timezone-aware")
        if self.known_at.tzinfo is None or self.known_at.utcoffset() is None:
            raise ValueError("known_at must be timezone-aware")
        if not self.revision_id.strip():
            raise ValueError("revision_id cannot be empty")
        if not self.source.strip():
            raise ValueError("source cannot be empty")
        if not self.dataset_manifest_hash.strip():
            raise ValueError("dataset_manifest_hash cannot be empty")
        if not self.availability_policy.strip():
            raise ValueError("availability_policy cannot be empty")


@dataclass(frozen=True, slots=True)
class PointInTimeQuery:
    """Bi-temporal query specification enforcing anti-leakage invariants."""

    decision_time: datetime
    expected_manifest_hash: str | None = None
    partition_epoch: str | int | None = None
    availability_policy: str | None = None
    min_vendor_delay_seconds: int = 60

    def __post_init__(self) -> None:
        if self.decision_time.tzinfo is None or self.decision_time.utcoffset() is None:
            raise ValueError("decision_time must be timezone-aware")
        if self.min_vendor_delay_seconds < 0:
            raise ValueError("min_vendor_delay_seconds cannot be negative")


class PointInTimeViolationError(RuntimeError):
    """Raised when point-in-time anti-leakage invariants are breached."""


def query_pit_records(
    records: Sequence[PointInTimeRecord],
    decision_time: datetime | PointInTimeQuery,
    expected_manifest_hash: str | None = None,
    partition_epoch: str | int | None = None,
    availability_policy: str | None = None,
    min_vendor_delay_seconds: int = 60,
) -> tuple[PointInTimeRecord, ...]:
    """Filter records strictly known at decision_time minus vendor delay buffer.

    Invariants:
    1. decision_time must be timezone-aware.
    2. known_at <= decision_time - min_vendor_delay_seconds.
    3. If expected_manifest_hash provided, dataset_manifest_hash must match.
    4. If partition_epoch provided, record.partition_epoch must match.
    5. If availability_policy provided, record.availability_policy must match.
    6. For multiple revisions of the same effective_time, returns only the latest revision
       known at or before the cutoff.
    """
    if isinstance(decision_time, PointInTimeQuery):
        query = decision_time
        dt = query.decision_time
        manifest = query.expected_manifest_hash or expected_manifest_hash
        part = query.partition_epoch if query.partition_epoch is not None else partition_epoch
        policy = query.availability_policy or availability_policy
        delay = query.min_vendor_delay_seconds
    else:
        dt = decision_time
        manifest = expected_manifest_hash
        part = partition_epoch
        policy = availability_policy
        delay = min_vendor_delay_seconds

    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("decision_time must be timezone-aware")
    if delay < 0:
        raise ValueError("min_vendor_delay_seconds cannot be negative")

    cutoff = dt - timedelta(seconds=delay)

    valid_records: list[PointInTimeRecord] = []
    for r in records:
        if manifest is not None and r.dataset_manifest_hash != manifest:
            raise PointInTimeViolationError(
                f"Manifest hash mismatch: record has '{r.dataset_manifest_hash}', "
                f"expected '{manifest}'"
            )
        if (
            part is not None
            and r.partition_epoch is not None
            and str(r.partition_epoch) != str(part)
        ):
            raise PointInTimeViolationError(
                f"Partition epoch mismatch: record has '{r.partition_epoch}', expected '{part}'"
            )
        if policy is not None and r.availability_policy != policy:
            raise PointInTimeViolationError(
                f"Availability policy mismatch: record has '{r.availability_policy}', "
                f"expected '{policy}'"
            )
        if r.known_at <= cutoff:
            valid_records.append(r)

    latest_revisions: dict[tuple[str, datetime], PointInTimeRecord] = {}
    for r in valid_records:
        key = (r.source, r.effective_time)
        if key not in latest_revisions or r.known_at > latest_revisions[key].known_at:
            latest_revisions[key] = r

    return tuple(sorted(latest_revisions.values(), key=lambda r: (r.effective_time, r.source)))


def read_as_of(
    candles: Sequence[NormalizedCandle],
    as_of: datetime | None,
    closed_bars_only: bool = False,
) -> tuple[NormalizedCandle, ...]:
    """Return the candles known at ``as_of``; an explicit moment is mandatory.

    Raises ``ValueError`` when ``as_of`` is missing or naive - a research read
    without a point-in-time cutoff is exactly the leak this gate exists to stop.
    When ``closed_bars_only=True``, strictly enforces ADR-14 closed-bar causality.
    """
    if as_of is None:
        raise ValueError("as_of is required: research reads must be point-in-time")
    if as_of.tzinfo is None or as_of.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware")
    return as_known_at(list(candles), as_of, closed_bars_only=closed_bars_only)


class SeededDraws:
    """Deterministic pseudo-random draws with a hard per-experiment cap (R6).

    The same seed always yields the same sequence and the same draw count;
    exceeding ``max_draws`` raises instead of quietly continuing.
    """

    def __init__(self, seed: int, max_draws: int) -> None:
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise ValueError("seed must be an int")
        if isinstance(max_draws, bool) or not isinstance(max_draws, int) or max_draws < 1:
            raise ValueError("max_draws must be a positive int")
        self._seed = seed
        self._max_draws = max_draws
        self._rng = random.Random(seed)
        self._draw_count = 0

    @property
    def seed(self) -> int:
        return self._seed

    @property
    def max_draws(self) -> int:
        return self._max_draws

    @property
    def draw_count(self) -> int:
        """How many draws this instance has issued so far."""
        return self._draw_count

    @property
    def remaining(self) -> int:
        return self._max_draws - self._draw_count

    def draw(self) -> float:
        """Issue the next draw in the seeded sequence."""
        if self._draw_count >= self._max_draws:
            raise ValueError(f"max_draws ({self._max_draws}) exceeded for this experiment")
        self._draw_count += 1
        return self._rng.random()
