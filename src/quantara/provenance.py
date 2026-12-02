"""Validated provenance fields shared by ingestion and research records."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID


@dataclass(frozen=True)
class Provenance:
    availability_time: datetime
    ingestion_time: datetime
    event_time: datetime | None = None
    provider_timestamp: datetime | None = None
    processing_time: datetime | None = None
    source_id: UUID | None = None
    ingestion_run_id: UUID | None = None
    schema_version_id: UUID | None = None
    object_uri: str | None = None
    checksum: str | None = None
    supersedes_record_id: UUID | None = None

    def __post_init__(self) -> None:
        timestamp_fields = (
            "event_time",
            "provider_timestamp",
            "availability_time",
            "ingestion_time",
            "processing_time",
        )
        for field_name in timestamp_fields:
            value = getattr(self, field_name)
            if value is None:
                continue
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(f"{field_name} must be timezone-aware")
            object.__setattr__(self, field_name, value.astimezone(UTC))

        if self.ingestion_time < self.availability_time:
            raise ValueError("ingestion_time cannot precede availability_time")
        if self.processing_time is not None and self.processing_time < self.ingestion_time:
            raise ValueError("processing_time cannot precede ingestion_time")
        if self.checksum is not None and re.fullmatch(r"[0-9a-f]{64}", self.checksum) is None:
            raise ValueError("checksum must be a lowercase SHA-256 hex digest")
        if self.object_uri is not None and self.checksum is None:
            raise ValueError("object_uri requires a checksum")
