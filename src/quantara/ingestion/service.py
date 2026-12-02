"""Bounded, resumable provider-neutral historical ingestion orchestration."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID

from quantara.datasets import CANDLE_SCHEMA_VERSION, DatasetPublication, ParquetCandleStore
from quantara.ingestion.archive import RawPageArchive
from quantara.ingestion.errors import (
    IngestionError,
    IngestionErrorCategory,
    IngestionFailure,
)
from quantara.ingestion.protocols import (
    HistoricalPage,
    HistoricalProvider,
    MappingResolution,
    PageProcessingStats,
)
from quantara.ingestion.repository import (
    SQLAlchemyIngestionRepository,
    StoredCheckpoint,
)
from quantara.market_data import CandleRequest, InstrumentMapping, NormalizedCandle
from quantara.object_store import ObjectConflictError, ObjectIntegrityError


class PageProcessor(Protocol):
    """Explicit boundary for interpreting raw pages as canonical records."""

    @property
    def last_page_stats(self) -> PageProcessingStats | None: ...

    def __call__(
        self,
        page: HistoricalPage,
        mapping: InstrumentMapping,
        run_id: UUID,
    ) -> tuple[NormalizedCandle, ...]: ...


@dataclass(frozen=True)
class IngestionEvent:
    run_id: UUID
    name: str
    occurred_at: datetime
    request_key: str | None = None
    page_number: int | None = None
    category: IngestionErrorCategory | None = None


class EventSink(Protocol):
    def __call__(self, event: IngestionEvent) -> None: ...


@dataclass(frozen=True)
class IngestionResult:
    run_id: UUID
    idempotency_key: str
    page_count: int
    candles: tuple[NormalizedCandle, ...]
    publication: DatasetPublication | None
    existing_manifest_id: UUID | None = None


@dataclass(frozen=True)
class _RequestSegment:
    request: CandleRequest
    mapping: InstrumentMapping
    request_key: str
    start: datetime
    end: datetime


class IngestionService:
    """Orchestrate bounded history requests without owning transport or parsing."""

    def __init__(
        self,
        provider: HistoricalProvider,
        repository: SQLAlchemyIngestionRepository,
        archive: RawPageArchive,
        storage: ParquetCandleStore,
        processor: PageProcessor,
        *,
        schema_version_id: UUID,
        data_version_id: UUID,
        configuration_version_id: UUID | None = None,
        normalization_configuration_hash: str | None = None,
        license_reference: str,
        retention_reference: str,
        dataset_name: str = "market.candles",
        normalizer_version: str = "v1",
        refresh_generation: str = "initial",
        allowed_provider_options: frozenset[str] = frozenset(),
        maximum_retries: int = 2,
        raw_retention_authorized: bool = False,
        event_sink: EventSink | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if not 0 <= maximum_retries <= 10:
            raise ValueError("maximum_retries must be between zero and ten")
        if not license_reference or not retention_reference or not dataset_name:
            raise ValueError("dataset, license, and retention references must be non-empty")
        if not normalizer_version or len(normalizer_version.encode("utf-8")) > 256:
            raise ValueError("normalizer_version must contain 1 to 256 UTF-8 bytes")
        if not refresh_generation or len(refresh_generation.encode("utf-8")) > 256:
            raise ValueError("refresh_generation must contain 1 to 256 UTF-8 bytes")
        if any(not option for option in allowed_provider_options):
            raise ValueError("allowed provider option names must be non-empty")
        if normalization_configuration_hash is not None and (
            len(normalization_configuration_hash) != 64
            or any(
                character not in "0123456789abcdef"
                for character in normalization_configuration_hash
            )
        ):
            raise ValueError("normalization_configuration_hash must be a lowercase SHA-256 digest")
        self.provider = provider
        self.repository = repository
        self.archive = archive
        self.storage = storage
        self.processor = processor
        self.schema_version_id = schema_version_id
        self.data_version_id = data_version_id
        self.configuration_version_id = configuration_version_id
        self.normalization_configuration_hash = normalization_configuration_hash
        self.license_reference = license_reference
        self.retention_reference = retention_reference
        self.dataset_name = dataset_name
        self.normalizer_version = normalizer_version
        self.refresh_generation = refresh_generation
        self.allowed_provider_options = frozenset(allowed_provider_options)
        self.maximum_retries = maximum_retries
        self.raw_retention_authorized = raw_retention_authorized
        self.event_sink = event_sink or (lambda _event: None)
        self.sleep = sleep
        self.clock = clock

    def ingest(self, request: CandleRequest) -> IngestionResult:
        self._validate_request(request)
        mappings = self.repository.resolve_mappings(
            self.provider.source_id,
            request.instrument.instrument_id,
            request.start_time,
            request.end_time,
        )
        segments = self._segments(request, mappings)
        idempotency_key = self._identity_key(request, mappings)
        started_at = self._now()
        run = self.repository.start_or_resume_run(
            self.provider.source_id, idempotency_key, started_at
        )
        if run.status == "completed":
            if run.manifest_id is None:
                raise IngestionError(
                    IngestionErrorCategory.DATABASE_ERROR,
                    "completed ingestion run has no available dataset manifest",
                )
            return IngestionResult(
                run.run_id,
                idempotency_key,
                0,
                (),
                None,
                existing_manifest_id=run.manifest_id,
            )
        if run.status != "started":
            raise IngestionError(
                IngestionErrorCategory.DATABASE_ERROR,
                f"run cannot be resumed from status {run.status!r}",
            )

        all_candles: list[NormalizedCandle] = []
        page_count = 0
        try:
            self._emit(run.run_id, "run_started")
            for segment in segments:
                recovered, recovered_pages, terminal, seen_cursors = self._restore_segment(
                    run.run_id, segment
                )
                all_candles.extend(recovered)
                page_count += recovered_pages
                if terminal:
                    continue
                cursor = self._last_checkpoint_cursor(run.run_id, segment.request_key)
                next_page = recovered_pages
                last_checkpoint_end = (
                    self._last_checkpoint_end(run.run_id, segment.request_key)
                    if recovered_pages
                    else None
                )
                if recovered_pages and last_checkpoint_end is None:
                    raise IngestionError(
                        IngestionErrorCategory.CHECKPOINT_ERROR,
                        "latest checkpoint has no coverage end",
                    )
                coverage_start = last_checkpoint_end or segment.start
                cursors_seen = seen_cursors
                while next_page < self.provider.capabilities.maximum_pages:
                    page, attempt_started_at = self._fetch_with_retries(
                        run.run_id,
                        segment,
                        page_number=next_page,
                        cursor=cursor,
                    )
                    try:
                        self._validate_page(
                            page,
                            segment,
                            page_number=next_page,
                            cursor=cursor,
                            coverage_start=coverage_start,
                        )
                        if (
                            page.raw_page.cursor_out is not None
                            and page.raw_page.cursor_out in cursors_seen
                        ):
                            raise IngestionError(
                                IngestionErrorCategory.PAGINATION_ERROR,
                                "provider returned a repeated pagination cursor",
                            )
                        page_candles = self._process_page(
                            page, segment.mapping, run.run_id, segment
                        )
                        if self.raw_retention_authorized:
                            self.archive.put(
                                self.provider.source_id,
                                run.run_id,
                                segment.request_key,
                                page,
                                segment.mapping,
                            )
                    except IngestionError as error:
                        self._record_failed_page_attempt(run.run_id, attempt_started_at, error)
                        raise
                    except (
                        ObjectConflictError,
                        ObjectIntegrityError,
                        OSError,
                        ValueError,
                    ) as error:
                        ingestion_error = IngestionError(
                            IngestionErrorCategory.STORAGE_ERROR,
                            "raw page could not be archived",
                        )
                        self._record_failed_page_attempt(
                            run.run_id, attempt_started_at, ingestion_error
                        )
                        raise ingestion_error from error

                    checkpointed_at = self._now()
                    checkpoint = StoredCheckpoint(
                        request_key=segment.request_key,
                        page_number=next_page,
                        cursor_in=cursor,
                        cursor_out=page.raw_page.cursor_out,
                        page_sha256=page.raw_page.payload_sha256 or "",
                        coverage_start=page.coverage_start,
                        coverage_end=page.coverage_end,
                        checkpointed_at=checkpointed_at,
                    )
                    try:
                        stats = getattr(self.processor, "last_page_stats", None)
                        received_count = stats.payload_rows if stats else len(page_candles)
                        accepted_count = stats.accepted if stats else len(page_candles)
                        rejected_count = stats.dropped if stats else 0
                        self.repository.record_page(
                            run.run_id,
                            checkpoint,
                            attempt_started_at=attempt_started_at,
                            received_count=received_count,
                            accepted_count=accepted_count,
                            rejected_count=rejected_count,
                        )
                        if (
                            stats
                            and getattr(stats, "rejections", None)
                            and hasattr(self.repository, "record_rejections")
                        ):
                            self.repository.record_rejections(
                                run_id=run.run_id,
                                source_id=self.provider.source_id,
                                schema_version_id=self.schema_version_id,
                                request_key=segment.request_key,
                                page_number=next_page,
                                errors=stats.rejections,
                                availability_time=page.raw_page.received_at,
                            )
                    except IngestionError:
                        raise
                    all_candles.extend(page_candles)
                    page_count += 1
                    self._emit(
                        run.run_id,
                        "page_checkpointed",
                        request_key=segment.request_key,
                        page_number=next_page,
                    )
                    next_page += 1
                    coverage_start = page.coverage_end
                    cursor = page.raw_page.cursor_out
                    if cursor is None:
                        break
                    cursors_seen.add(cursor)
                else:
                    raise IngestionError(
                        IngestionErrorCategory.PAGINATION_ERROR,
                        "provider page limit reached before request coverage completed",
                    )
                if coverage_start != segment.end:
                    raise IngestionError(
                        IngestionErrorCategory.PAGINATION_ERROR,
                        "pagination ended before the requested coverage was complete",
                    )

            finished_at = self._now()
            if all_candles:
                normalizer_versions = {item.normalizer_version for item in all_candles}
                if normalizer_versions != {self.normalizer_version}:
                    raise IngestionError(
                        IngestionErrorCategory.PROVIDER_DATA_ERROR,
                        "processor returned an unexpected normalizer version",
                    )
            normalizer_version = self.normalizer_version
            publication = self.repository.complete_run(
                run.run_id,
                finished_at=finished_at,
                candles=tuple(all_candles),
                storage=self.storage,
                dataset_name=self.dataset_name,
                source_id=self.provider.source_id,
                schema_version_id=self.schema_version_id,
                data_version_id=self.data_version_id,
                configuration_version_id=self.configuration_version_id,
                normalization_configuration_hash=self.normalization_configuration_hash,
                license_reference=self.license_reference,
                retention_reference=self.retention_reference,
                normalizer_version=normalizer_version,
            )
            self._emit(run.run_id, "run_completed")
            return IngestionResult(
                run_id=run.run_id,
                idempotency_key=idempotency_key,
                page_count=page_count,
                candles=tuple(all_candles),
                publication=publication,
            )
        except IngestionError as error:
            self.repository.fail_run(run.run_id, finished_at=self._now(), category=error.category)
            self._emit(run.run_id, "run_failed", category=error.category)
            raise IngestionFailure(str(run.run_id), error.category, str(error)) from error

    def _validate_request(self, request: CandleRequest) -> None:
        capabilities = self.provider.capabilities
        if not capabilities.supports_candles:
            raise IngestionError(
                IngestionErrorCategory.UNSUPPORTED_CAPABILITY,
                "provider does not declare historical candle support",
            )
        if request.timeframe not in capabilities.supported_timeframes:
            raise IngestionError(
                IngestionErrorCategory.UNSUPPORTED_CAPABILITY,
                "requested timeframe is not supported",
            )
        if request.cursor is not None:
            raise IngestionError(
                IngestionErrorCategory.INVALID_REQUEST,
                "pagination cursors are managed by the ingestion service",
            )
        unexpected_options = set(request.provider_options) - self.allowed_provider_options
        if unexpected_options:
            raise IngestionError(
                IngestionErrorCategory.INVALID_REQUEST,
                "request contains provider options that are not allow-listed",
            )
        if capabilities.historical_start and request.start_time < capabilities.historical_start:
            raise IngestionError(
                IngestionErrorCategory.INVALID_REQUEST,
                "request starts before the provider's declared history",
            )
        instrument = request.instrument
        if request.start_time < instrument.effective_start or (
            instrument.effective_end is not None and request.end_time > instrument.effective_end
        ):
            raise IngestionError(
                IngestionErrorCategory.INVALID_REQUEST,
                "request exceeds the canonical instrument's effective interval",
            )

    def _segments(
        self,
        request: CandleRequest,
        mappings: tuple[MappingResolution, ...],
    ) -> tuple[_RequestSegment, ...]:
        if not mappings:
            raise IngestionError(
                IngestionErrorCategory.MAPPING_ERROR,
                "no provider mapping covers the requested interval",
            )
        ordered = sorted(mappings, key=lambda item: (item.valid_from, item.mapping.mapping_id))
        segments: list[_RequestSegment] = []
        position = request.start_time
        for resolution in ordered:
            interval_start = max(request.start_time, resolution.valid_from)
            interval_end = min(
                request.end_time,
                resolution.valid_to or request.end_time,
            )
            if interval_end <= interval_start:
                continue
            if interval_start > position:
                raise IngestionError(
                    IngestionErrorCategory.MAPPING_ERROR,
                    "provider mapping history contains a gap",
                )
            if interval_start < position:
                raise IngestionError(
                    IngestionErrorCategory.MAPPING_ERROR,
                    "provider mapping history is ambiguous or overlapping",
                )
            if resolution.mapping.source_id != self.provider.source_id or (
                resolution.mapping.instrument_id != request.instrument.instrument_id
            ):
                raise IngestionError(
                    IngestionErrorCategory.MAPPING_ERROR,
                    "mapping does not match the requested source and instrument",
                )
            span = self.provider.capabilities.maximum_request_span
            part_start = interval_start
            while part_start < interval_end:
                part_end = min(part_start + span, interval_end)
                segment_request = replace(
                    request,
                    start_time=part_start,
                    end_time=part_end,
                    cursor=None,
                    request_key=None,
                )
                key = self._segment_key(segment_request, resolution.mapping)
                segment_request = replace(segment_request, request_key=key)
                segments.append(
                    _RequestSegment(
                        request=segment_request,
                        mapping=resolution.mapping,
                        request_key=key,
                        start=part_start,
                        end=part_end,
                    )
                )
                part_start = part_end
            position = interval_end
        if position != request.end_time:
            raise IngestionError(
                IngestionErrorCategory.MAPPING_ERROR,
                "provider mapping history does not cover the requested interval",
            )
        return tuple(segments)

    def _identity_key(
        self,
        request: CandleRequest,
        mappings: tuple[MappingResolution, ...],
    ) -> str:
        identity = {
            "provider_id": self.provider.provider_id,
            "source_id": str(self.provider.source_id),
            "instrument_id": str(request.instrument.instrument_id),
            "specification_id": str(request.instrument.specification_id),
            "timeframe": request.timeframe.value,
            "start_time": request.start_time.isoformat(),
            "end_time": request.end_time.isoformat(),
            "provider_options": dict(sorted(request.provider_options.items())),
            "schema_version": CANDLE_SCHEMA_VERSION,
            "normalizer_version": self.normalizer_version,
            "schema_version_id": str(self.schema_version_id),
            "data_version_id": str(self.data_version_id),
            "configuration_version_id": (
                str(self.configuration_version_id)
                if self.configuration_version_id is not None
                else None
            ),
            "normalization_configuration_hash": self.normalization_configuration_hash,
            "refresh_generation": self.refresh_generation,
            "mappings": [
                {
                    "mapping_id": str(item.mapping.mapping_id),
                    "provider_symbol": item.mapping.provider_symbol,
                    "valid_from": item.valid_from.isoformat(),
                    "valid_to": item.valid_to.isoformat() if item.valid_to is not None else None,
                }
                for item in sorted(
                    mappings,
                    key=lambda item: (item.valid_from, item.mapping.mapping_id),
                )
            ],
        }
        return hashlib.sha256(
            json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

    def _segment_key(self, request: CandleRequest, mapping: InstrumentMapping) -> str:
        identity = {
            "source_id": str(self.provider.source_id),
            "provider_id": self.provider.provider_id,
            "mapping_id": str(mapping.mapping_id),
            "request_key": request._build_request_key(),
        }
        return hashlib.sha256(
            json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

    def _restore_segment(
        self, run_id: UUID, segment: _RequestSegment
    ) -> tuple[tuple[NormalizedCandle, ...], int, bool, set[str]]:
        checkpoints = self.repository.checkpoints(run_id, segment.request_key)
        recovered: list[NormalizedCandle] = []
        expected_cursor: str | None = None
        expected_coverage = segment.start
        seen_cursors: set[str] = set()
        for page_number, checkpoint in enumerate(checkpoints):
            if (
                checkpoint.page_number != page_number
                or checkpoint.cursor_in != expected_cursor
                or checkpoint.coverage_start != expected_coverage
                or checkpoint.coverage_end is None
                or checkpoint.coverage_end > segment.end
            ):
                raise IngestionError(
                    IngestionErrorCategory.CHECKPOINT_ERROR,
                    "stored checkpoint sequence is inconsistent",
                )
            if checkpoint.cursor_out is not None:
                if checkpoint.cursor_out in seen_cursors:
                    raise IngestionError(
                        IngestionErrorCategory.CHECKPOINT_ERROR,
                        "stored checkpoints contain a repeated cursor",
                    )
                seen_cursors.add(checkpoint.cursor_out)
            try:
                page = self.archive.get(
                    self.provider.source_id,
                    run_id,
                    segment.request_key,
                    checkpoint.page_number,
                    checkpoint.page_sha256,
                    expected_cursor_in=checkpoint.cursor_in,
                    expected_cursor_out=checkpoint.cursor_out,
                    mapping=segment.mapping,
                )
            except (
                ObjectConflictError,
                ObjectIntegrityError,
                OSError,
                ValueError,
            ) as error:
                raise IngestionError(
                    IngestionErrorCategory.STORAGE_ERROR,
                    "checkpointed raw page could not be rehydrated",
                ) from error
            self._validate_page(
                page,
                segment,
                page_number=page_number,
                cursor=expected_cursor,
                coverage_start=expected_coverage,
            )
            recovered.extend(self._process_page(page, segment.mapping, run_id, segment))
            expected_cursor = checkpoint.cursor_out
            expected_coverage = checkpoint.coverage_end
        if not checkpoints:
            return (), 0, False, seen_cursors
        if expected_cursor is None:
            if expected_coverage != segment.end:
                raise IngestionError(
                    IngestionErrorCategory.CHECKPOINT_ERROR,
                    "terminal checkpoint does not cover the full request interval",
                )
            return tuple(recovered), len(checkpoints), True, seen_cursors
        return tuple(recovered), len(checkpoints), False, seen_cursors

    def _fetch_with_retries(
        self,
        run_id: UUID,
        segment: _RequestSegment,
        *,
        page_number: int,
        cursor: str | None,
    ) -> tuple[HistoricalPage, datetime]:
        for retry_index in range(self.maximum_retries + 1):
            attempt_started_at = self._now()
            try:
                return (
                    self.provider.fetch_page(
                        segment.request,
                        segment.mapping,
                        page_number=page_number,
                        cursor=cursor,
                    ),
                    attempt_started_at,
                )
            except IngestionError as error:
                self.repository.record_failed_attempt(
                    run_id,
                    attempt_started_at=attempt_started_at,
                    finished_at=self._now(),
                    category=error.category,
                    retryable=error.retryable,
                    retry_after_seconds=error.retry_after_seconds,
                )
                self._emit(
                    run_id,
                    "page_attempt_failed",
                    request_key=segment.request_key,
                    page_number=page_number,
                    category=error.category,
                )
                if not error.retryable or retry_index == self.maximum_retries:
                    raise
                delay = (
                    min(error.retry_after_seconds, 300)
                    if error.retry_after_seconds is not None
                    else self._retry_delay(retry_index, segment.request_key, page_number)
                )
                self.sleep(delay)
        raise AssertionError("retry loop exhausted without returning or raising")

    def _record_failed_page_attempt(
        self,
        run_id: UUID,
        attempt_started_at: datetime,
        error: IngestionError,
    ) -> None:
        self.repository.record_failed_attempt(
            run_id,
            attempt_started_at=attempt_started_at,
            finished_at=self._now(),
            category=error.category,
            retryable=error.retryable,
            retry_after_seconds=error.retry_after_seconds,
        )
        self._emit(run_id, "page_attempt_failed", category=error.category)

    @staticmethod
    def _retry_delay(retry_index: int, request_key: str, page_number: int) -> float:
        base_delay = float(min(2**retry_index, 30))
        seed = f"{request_key}:{page_number}:{retry_index}".encode("ascii")
        jitter_fraction = float(int.from_bytes(hashlib.sha256(seed).digest()[:2], "big")) / 65535
        return base_delay * (0.75 + 0.5 * jitter_fraction)

    def _validate_page(
        self,
        page: HistoricalPage,
        segment: _RequestSegment,
        *,
        page_number: int,
        cursor: str | None,
        coverage_start: datetime,
    ) -> None:
        raw_page = page.raw_page
        if (
            raw_page.source_id != self.provider.source_id
            or raw_page.request_key != segment.request_key
            or raw_page.page_number != page_number
            or raw_page.cursor_in != cursor
        ):
            raise IngestionError(
                IngestionErrorCategory.PROVIDER_DATA_ERROR,
                "provider page identity or cursor does not match the request",
            )
        for page_cursor in (raw_page.cursor_in, raw_page.cursor_out):
            if page_cursor is None:
                continue
            if not isinstance(page_cursor, str) or not page_cursor:
                raise IngestionError(
                    IngestionErrorCategory.PAGINATION_ERROR,
                    "provider cursors must be non-empty opaque strings",
                )
            if not self.provider.cursor_is_safe(page_cursor):
                raise IngestionError(
                    IngestionErrorCategory.CHECKPOINT_ERROR,
                    "provider cursor is not safe to persist and replay",
                )
        if raw_page.cursor_out == cursor and raw_page.cursor_out is not None:
            raise IngestionError(
                IngestionErrorCategory.PAGINATION_ERROR,
                "provider returned a non-advancing pagination cursor",
            )
        if raw_page.cursor_out is not None:
            if not self.provider.capabilities.supports_pagination:
                raise IngestionError(
                    IngestionErrorCategory.PAGINATION_ERROR,
                    "provider returned another cursor without pagination capability",
                )
            if page.coverage_end == segment.end:
                raise IngestionError(
                    IngestionErrorCategory.PAGINATION_ERROR,
                    "provider returned a continuation cursor after full request coverage",
                )
        elif page.coverage_end != segment.end:
            raise IngestionError(
                IngestionErrorCategory.PAGINATION_ERROR,
                "provider ended pagination before full request coverage",
            )
        if (
            page.coverage_start != coverage_start
            or page.coverage_end > segment.end
            or page.coverage_start < segment.start
        ):
            raise IngestionError(
                IngestionErrorCategory.PAGINATION_ERROR,
                "provider page coverage is not contiguous within the request",
            )

    def _process_page(
        self,
        page: HistoricalPage,
        mapping: InstrumentMapping,
        run_id: UUID,
        segment: _RequestSegment,
    ) -> tuple[NormalizedCandle, ...]:
        try:
            candles = tuple(self.processor(page, mapping, run_id))
        except (TypeError, ValueError) as error:
            raise IngestionError(
                IngestionErrorCategory.PROVIDER_DATA_ERROR,
                "page processor rejected the provider payload",
            ) from error
        start_ns = self._epoch_ns(page.coverage_start)
        end_ns = self._epoch_ns(page.coverage_end)
        for candle in candles:
            if (
                candle.run_id != run_id
                or candle.source_id != self.provider.source_id
                or candle.mapping_id != mapping.mapping_id
                or candle.instrument_id != mapping.instrument_id
                or candle.specification_id != segment.request.instrument.specification_id
                or candle.timeframe != segment.request.timeframe
                or candle.normalizer_version != self.normalizer_version
                or candle.schema_version != CANDLE_SCHEMA_VERSION
                or candle.bar_start_ns < start_ns
                or candle.bar_end_ns > end_ns
            ):
                raise IngestionError(
                    IngestionErrorCategory.PROVIDER_DATA_ERROR,
                    "processor returned a candle outside its canonical request scope",
                )
        return candles

    def _last_checkpoint_cursor(self, run_id: UUID, request_key: str) -> str | None:
        checkpoints = self.repository.checkpoints(run_id, request_key)
        return checkpoints[-1].cursor_out if checkpoints else None

    def _last_checkpoint_end(self, run_id: UUID, request_key: str) -> datetime | None:
        checkpoints = self.repository.checkpoints(run_id, request_key)
        return checkpoints[-1].coverage_end if checkpoints else None

    @staticmethod
    def _epoch_ns(value: datetime) -> int:
        delta = value - datetime(1970, 1, 1, tzinfo=UTC)
        return (delta.days * 86_400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1_000

    def _now(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("clock must return a timezone-aware datetime")
        return value.astimezone(UTC)

    def _emit(
        self,
        run_id: UUID,
        name: str,
        *,
        request_key: str | None = None,
        page_number: int | None = None,
        category: IngestionErrorCategory | None = None,
    ) -> None:
        self.event_sink(
            IngestionEvent(
                run_id=run_id,
                name=name,
                occurred_at=self._now(),
                request_key=request_key,
                page_number=page_number,
                category=category,
            )
        )
