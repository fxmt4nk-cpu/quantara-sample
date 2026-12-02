"""Immutable inputs, mappings, configuration, and trace for normalization."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from uuid import UUID

from quantara.market_data import (
    InstrumentMapping,
    InstrumentRef,
    InstrumentSpecification,
    NormalizedCandle,
    QuoteEvent,
    RawPage,
    Timeframe,
    VolumeUnit,
)


class CandleTimestampSemantics(StrEnum):
    BAR_START = "bar_start"
    BAR_END = "bar_end"


class EpochTimestampUnit(StrEnum):
    SECONDS = "seconds"
    MILLISECONDS = "milliseconds"
    MICROSECONDS = "microseconds"
    NANOSECONDS = "nanoseconds"

    @property
    def nanoseconds(self) -> int:
        return {
            EpochTimestampUnit.SECONDS: 1_000_000_000,
            EpochTimestampUnit.MILLISECONDS: 1_000_000,
            EpochTimestampUnit.MICROSECONDS: 1_000,
            EpochTimestampUnit.NANOSECONDS: 1,
        }[self]


@dataclass(frozen=True)
class ProviderFieldMapping:
    """Explicit canonical-field to provider-field map; no guessing is performed."""

    fields: Mapping[str, str]

    def __post_init__(self) -> None:
        copied = dict(self.fields)
        if any(
            not isinstance(canonical, str)
            or not canonical
            or not isinstance(provider, str)
            or not provider
            for canonical, provider in copied.items()
        ):
            raise ValueError("field mappings must contain non-empty string names")
        object.__setattr__(self, "fields", MappingProxyType(copied))

    def provider_field(self, canonical_field: str) -> str | None:
        return self.fields.get(canonical_field)


@dataclass(frozen=True)
class NormalizationConfig:
    """Behavioral normalization settings with a stable configuration identity."""

    version: str
    field_mapping: ProviderFieldMapping
    timeframe_aliases: tuple[tuple[str, Timeframe], ...] = ()
    timestamp_semantics: CandleTimestampSemantics = CandleTimestampSemantics.BAR_START
    epoch_timestamp_unit: EpochTimestampUnit | None = None
    volume_unit: VolumeUnit | None = None
    volume_required: bool = False
    configuration_version_id: UUID | None = None

    def __post_init__(self) -> None:
        if not self.version or len(self.version.encode("utf-8")) > 256:
            raise ValueError("version must contain 1 to 256 UTF-8 bytes")
        object.__setattr__(
            self,
            "timestamp_semantics",
            CandleTimestampSemantics(self.timestamp_semantics),
        )
        if self.epoch_timestamp_unit is not None:
            object.__setattr__(
                self, "epoch_timestamp_unit", EpochTimestampUnit(self.epoch_timestamp_unit)
            )
        if self.volume_unit is not None:
            object.__setattr__(self, "volume_unit", VolumeUnit(self.volume_unit))
        aliases: dict[str, Timeframe] = {}
        for alias, timeframe in self.timeframe_aliases:
            if not alias or alias in aliases:
                raise ValueError("timeframe aliases must be non-empty and unique")
            mapped_timeframe = Timeframe(timeframe)
            try:
                canonical_timeframe = Timeframe(alias)
            except ValueError:
                canonical_timeframe = None
            if canonical_timeframe is not None and canonical_timeframe is not mapped_timeframe:
                raise ValueError("timeframe aliases cannot redefine canonical values")
            aliases[alias] = mapped_timeframe
        object.__setattr__(
            self,
            "timeframe_aliases",
            tuple(sorted(aliases.items(), key=lambda item: item[0])),
        )
        if self.volume_required and self.volume_unit is None:
            raise ValueError("required volume needs an explicit volume_unit")

    @property
    def configuration_hash(self) -> str:
        identity = {
            "version": self.version,
            "field_mapping": dict(sorted(self.field_mapping.fields.items())),
            "timeframe_aliases": [
                (alias, timeframe.value) for alias, timeframe in self.timeframe_aliases
            ],
            "timestamp_semantics": self.timestamp_semantics.value,
            "epoch_timestamp_unit": (
                self.epoch_timestamp_unit.value if self.epoch_timestamp_unit is not None else None
            ),
            "volume_unit": self.volume_unit.value if self.volume_unit is not None else None,
            "volume_required": self.volume_required,
            "decimal_precision": 38,
            "decimal_scale": 18,
            "binary_float_policy": "reject",
        }
        canonical = json.dumps(
            identity, sort_keys=True, separators=(",", ":"), ensure_ascii=True
        ).encode("ascii")
        return hashlib.sha256(canonical).hexdigest()


@dataclass(frozen=True)
class NormalizationContext:
    """All non-observation inputs that affect lineage or canonical metadata."""

    instrument: InstrumentRef
    mapping: InstrumentMapping
    specification: InstrumentSpecification
    run_id: UUID
    availability_time: datetime
    ingestion_time: datetime
    processing_time: datetime | None = None
    raw_page: RawPage | None = None
    provider_timestamp: datetime | None = None
    raw_checksum: str | None = None


@dataclass(frozen=True)
class NormalizationTrace:
    source_id: UUID
    mapping_id: UUID
    instrument_id: UUID
    specification_id: UUID
    run_id: UUID
    normalization_version: str
    configuration_hash: str
    configuration_version_id: UUID | None
    raw_checksum: str | None
    request_key: str | None
    page_number: int | None
    provider_timestamp: datetime | None
    provider_timestamp_ns: int | None


@dataclass(frozen=True)
class NormalizationResult:
    observation: NormalizedCandle | QuoteEvent
    trace: NormalizationTrace


__all__ = [
    "CandleTimestampSemantics",
    "EpochTimestampUnit",
    "NormalizationConfig",
    "NormalizationContext",
    "NormalizationResult",
    "NormalizationTrace",
    "ProviderFieldMapping",
]
