"""Deterministic, provider-neutral market-data quality evaluation."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from enum import StrEnum
from types import MappingProxyType
from uuid import UUID

from quantara.market_data import (
    InstrumentMapping,
    InstrumentRef,
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    QuoteEvent,
    Timeframe,
    VolumeUnit,
)

type Observation = NormalizedCandle | QuoteEvent
_NANOSECONDS_PER_SECOND = 1_000_000_000
_MIN_INT64 = -(2**63)
_MAX_INT64 = 2**63 - 1
_MAX_DECIMAL = Decimal("1e20")
_DECIMAL_QUANTUM = Decimal("1e-18")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_SEVERITY_ORDER = {"accept": 0, "warning": 1, "reject": 2}


class QualitySeverity(StrEnum):
    ACCEPT = "accept"
    WARNING = "warning"
    REJECT = "reject"


class CoverageStatus(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class ExpectedInterval:
    """A caller-supplied expected half-open interval, in UTC epoch nanoseconds."""

    start_ns: int
    end_ns: int
    instrument_id: UUID | None = None
    timeframe: Timeframe | None = None

    def __post_init__(self) -> None:
        if (
            isinstance(self.start_ns, bool)
            or isinstance(self.end_ns, bool)
            or not isinstance(self.start_ns, int)
            or not isinstance(self.end_ns, int)
        ):
            raise TypeError("expected interval bounds must be integer nanoseconds")
        if self.start_ns < _MIN_INT64 or self.end_ns > _MAX_INT64:
            raise ValueError("expected interval bounds must fit signed int64")
        if self.end_ns <= self.start_ns:
            raise ValueError("expected intervals must be non-empty and half-open")
        if (self.instrument_id is None) != (self.timeframe is None):
            raise ValueError("expected interval identity requires both instrument and timeframe")
        if self.instrument_id is not None and not isinstance(self.instrument_id, UUID):
            raise TypeError("expected interval instrument_id must be a UUID")
        if self.timeframe is not None:
            object.__setattr__(self, "timeframe", Timeframe(self.timeframe))


@dataclass(frozen=True)
class QualityPage:
    """Page coverage metadata used to detect overlapping provider pages."""

    request_key: str
    page_number: int
    start_ns: int
    end_ns: int

    def __post_init__(self) -> None:
        if not self.request_key:
            raise ValueError("request_key must not be empty")
        if isinstance(self.page_number, bool) or not isinstance(self.page_number, int):
            raise TypeError("page_number must be an integer")
        if self.page_number < 0:
            raise ValueError("page_number must be non-negative")
        ExpectedInterval(self.start_ns, self.end_ns)


@dataclass(frozen=True)
class QualityPolicy:
    """Explicit instrument-level exceptions and suspicious-jump thresholds."""

    version: str = "quality-policy.v1"
    allow_zero_prices: frozenset[UUID] = frozenset()
    reject_crossed_quotes: frozenset[UUID] = frozenset()
    max_price_change_ratio: Mapping[UUID, Decimal] = field(default_factory=dict)
    reject_price_jumps: frozenset[UUID] = frozenset()

    def __post_init__(self) -> None:
        if not self.version or len(self.version.encode("utf-8")) > 256:
            raise ValueError("policy version must contain 1 to 256 UTF-8 bytes")
        object.__setattr__(self, "allow_zero_prices", frozenset(self.allow_zero_prices))
        object.__setattr__(self, "reject_crossed_quotes", frozenset(self.reject_crossed_quotes))
        object.__setattr__(self, "reject_price_jumps", frozenset(self.reject_price_jumps))
        all_instruments = (
            self.allow_zero_prices | self.reject_crossed_quotes | self.reject_price_jumps
        ) | frozenset(self.max_price_change_ratio)
        if any(not isinstance(instrument_id, UUID) for instrument_id in all_instruments):
            raise TypeError("quality policy instrument identifiers must be UUIDs")
        thresholds = dict(self.max_price_change_ratio)
        for instrument_id, threshold in thresholds.items():
            if not isinstance(instrument_id, UUID):
                raise TypeError("price-jump policy keys must be instrument UUIDs")
            if (
                not isinstance(threshold, Decimal)
                or not threshold.is_finite()
                or threshold <= 0
                or not _is_representable(threshold)
            ):
                raise ValueError(
                    "price-jump thresholds must be finite positive Decimal(38,18) values"
                )
        object.__setattr__(self, "max_price_change_ratio", MappingProxyType(thresholds))

    def fingerprint(self) -> str:
        payload = {
            "version": self.version,
            "allow_zero_prices": sorted(str(item) for item in self.allow_zero_prices),
            "reject_crossed_quotes": sorted(str(item) for item in self.reject_crossed_quotes),
            "max_price_change_ratio": {
                str(key): str(value)
                for key, value in sorted(
                    self.max_price_change_ratio.items(), key=lambda pair: str(pair[0])
                )
            },
            "reject_price_jumps": sorted(str(item) for item in self.reject_price_jumps),
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("ascii")
        return hashlib.sha256(canonical).hexdigest()


@dataclass(frozen=True)
class QualityCheckResult:
    check_name: str
    check_version: str
    severity: QualitySeverity
    passed: bool
    evaluated_count: int
    affected_count: int
    affected_range_start_ns: int | None
    affected_range_end_ns: int | None
    affected_observation_keys: tuple[str, ...]
    details: Mapping[str, object]


@dataclass(frozen=True)
class QualityReport:
    run_id: UUID
    manifest_id: UUID | None
    policy_version: str
    policy_fingerprint: str
    results: tuple[QualityCheckResult, ...]
    accepted_observations: tuple[Observation, ...]
    rejected_observation_keys: tuple[str, ...]
    provenance_references: tuple[Mapping[str, object], ...]
    duplicate_noop_count: int
    coverage_status: CoverageStatus

    @property
    def severity(self) -> QualitySeverity:
        return max(
            (result.severity for result in self.results),
            key=lambda severity: _SEVERITY_ORDER[severity.value],
            default=QualitySeverity.ACCEPT,
        )


@dataclass(frozen=True)
class _Reference:
    instrument: InstrumentRef
    mapping: InstrumentMapping
    specification: InstrumentSpecification


def evaluate_quality(
    observations: Iterable[Observation],
    *,
    run_id: UUID,
    instruments: Sequence[InstrumentRef] = (),
    mappings: Sequence[InstrumentMapping] = (),
    specifications: Sequence[InstrumentSpecification] = (),
    expected_intervals: Sequence[ExpectedInterval] = (),
    pages: Sequence[QualityPage] = (),
    declared_partial: bool = False,
    manifest_id: UUID | None = None,
    policy: QualityPolicy | None = None,
) -> QualityReport:
    """Evaluate immutable normalized evidence without clocks, I/O, or mutation."""
    if not isinstance(run_id, UUID):
        raise TypeError("run_id must be a UUID")
    if manifest_id is not None and not isinstance(manifest_id, UUID):
        raise TypeError("manifest_id must be a UUID when provided")
    records = tuple(observations)
    active_policy = QualityPolicy() if policy is None else policy
    keys = tuple(_record_key(record, index) for index, record in enumerate(records))
    check_results: list[QualityCheckResult] = []
    rejected: set[str] = set()

    schema_issues: dict[int, tuple[str, ...]] = {}
    for index, record in enumerate(records):
        issues = _schema_issues(record, run_id)
        if issues:
            schema_issues[index] = issues
            rejected.add(keys[index])
    check_results.append(
        _result(
            "schema_required_fields",
            "1",
            QualitySeverity.REJECT if schema_issues else QualitySeverity.ACCEPT,
            len(records),
            [keys[index] for index in schema_issues],
            {
                "issues": [
                    {"observation_key": keys[index], "fields": list(fields)}
                    for index, fields in sorted(schema_issues.items())
                ],
                "policy_version": active_policy.version,
            },
            _ranges(records, schema_issues),
        )
    )

    schema_valid = [i for i in range(len(records)) if i not in schema_issues]
    timestamp_issues: dict[int, tuple[str, ...]] = {}
    for index in schema_valid:
        problems = _timestamp_issues(records[index])
        if problems:
            timestamp_issues[index] = problems
            rejected.add(keys[index])
    check_results.append(
        _result(
            "timestamp_interval_validation",
            "1",
            QualitySeverity.REJECT if timestamp_issues else QualitySeverity.ACCEPT,
            len(schema_valid),
            [keys[index] for index in timestamp_issues],
            {
                "issues": [
                    {"observation_key": keys[index], "fields": list(fields)}
                    for index, fields in sorted(timestamp_issues.items())
                ],
                "interval_semantics": "[start,end)",
            },
            _ranges(records, timestamp_issues),
        )
    )
    timestamp_valid = [index for index in schema_valid if index not in timestamp_issues]

    _references, reference_issues = _resolve_references(
        records, timestamp_valid, instruments, mappings, specifications
    )
    rejected.update(keys[index] for index in reference_issues)
    check_results.append(
        _result(
            "instrument_mapping_specification_resolution",
            "1",
            QualitySeverity.REJECT if reference_issues else QualitySeverity.ACCEPT,
            len(timestamp_valid),
            [keys[index] for index in reference_issues],
            {
                "issues": [
                    {"observation_key": keys[index], "reasons": reference_issues[index]}
                    for index in sorted(reference_issues)
                ]
            },
            _ranges(records, reference_issues),
        )
    )

    ohlc_issues: dict[int, tuple[str, ...]] = {}
    for index in timestamp_valid:
        record = records[index]
        if isinstance(record, NormalizedCandle):
            open_value = _require_decimal(record.open)
            high_value = _require_decimal(record.high)
            low_value = _require_decimal(record.low)
            close_value = _require_decimal(record.close)
            if not (
                low_value <= min(open_value, close_value)
                and max(open_value, close_value) <= high_value
            ):
                ohlc_issues[index] = ("ohlc_enclosure",)
                rejected.add(keys[index])
    check_results.append(
        _result(
            "ohlc_relationships",
            "1",
            QualitySeverity.REJECT if ohlc_issues else QualitySeverity.ACCEPT,
            sum(isinstance(records[i], NormalizedCandle) for i in timestamp_valid),
            [keys[index] for index in ohlc_issues],
            {
                "issues": [
                    {"observation_key": keys[index], "fields": list(fields)}
                    for index, fields in sorted(ohlc_issues.items())
                ]
            },
            _ranges(records, ohlc_issues),
        )
    )

    price_issues: dict[int, tuple[str, ...]] = {}
    for index in timestamp_valid:
        reference = _references.get(index)
        problems = _price_volume_issues(
            records[index],
            active_policy,
            reference.specification if reference is not None else None,
        )
        if problems:
            price_issues[index] = problems
            rejected.add(keys[index])
    check_results.append(
        _result(
            "price_quantity_volume_validation",
            "1",
            QualitySeverity.REJECT if price_issues else QualitySeverity.ACCEPT,
            len(timestamp_valid),
            [keys[index] for index in price_issues],
            {
                "issues": [
                    {"observation_key": keys[index], "fields": list(fields)}
                    for index, fields in sorted(price_issues.items())
                ],
                "volume_missing_policy": "preserve_null",
                "zero_prices_allowed_for": sorted(
                    str(value) for value in active_policy.allow_zero_prices
                ),
            },
            _ranges(records, price_issues),
        )
    )

    (
        duplicate_issues,
        duplicate_noop_count,
        unique_indexes,
        duplicate_noop_indexes,
    ) = _deduplicate(records, timestamp_valid)
    duplicate_affected_indexes = tuple(
        sorted(
            {index for indexes in duplicate_issues.values() for index in indexes}
            | set(duplicate_noop_indexes)
        )
    )
    rejected.update(keys[index] for indexes in duplicate_issues.values() for index in indexes)
    check_results.append(
        _result(
            "natural_observation_duplicates",
            "1",
            QualitySeverity.REJECT if duplicate_issues else QualitySeverity.ACCEPT,
            len(records),
            [keys[index] for index in duplicate_affected_indexes],
            {
                "conflicts": [
                    {
                        "natural_observation_key": natural_key,
                        "observation_keys": sorted(keys[index] for index in indexes),
                        "revision_evidence": [records[index].revision_key for index in indexes],
                    }
                    for natural_key, indexes in sorted(duplicate_issues.items())
                ],
                "identical_duplicate_noop_count": duplicate_noop_count,
                "identical_duplicate_noop_keys": sorted(
                    keys[index] for index in duplicate_noop_indexes
                ),
            },
            _ranges(
                records,
                {
                    index: ("conflicting_duplicate",)
                    for indexes in duplicate_issues.values()
                    for index in indexes
                },
            ),
        )
    )

    preliminary_valid = [index for index in unique_indexes if keys[index] not in rejected]
    out_of_order = _ordering_regressions(records, preliminary_valid)
    check_results.append(
        _result(
            "provider_ordering",
            "1",
            QualitySeverity.WARNING if out_of_order else QualitySeverity.ACCEPT,
            len(preliminary_valid),
            [keys[index] for index in out_of_order],
            {
                "regressions": [
                    {"observation_key": keys[index], "input_index": index} for index in out_of_order
                ],
                "output_order": [
                    "event_time_ascending",
                    "instrument_uuid_ascending",
                    "event_type",
                    "source_uuid_ascending",
                    "provider_sequence_ascending_nulls_last",
                    "observation_key_ascending",
                ],
            },
            _ranges(records, {index: ("provider_order_regression",) for index in out_of_order}),
        )
    )

    page_overlaps = _page_overlaps(pages)
    overlapped_pages = sorted(
        {
            f"page:{request_key}:{page_number}"
            for request_key, left, right, _, _ in page_overlaps
            for page_number in (left, right)
        }
    )
    check_results.append(
        _result(
            "overlapping_provider_pages",
            "1",
            QualitySeverity.WARNING if page_overlaps else QualitySeverity.ACCEPT,
            len(pages),
            overlapped_pages,
            {
                "overlaps": [
                    {
                        "request_key": request_key,
                        "page_numbers": [left, right],
                        "overlap_start_ns": start,
                        "overlap_end_ns": end,
                    }
                    for request_key, left, right, start, end in page_overlaps
                ]
            },
            [(start, end) for _, _, _, start, end in page_overlaps],
        )
    )

    jump_issues, jump_rejects = _price_jumps(records, preliminary_valid, active_policy)
    rejected.update(keys[index] for index in jump_rejects)
    jump_indexes = tuple(sorted({index for index, _, _, _ in jump_issues}))
    check_results.append(
        _result(
            "suspicious_price_jumps",
            "1",
            (
                QualitySeverity.REJECT
                if jump_rejects
                else QualitySeverity.WARNING
                if jump_indexes
                else QualitySeverity.ACCEPT
            ),
            sum(isinstance(records[i], NormalizedCandle) for i in preliminary_valid),
            [keys[index] for index in jump_indexes],
            {
                "jumps": [
                    {
                        "observation_key": keys[index],
                        "previous_observation_key": keys[previous],
                        "change_ratio": str(ratio),
                        "threshold": str(threshold),
                        "rejected": index in jump_rejects,
                    }
                    for index, previous, ratio, threshold in jump_issues
                ],
                "thresholds_configured_for": sorted(
                    str(value) for value in active_policy.max_price_change_ratio
                ),
            },
            _ranges(records, {index: ("suspicious_price_jump",) for index in jump_indexes}),
            passed=not jump_rejects,
        )
    )

    crossed, crossed_rejects = _crossed_quotes(records, preliminary_valid, active_policy)
    rejected.update(keys[index] for index in crossed_rejects)
    check_results.append(
        _result(
            "crossed_bid_ask_quotes",
            "1",
            (
                QualitySeverity.REJECT
                if crossed_rejects
                else QualitySeverity.WARNING
                if crossed
                else QualitySeverity.ACCEPT
            ),
            sum(isinstance(records[i], QuoteEvent) for i in preliminary_valid),
            [keys[index] for index in crossed],
            {
                "crossed_quotes": _crossed_quote_details(records, crossed, crossed_rejects, keys),
                "explicit_reject_rule_for": sorted(
                    str(value) for value in active_policy.reject_crossed_quotes
                ),
            },
            _ranges(records, {index: ("crossed_bid_ask",) for index in crossed}),
            passed=not crossed_rejects,
        )
    )

    coverage_status, missing_intervals = _coverage(
        records,
        preliminary_valid,
        expected_intervals,
        rejected,
        keys,
        declared_partial,
    )
    coverage_warn = coverage_status is CoverageStatus.PARTIAL or (
        coverage_status is CoverageStatus.UNKNOWN and declared_partial
    )
    check_results.append(
        _result(
            "expected_interval_coverage",
            "1",
            QualitySeverity.WARNING
            if coverage_warn or missing_intervals
            else QualitySeverity.ACCEPT,
            len(expected_intervals),
            [f"gap:{interval.start_ns}:{interval.end_ns}" for interval in missing_intervals],
            {
                "status": coverage_status.value,
                "expected_interval_count": len(expected_intervals),
                "observed_interval_count": len(
                    _observed_intervals(records, preliminary_valid, rejected, keys)
                ),
                "missing_intervals": [
                    {"start_ns": interval.start_ns, "end_ns": interval.end_ns}
                    for interval in missing_intervals
                ],
                "declared_partial": declared_partial,
                "fabricated_records": 0,
            },
            [
                (interval.start_ns, interval.end_ns)
                for interval in (
                    missing_intervals
                    if missing_intervals
                    else expected_intervals
                    if coverage_status is CoverageStatus.PARTIAL
                    else ()
                )
            ],
            passed=True,
        )
    )

    final_indexes = [index for index in unique_indexes if keys[index] not in rejected]
    accepted = tuple(
        records[index] for index in sorted(final_indexes, key=lambda item: _sort_key(records[item]))
    )
    return QualityReport(
        run_id=run_id,
        manifest_id=manifest_id,
        policy_version=active_policy.version,
        policy_fingerprint=active_policy.fingerprint(),
        results=tuple(check_results),
        accepted_observations=accepted,
        rejected_observation_keys=tuple(sorted(rejected)),
        provenance_references=_provenance_references(records, keys),
        duplicate_noop_count=duplicate_noop_count,
        coverage_status=coverage_status,
    )


def _record_key(record: object, index: int) -> str:
    if isinstance(record, (NormalizedCandle, QuoteEvent)):
        try:
            return record.observation_key
        except (AttributeError, TypeError, ValueError, OverflowError):
            return f"invalid-record:{index}"
    return f"invalid-record:{index}"


def _provenance_references(
    records: Sequence[object],
    keys: Sequence[str],
) -> tuple[Mapping[str, object], ...]:
    references: list[dict[str, object]] = []
    for index, record in enumerate(records):
        if not isinstance(record, (NormalizedCandle, QuoteEvent)):
            continue
        references.append(
            {
                "observation_key": keys[index],
                "instrument_id": (
                    str(record.instrument_id) if isinstance(record.instrument_id, UUID) else None
                ),
                "specification_id": (
                    str(record.specification_id)
                    if isinstance(record.specification_id, UUID)
                    else None
                ),
                "source_id": str(record.source_id) if isinstance(record.source_id, UUID) else None,
                "mapping_id": (
                    str(record.mapping_id) if isinstance(record.mapping_id, UUID) else None
                ),
                "run_id": str(record.run_id) if isinstance(record.run_id, UUID) else None,
                "raw_checksum": (
                    record.raw_checksum if isinstance(record.raw_checksum, str) else None
                ),
                "normalizer_version": (
                    record.normalizer_version
                    if isinstance(record.normalizer_version, str)
                    else None
                ),
                "schema_version": (
                    record.schema_version if isinstance(record.schema_version, str) else None
                ),
            }
        )
    references.sort(
        key=lambda item: (
            str(item["observation_key"]),
            str(item["source_id"]),
            str(item["mapping_id"]),
            str(item["raw_checksum"]),
        )
    )
    return tuple(MappingProxyType(item) for item in references)


def _schema_issues(record: object, run_id: UUID) -> tuple[str, ...]:
    if not isinstance(record, (NormalizedCandle, QuoteEvent)):
        return ("record_type",)
    issues: list[str] = []
    for name in (
        "instrument_id",
        "specification_id",
        "source_id",
        "mapping_id",
        "run_id",
    ):
        if not isinstance(getattr(record, name), UUID):
            issues.append(name)
    if record.run_id != run_id:
        issues.append("run_id_scope")
    for name in ("normalizer_version", "schema_version"):
        value = getattr(record, name)
        if not isinstance(value, str) or not value:
            issues.append(name)
    if record.raw_checksum is not None and (
        not isinstance(record.raw_checksum, str)
        or len(record.raw_checksum) != 64
        or any(char not in "0123456789abcdef" for char in record.raw_checksum)
    ):
        issues.append("raw_checksum")
    decimals = (
        ("open", "high", "low", "close", "volume")
        if isinstance(record, NormalizedCandle)
        else ("bid", "ask", "bid_size", "ask_size")
    )
    for name in decimals:
        value = getattr(record, name)
        if value is None and name in {"volume", "bid_size", "ask_size"}:
            continue
        if not isinstance(value, Decimal) or not _is_representable(value):
            issues.append(name)
    if isinstance(record, NormalizedCandle):
        if not isinstance(record.timeframe, Timeframe):
            issues.append("timeframe")
        if record.volume_unit is not None and not isinstance(record.volume_unit, VolumeUnit):
            issues.append("volume_unit")
        if record.volume is None and record.volume_unit is not None:
            issues.append("volume_unit_without_volume")
        if record.volume is not None and record.volume_unit is None:
            issues.append("volume_unit")
    for name in ("availability_time", "ingestion_time", "processing_time"):
        value = getattr(record, name)
        if value is None and name == "processing_time":
            continue
        if not isinstance(value, datetime):
            issues.append(name)
    return tuple(sorted(set(issues)))


def _timestamp_issues(record: Observation) -> tuple[str, ...]:
    issues: list[str] = []
    for name in ("availability_time", "ingestion_time", "processing_time"):
        value = getattr(record, name)
        if value is None:
            continue
        if value.tzinfo is None or value.utcoffset() is None:
            issues.append(f"{name}_timezone")
        elif value.utcoffset() != timedelta(0):
            issues.append(f"{name}_not_utc")
    availability = record.availability_time
    ingestion = record.ingestion_time
    if (
        availability.tzinfo is not None
        and availability.utcoffset() is not None
        and ingestion.tzinfo is not None
        and ingestion.utcoffset() is not None
        and ingestion < availability
    ):
        issues.append("ingestion_before_availability")
    processing = record.processing_time
    if (
        processing is not None
        and processing.tzinfo is not None
        and processing.utcoffset() is not None
        and ingestion.tzinfo is not None
        and ingestion.utcoffset() is not None
        and processing < ingestion
    ):
        issues.append("processing_before_ingestion")
    if isinstance(record, NormalizedCandle):
        if (
            isinstance(record.bar_start_ns, bool)
            or isinstance(record.bar_end_ns, bool)
            or not isinstance(record.bar_start_ns, int)
            or not isinstance(record.bar_end_ns, int)
            or record.bar_start_ns < _MIN_INT64
            or record.bar_start_ns > _MAX_INT64
            or record.bar_end_ns < _MIN_INT64
            or record.bar_end_ns > _MAX_INT64
        ):
            issues.append("bar_bounds_int64")
        elif record.bar_start_ns >= record.bar_end_ns:
            issues.append("bar_interval_empty")
        elif (
            record.bar_end_ns - record.bar_start_ns
            != record.timeframe.seconds * _NANOSECONDS_PER_SECOND
        ):
            issues.append("timeframe_interval")
    elif (
        isinstance(record.event_time_ns, bool)
        or not isinstance(record.event_time_ns, int)
        or record.event_time_ns < _MIN_INT64
        or record.event_time_ns > _MAX_INT64
    ):
        issues.append("event_time_int64")
    return tuple(sorted(issues))


def _resolve_references(
    records: Sequence[Observation],
    indexes: Sequence[int],
    instruments: Sequence[InstrumentRef],
    mappings: Sequence[InstrumentMapping],
    specifications: Sequence[InstrumentSpecification],
) -> tuple[dict[int, _Reference], dict[int, tuple[str, ...]]]:
    resolved: dict[int, _Reference] = {}
    issues: dict[int, tuple[str, ...]] = {}
    for index in indexes:
        record = records[index]
        instrument_matches = [
            value for value in instruments if value.instrument_id == record.instrument_id
        ]
        mapping_matches = [value for value in mappings if value.mapping_id == record.mapping_id]
        spec_matches = [
            value for value in specifications if value.specification_id == record.specification_id
        ]
        reasons: list[str] = []
        if len(instrument_matches) != 1:
            reasons.append("instrument_missing_or_ambiguous")
        if len(mapping_matches) != 1:
            reasons.append("mapping_missing_or_ambiguous")
        if len(spec_matches) != 1:
            reasons.append("specification_missing_or_ambiguous")
        if reasons:
            issues[index] = tuple(reasons)
            continue
        instrument = instrument_matches[0]
        mapping = mapping_matches[0]
        specification = spec_matches[0]
        start_ns, end_ns = _record_bounds(record)
        if mapping.instrument_id != record.instrument_id or mapping.source_id != record.source_id:
            reasons.append("mapping_identity_mismatch")
        if instrument.specification_id != record.specification_id:
            reasons.append("instrument_specification_mismatch")
        if (
            not instrument.base
            or not instrument.quote
            or not isinstance(instrument.product_type, ProductType)
        ):
            reasons.append("instrument_invalid")
        if (
            not isinstance(specification.product_type, ProductType)
            or not isinstance(specification.tick_size, Decimal)
            or not specification.tick_size.is_finite()
            or specification.tick_size <= 0
            or not isinstance(specification.contract_multiplier, Decimal)
            or not specification.contract_multiplier.is_finite()
            or specification.contract_multiplier <= 0
            or not isinstance(specification.volume_unit, VolumeUnit)
        ):
            reasons.append("specification_invalid")
        if not _interval_effective(
            mapping.effective_start, mapping.effective_end, start_ns, end_ns
        ):
            reasons.append("mapping_not_effective")
        if not _interval_effective(
            instrument.effective_start, instrument.effective_end, start_ns, end_ns
        ):
            reasons.append("instrument_not_effective")
        if not _interval_effective(
            specification.effective_start,
            specification.effective_end,
            start_ns,
            end_ns,
        ):
            reasons.append("specification_not_effective")
        ambiguous = [
            candidate
            for candidate in mappings
            if candidate.source_id == mapping.source_id
            and candidate.provider_symbol == mapping.provider_symbol
            and _intervals_overlap(
                start_ns,
                end_ns,
                _datetime_ns(candidate.effective_start),
                (
                    _datetime_ns(candidate.effective_end)
                    if candidate.effective_end is not None
                    else _MAX_INT64
                ),
            )
        ]
        if len(ambiguous) > 1:
            reasons.append("ambiguous_effective_mapping")
        if reasons:
            issues[index] = tuple(sorted(set(reasons)))
        else:
            resolved[index] = _Reference(instrument, mapping, specification)
    return resolved, issues


def _interval_effective(
    effective_start: datetime,
    effective_end: datetime | None,
    observation_start_ns: int,
    observation_end_ns: int,
) -> bool:
    start_ns = _datetime_ns(effective_start)
    end_ns = _datetime_ns(effective_end) if effective_end is not None else _MAX_INT64
    return observation_start_ns >= start_ns and observation_end_ns <= end_ns


def _intervals_overlap(left_start: int, left_end: int, right_start: int, right_end: int) -> bool:
    return left_start < right_end and right_start < left_end


def _deduplicate(
    records: Sequence[Observation],
    indexes: Sequence[int],
) -> tuple[dict[str, tuple[int, ...]], int, tuple[int, ...], tuple[int, ...]]:
    groups: dict[str, list[int]] = defaultdict(list)
    for index in indexes:
        groups[_natural_key(records[index])].append(index)
    conflicts: dict[str, tuple[int, ...]] = {}
    unique: list[int] = []
    no_op_indexes: list[int] = []
    noops = 0
    for natural_key, members in sorted(groups.items()):
        if len(members) == 1:
            unique.extend(members)
            continue
        content_groups: dict[str, list[int]] = defaultdict(list)
        for index in members:
            content_groups[_content_key(records[index])].append(index)
        if len(content_groups) == 1:
            noops += len(members) - 1
            retained = min(members, key=lambda item: _duplicate_tiebreaker(records[item]))
            unique.append(retained)
            no_op_indexes.extend(index for index in members if index != retained)
            continue
        revision_keys = [records[index].revision_key for index in members]
        if all(revision_keys) and len(set(revision_keys)) == len(revision_keys):
            unique.extend(members)
            continue
        conflicts[natural_key] = tuple(members)
    return conflicts, noops, tuple(unique), tuple(no_op_indexes)


def _duplicate_tiebreaker(record: Observation) -> tuple[str, ...]:
    return (
        record.observation_key,
        str(record.mapping_id),
        record.provider_sequence or "",
        record.provider_record_id or "",
        record.raw_checksum or "",
        record.revision_key or "",
        record.availability_time.isoformat(),
        record.ingestion_time.isoformat(),
        record.processing_time.isoformat() if record.processing_time is not None else "",
    )


def _natural_key(record: Observation) -> str:
    if isinstance(record, NormalizedCandle):
        identity: dict[str, object] = {
            "kind": "candle",
            "instrument_id": str(record.instrument_id),
            "specification_id": str(record.specification_id),
            "source_id": str(record.source_id),
            "timeframe": record.timeframe.value,
            "bar_start_ns": record.bar_start_ns,
            "bar_end_ns": record.bar_end_ns,
        }
    else:
        identity = {
            "kind": "quote",
            "instrument_id": str(record.instrument_id),
            "specification_id": str(record.specification_id),
            "source_id": str(record.source_id),
            "event_time_ns": record.event_time_ns,
            "provider_sequence": record.provider_sequence,
            "provider_record_id": record.provider_record_id,
        }
    canonical = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(canonical).hexdigest()


def _content_key(record: Observation) -> str:
    if isinstance(record, NormalizedCandle):
        content: dict[str, object] = {
            "open": _decimal_identity(_require_decimal(record.open)),
            "high": _decimal_identity(_require_decimal(record.high)),
            "low": _decimal_identity(_require_decimal(record.low)),
            "close": _decimal_identity(_require_decimal(record.close)),
            "volume": (
                _decimal_identity(_require_decimal(record.volume))
                if record.volume is not None
                else None
            ),
            "volume_unit": record.volume_unit.value if record.volume_unit is not None else None,
        }
    else:
        content = {
            "bid": _decimal_identity(_require_decimal(record.bid)),
            "ask": _decimal_identity(_require_decimal(record.ask)),
            "bid_size": (
                _decimal_identity(_require_decimal(record.bid_size))
                if record.bid_size is not None
                else None
            ),
            "ask_size": (
                _decimal_identity(_require_decimal(record.ask_size))
                if record.ask_size is not None
                else None
            ),
        }
    canonical = json.dumps(content, sort_keys=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(canonical).hexdigest()


def _ordering_regressions(
    records: Sequence[Observation], indexes: Sequence[int]
) -> tuple[int, ...]:
    previous: dict[tuple[UUID, UUID, str], tuple[int, int]] = {}
    regressions: list[int] = []
    for index in indexes:
        record = records[index]
        time_ns = _event_ns(record)
        kind = (
            f"candle:{record.timeframe.value}" if isinstance(record, NormalizedCandle) else "quote"
        )
        group = (record.instrument_id, record.source_id, kind)
        earlier = previous.get(group)
        if earlier is not None and time_ns < earlier[0]:
            regressions.append(index)
        previous[group] = (time_ns, index)
    return tuple(regressions)


def _page_overlaps(
    pages: Sequence[QualityPage],
) -> tuple[tuple[str, int, int, int, int], ...]:
    grouped: dict[str, list[QualityPage]] = defaultdict(list)
    for page in pages:
        grouped[page.request_key].append(page)
    overlaps: list[tuple[str, int, int, int, int]] = []
    for request_key, request_pages in sorted(grouped.items()):
        ordered = sorted(
            request_pages, key=lambda page: (page.start_ns, page.end_ns, page.page_number)
        )
        for offset, left in enumerate(ordered):
            for right in ordered[offset + 1 :]:
                start = max(left.start_ns, right.start_ns)
                end = min(left.end_ns, right.end_ns)
                if start < end and left.page_number != right.page_number:
                    first, second = sorted((left.page_number, right.page_number))
                    overlaps.append((request_key, first, second, start, end))
    return tuple(sorted(set(overlaps)))


def _price_jumps(
    records: Sequence[Observation],
    indexes: Sequence[int],
    policy: QualityPolicy,
) -> tuple[tuple[tuple[int, int, Decimal, Decimal], ...], tuple[int, ...]]:
    grouped: dict[tuple[UUID, UUID, Timeframe], list[int]] = defaultdict(list)
    for index in indexes:
        record = records[index]
        if isinstance(record, NormalizedCandle):
            grouped[(record.instrument_id, record.source_id, record.timeframe)].append(index)
    jumps: list[tuple[int, int, Decimal, Decimal]] = []
    rejected: list[int] = []
    for members in grouped.values():
        ordered = sorted(members, key=lambda index: _sort_key(records[index]))
        for previous, current in zip(ordered, ordered[1:], strict=False):
            before = records[previous]
            after = records[current]
            assert isinstance(before, NormalizedCandle)
            assert isinstance(after, NormalizedCandle)
            before_close = _require_decimal(before.close)
            after_close = _require_decimal(after.close)
            threshold = policy.max_price_change_ratio.get(after.instrument_id)
            if threshold is None or before.bar_end_ns != after.bar_start_ns:
                continue
            with localcontext() as decimal_context:
                decimal_context.prec = 100
                delta = abs(after_close - before_close)
                if delta == 0:
                    continue
                if before_close == 0:
                    ratio = Decimal("Infinity")
                    suspicious = True
                else:
                    suspicious = delta > threshold * abs(before_close)
                    ratio = delta / abs(before_close)
            if suspicious:
                jumps.append((current, previous, ratio, threshold))
                if after.instrument_id in policy.reject_price_jumps:
                    rejected.append(current)
    jumps.sort(key=lambda item: (item[0], item[1]))
    return tuple(jumps), tuple(rejected)


def _crossed_quotes(
    records: Sequence[Observation],
    indexes: Sequence[int],
    policy: QualityPolicy,
) -> tuple[tuple[int, ...], tuple[int, ...]]:
    crossed_indexes: list[int] = []
    for index in indexes:
        record = records[index]
        if isinstance(record, QuoteEvent) and _require_decimal(record.bid) > _require_decimal(
            record.ask
        ):
            crossed_indexes.append(index)
    crossed = tuple(crossed_indexes)
    rejected = tuple(
        index for index in crossed if records[index].instrument_id in policy.reject_crossed_quotes
    )
    return crossed, rejected


def _coverage(
    records: Sequence[Observation],
    indexes: Sequence[int],
    expected: Sequence[ExpectedInterval],
    rejected_keys: set[str],
    keys: Sequence[str],
    declared_partial: bool,
) -> tuple[CoverageStatus, tuple[ExpectedInterval, ...]]:
    if not expected:
        return (
            CoverageStatus.PARTIAL if declared_partial else CoverageStatus.UNKNOWN,
            (),
        )
    expected_unique = sorted(
        set(expected),
        key=lambda item: (
            item.start_ns,
            item.end_ns,
            str(item.instrument_id) if item.instrument_id is not None else "",
            item.timeframe.value if item.timeframe is not None else "",
        ),
    )
    observed = _observed_intervals(records, indexes, rejected_keys, keys)
    series = {
        (record.instrument_id, record.timeframe)
        for record in records
        if isinstance(record, NormalizedCandle)
    }
    expected_for_scope = tuple(
        ExpectedInterval(
            interval.start_ns,
            interval.end_ns,
            interval.instrument_id
            if interval.instrument_id is not None
            else next(iter(series))[0]
            if len(series) == 1
            else None,
            interval.timeframe
            if interval.timeframe is not None
            else next(iter(series))[1]
            if len(series) == 1
            else None,
        )
        for interval in expected_unique
    )
    missing = tuple(
        interval
        for interval in expected_for_scope
        if interval.instrument_id is None or interval.timeframe is None or interval not in observed
    )
    if missing or declared_partial:
        return CoverageStatus.PARTIAL, missing
    return CoverageStatus.COMPLETE, ()


def _observed_intervals(
    records: Sequence[Observation],
    indexes: Sequence[int],
    rejected_keys: set[str],
    keys: Sequence[str],
) -> set[ExpectedInterval]:
    observed: set[ExpectedInterval] = set()
    for index in indexes:
        if keys[index] in rejected_keys:
            continue
        record = records[index]
        if isinstance(record, NormalizedCandle):
            observed.add(
                ExpectedInterval(
                    record.bar_start_ns,
                    record.bar_end_ns,
                    record.instrument_id,
                    record.timeframe,
                )
            )
    return observed


def _price_volume_issues(
    record: Observation,
    policy: QualityPolicy,
    specification: InstrumentSpecification | None,
) -> tuple[str, ...]:
    prices = (
        tuple(
            _require_decimal(value)
            for value in (record.open, record.high, record.low, record.close)
        )
        if isinstance(record, NormalizedCandle)
        else (_require_decimal(record.bid), _require_decimal(record.ask))
    )
    issues: list[str] = []
    if any(value < 0 for value in prices):
        issues.append("negative_price")
    if any(value == 0 for value in prices) and record.instrument_id not in policy.allow_zero_prices:
        issues.append("zero_price_not_allowed")
    if isinstance(record, NormalizedCandle):
        if record.volume is not None:
            if _require_decimal(record.volume) < 0:
                issues.append("negative_volume")
            if record.volume_unit is None or not isinstance(record.volume_unit, VolumeUnit):
                issues.append("invalid_volume_unit")
            elif specification is not None and record.volume_unit is not specification.volume_unit:
                issues.append("volume_unit_mismatch")
        elif record.volume_unit is not None:
            issues.append("volume_unit_without_value")
    else:
        for name, value in (("bid_size", record.bid_size), ("ask_size", record.ask_size)):
            if value is not None and _require_decimal(value) < 0:
                issues.append(f"negative_{name}")
        if (record.bid_size is None) != (record.ask_size is None):
            issues.append("incomplete_quote_sizes")
    return tuple(sorted(set(issues)))


def _is_representable(value: Decimal) -> bool:
    if not value.is_finite() or value <= -_MAX_DECIMAL or value >= _MAX_DECIMAL:
        return False
    try:
        with localcontext() as decimal_context:
            decimal_context.prec = 80
            return value == value.quantize(_DECIMAL_QUANTUM)
    except ArithmeticError:
        return False


def _require_decimal(value: Decimal | int | str | None) -> Decimal:
    if not isinstance(value, Decimal):
        raise TypeError("normalized observation numeric fields must be Decimal")
    return value


def _crossed_quote_details(
    records: Sequence[Observation],
    indexes: Sequence[int],
    rejected_indexes: Sequence[int],
    keys: Sequence[str],
) -> list[dict[str, object]]:
    rejected = set(rejected_indexes)
    details: list[dict[str, object]] = []
    for index in indexes:
        record = records[index]
        if isinstance(record, QuoteEvent):
            details.append(
                {
                    "observation_key": keys[index],
                    "bid": str(_require_decimal(record.bid)),
                    "ask": str(_require_decimal(record.ask)),
                    "rejected": index in rejected,
                }
            )
    return details


def _decimal_identity(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in {"", "-0"} else text


def _ranges(
    records: Sequence[Observation],
    issues: Mapping[int, object],
) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    for index in issues:
        if index < 0 or index >= len(records):
            continue
        try:
            start, end = _record_bounds(records[index])
            if (
                isinstance(start, int)
                and not isinstance(start, bool)
                and isinstance(end, int)
                and not isinstance(end, bool)
                and start < end
            ):
                ranges.append((start, end))
        except (OverflowError, TypeError, ValueError):
            continue
    return ranges


def _record_bounds(record: Observation) -> tuple[int, int]:
    if not isinstance(record, (NormalizedCandle, QuoteEvent)):
        raise ValueError("unsupported observation record")
    if isinstance(record, NormalizedCandle):
        return record.bar_start_ns, record.bar_end_ns
    return record.event_time_ns, record.event_time_ns + 1


def _datetime_ns(value: datetime) -> int:
    delta = value.astimezone(UTC) - _EPOCH
    return (
        delta.days * 86_400 + delta.seconds
    ) * _NANOSECONDS_PER_SECOND + delta.microseconds * 1_000


def _event_ns(record: Observation) -> int:
    return record.bar_start_ns if isinstance(record, NormalizedCandle) else record.event_time_ns


def _kind(record: Observation) -> str:
    return "candle" if isinstance(record, NormalizedCandle) else "quote"


def _sort_key(record: Observation) -> tuple[int, str, str, str, str, str, str]:
    return (
        _event_ns(record),
        str(record.instrument_id),
        _kind(record),
        str(record.source_id),
        "1" if record.provider_sequence is None else "0",
        record.provider_sequence if record.provider_sequence is not None else "",
        record.observation_key,
    )


def _result(
    check_name: str,
    check_version: str,
    severity: QualitySeverity,
    evaluated_count: int,
    affected: Sequence[str],
    details: Mapping[str, object],
    ranges: Iterable[tuple[int, int]],
    *,
    passed: bool | None = None,
) -> QualityCheckResult:
    affected_keys = tuple(sorted(affected))
    affected_ranges = tuple(ranges)
    return QualityCheckResult(
        check_name=check_name,
        check_version=check_version,
        severity=severity,
        passed=severity is not QualitySeverity.REJECT if passed is None else passed,
        evaluated_count=evaluated_count,
        affected_count=len(affected_keys),
        affected_range_start_ns=(
            min(start for start, _ in affected_ranges) if affected_ranges else None
        ),
        affected_range_end_ns=(max(end for _, end in affected_ranges) if affected_ranges else None),
        affected_observation_keys=affected_keys,
        details=MappingProxyType(dict(details)),
    )


__all__ = [
    "CoverageStatus",
    "ExpectedInterval",
    "QualityCheckResult",
    "QualityPage",
    "QualityPolicy",
    "QualityReport",
    "QualitySeverity",
    "evaluate_quality",
]
