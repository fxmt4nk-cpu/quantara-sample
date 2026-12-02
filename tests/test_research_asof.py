"""Failing-first tests for the point-in-time read gate and seeded draws (R2, R6)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest

from quantara.market_data import NormalizedCandle, Timeframe, VolumeUnit
from quantara.research.asof import (
    PointInTimeQuery,
    PointInTimeRecord,
    PointInTimeViolationError,
    SeededDraws,
    query_pit_records,
    read_as_of,
)

SOURCE_ID = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
INSTRUMENT_ID = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
SPECIFICATION_ID = UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc")
MAPPING_ID = UUID("dddddddd-dddd-4ddd-8ddd-dddddddddddd")
RUN_ID = UUID("eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee")
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def candle(start: datetime, *, available: datetime | None = None) -> NormalizedCandle:
    start_ns = int((start - EPOCH).total_seconds() * 1_000_000_000)
    moment = available or start
    return NormalizedCandle(
        instrument_id=INSTRUMENT_ID,
        specification_id=SPECIFICATION_ID,
        source_id=SOURCE_ID,
        mapping_id=MAPPING_ID,
        run_id=RUN_ID,
        timeframe=Timeframe.M1,
        bar_start_ns=start_ns,
        bar_end_ns=start_ns + 60_000_000_000,
        open=Decimal("1.00"),
        high=Decimal("1.10"),
        low=Decimal("0.90"),
        close=Decimal("1.05"),
        volume=Decimal("2.5"),
        volume_unit=VolumeUnit.BASE,
        availability_time=moment,
        ingestion_time=moment,
        normalizer_version="v1",
    )


MOMENT = datetime(2026, 1, 15, 9, 30, tzinfo=UTC)


def test_read_as_of_requires_an_as_of_moment() -> None:
    with pytest.raises(ValueError, match="required"):
        read_as_of([candle(MOMENT)], None)


def test_read_as_of_rejects_naive_as_of() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        read_as_of([candle(MOMENT)], MOMENT.replace(tzinfo=None))


def test_read_as_of_excludes_records_that_arrived_later() -> None:
    known = candle(MOMENT - timedelta(minutes=5))
    leaked = candle(MOMENT - timedelta(minutes=5), available=MOMENT + timedelta(minutes=1))

    result = read_as_of([known, leaked], MOMENT)

    assert result == (known,)


def test_read_as_of_returns_tuple_of_the_same_records() -> None:
    records = (candle(MOMENT - timedelta(minutes=1)), candle(MOMENT))

    assert read_as_of(list(records), MOMENT) == records


def test_same_seed_produces_identical_draw_sequence_and_count() -> None:
    first = SeededDraws(seed=1234, max_draws=50)
    second = SeededDraws(seed=1234, max_draws=50)

    first_values = [first.draw() for _ in range(20)]
    second_values = [second.draw() for _ in range(20)]

    assert first_values == second_values
    assert first.draw_count == second.draw_count == 20


def test_different_seeds_produce_different_sequences() -> None:
    one = SeededDraws(seed=1, max_draws=50)
    other = SeededDraws(seed=2, max_draws=50)

    assert [one.draw() for _ in range(10)] != [other.draw() for _ in range(10)]


def test_draws_are_bounded_by_max_draws() -> None:
    draws = SeededDraws(seed=7, max_draws=3)

    for _ in range(3):
        draws.draw()

    assert draws.draw_count == 3
    assert draws.remaining == 0
    with pytest.raises(ValueError, match="max_draws"):
        draws.draw()
    assert draws.draw_count == 3


def test_draw_count_never_decreases() -> None:
    draws = SeededDraws(seed=7, max_draws=3)
    draws.draw()
    seen = draws.draw_count
    draws.draw()

    assert draws.draw_count == seen + 1


def test_rejects_invalid_seed_and_max_draws() -> None:
    with pytest.raises(ValueError, match="seed"):
        SeededDraws(seed=True, max_draws=3)
    with pytest.raises(ValueError, match="max_draws"):
        SeededDraws(seed=1, max_draws=0)
    with pytest.raises(ValueError, match="max_draws"):
        SeededDraws(seed=1, max_draws=-1)


def test_point_in_time_query_validation() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        PointInTimeQuery(decision_time=datetime(2026, 1, 1, 12, 0))

    with pytest.raises(ValueError, match="cannot be negative"):
        PointInTimeQuery(decision_time=MOMENT, min_vendor_delay_seconds=-5)


def test_query_pit_records_with_query_object() -> None:
    rec = PointInTimeRecord(
        effective_time=MOMENT - timedelta(minutes=10),
        known_at=MOMENT - timedelta(minutes=5),
        value=Decimal("100"),
        revision_id="r1",
        source="macro",
        dataset_manifest_hash="hash123",
        availability_policy="strict_cutoff",
        partition_epoch="2026-01",
    )

    query = PointInTimeQuery(
        decision_time=MOMENT,
        expected_manifest_hash="hash123",
        partition_epoch="2026-01",
        availability_policy="strict_cutoff",
        min_vendor_delay_seconds=60,
    )

    res = query_pit_records([rec], query)
    assert len(res) == 1
    assert res[0].value == Decimal("100")


def test_query_pit_records_mismatches_raise_violation() -> None:
    rec = PointInTimeRecord(
        effective_time=MOMENT - timedelta(minutes=10),
        known_at=MOMENT - timedelta(minutes=5),
        value=Decimal("100"),
        revision_id="r1",
        source="macro",
        dataset_manifest_hash="hash123",
        availability_policy="strict_cutoff",
        partition_epoch="2026-01",
    )

    with pytest.raises(PointInTimeViolationError, match="Partition epoch mismatch"):
        query_pit_records(
            [rec],
            MOMENT,
            expected_manifest_hash="hash123",
            partition_epoch="2026-02",
        )

    with pytest.raises(PointInTimeViolationError, match="Availability policy mismatch"):
        query_pit_records(
            [rec],
            MOMENT,
            expected_manifest_hash="hash123",
            availability_policy="delayed",
        )


def test_read_as_of_closed_bars_only() -> None:
    # Bar 1: 9:28 - 9:29 (closed before 9:30)
    b1 = candle(MOMENT - timedelta(minutes=2))
    # Bar 2: 9:29:30 - 9:30:30 (ends AFTER 9:30)
    start_ns = int((MOMENT - timedelta(seconds=30) - EPOCH).total_seconds() * 1_000_000_000)
    b2 = NormalizedCandle(
        instrument_id=INSTRUMENT_ID,
        specification_id=SPECIFICATION_ID,
        source_id=SOURCE_ID,
        mapping_id=MAPPING_ID,
        run_id=RUN_ID,
        timeframe=Timeframe.M1,
        bar_start_ns=start_ns,
        bar_end_ns=start_ns + 60_000_000_000,
        open=Decimal("1.00"),
        high=Decimal("1.10"),
        low=Decimal("0.90"),
        close=Decimal("1.05"),
        volume=Decimal("2.5"),
        volume_unit=VolumeUnit.BASE,
        availability_time=MOMENT,
        ingestion_time=MOMENT,
        normalizer_version="v1",
    )

    # Without closed_bars_only: both return because availability <= MOMENT
    assert read_as_of([b1, b2], MOMENT, closed_bars_only=False) == (b1, b2)

    # With closed_bars_only: only b1 returns because b2 bar_end_ns > MOMENT
    assert read_as_of([b1, b2], MOMENT, closed_bars_only=True) == (b1,)
