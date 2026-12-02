from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

import pytest

from quantara.provenance import Provenance


def test_provenance_normalizes_timestamps_to_utc() -> None:
    offset = timezone(timedelta(hours=5, minutes=30))
    availability = datetime(2026, 10, 1, 9, 0, tzinfo=offset)
    provenance = Provenance(
        event_time=datetime(2026, 10, 1, 8, 59, tzinfo=offset),
        availability_time=availability,
        ingestion_time=availability + timedelta(seconds=1),
        processing_time=availability + timedelta(seconds=2),
        source_id=uuid4(),
        ingestion_run_id=uuid4(),
        schema_version_id=uuid4(),
    )

    assert provenance.availability_time.utcoffset() == timedelta(0)
    assert provenance.event_time == datetime(2026, 10, 1, 3, 29, tzinfo=UTC)


def test_provenance_rejects_naive_timestamps() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        Provenance(
            availability_time=datetime(2026, 10, 1),
            ingestion_time=datetime(2026, 10, 1, tzinfo=UTC),
        )


def test_provenance_rejects_ingestion_before_availability() -> None:
    now = datetime.now(UTC)
    with pytest.raises(ValueError, match="cannot precede"):
        Provenance(availability_time=now, ingestion_time=now - timedelta(seconds=1))


def test_provenance_requires_checksum_for_object_reference() -> None:
    now = datetime.now(UTC)
    with pytest.raises(ValueError, match="requires a checksum"):
        Provenance(availability_time=now, ingestion_time=now, object_uri="file:///data/object")
