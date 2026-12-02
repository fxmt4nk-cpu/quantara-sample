from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from quantara.datasets import DatasetPublication, ParquetCandleStore
from quantara.ingestion.archive import RawPageArchive
from quantara.ingestion.errors import (
    IngestionError,
    IngestionErrorCategory,
    IngestionFailure,
)
from quantara.ingestion.protocols import (
    HistoricalPage,
    IngestionCapabilities,
    MappingResolution,
)
from quantara.ingestion.repository import IngestionRun, StoredCheckpoint
from quantara.ingestion.service import IngestionService
from quantara.market_data import (
    CandleRequest,
    InstrumentMapping,
    InstrumentRef,
    RawPage,
    Timeframe,
)
from quantara.object_store import FilesystemObjectStore, ObjectReference

SOURCE_ID = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
INSTRUMENT_ID = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
SPECIFICATION_ID = UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc")
MAPPING_ID = UUID("dddddddd-dddd-4ddd-8ddd-dddddddddddd")
START = datetime(2026, 1, 1, tzinfo=UTC)
END = START + timedelta(minutes=2)
RUN_ID = UUID("eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee")


class FakeProvider:
    provider_id = "deterministic-test-provider"
    source_id = SOURCE_ID

    def __init__(self, responses: list[HistoricalPage | IngestionError]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, UUID, int, str | None]] = []
        self.capabilities = IngestionCapabilities(
            supports_candles=True,
            supports_quotes=False,
            supports_bid_ask=False,
            supported_timeframes=frozenset({Timeframe.M1}),
            maximum_request_span=timedelta(hours=1),
            supports_pagination=True,
            maximum_pages=4,
            native_timestamps=True,
            supports_corrections=False,
        )

    def fetch_page(self, request, mapping, *, page_number, cursor):
        self.calls.append((request.request_key, mapping.mapping_id, page_number, cursor))
        result = self.responses.pop(0)
        if isinstance(result, IngestionError):
            raise result
        return result

    def cursor_is_safe(self, cursor: str) -> bool:
        return cursor == "next"


class FakeRepository:
    def __init__(self, *, mappings: tuple[MappingResolution, ...] | None = None) -> None:
        self.mappings = mappings or (
            MappingResolution(
                mapping=InstrumentMapping(
                    mapping_id=MAPPING_ID,
                    instrument_id=INSTRUMENT_ID,
                    source_id=SOURCE_ID,
                    provider_symbol="EURUSD",
                    effective_start=START,
                    effective_end=END,
                ),
                valid_from=START,
                valid_to=END,
            ),
        )
        self.run_status = "new"
        self.run_id = RUN_ID
        self.stored: list[StoredCheckpoint] = []
        self.failed_attempts: list[IngestionErrorCategory] = []
        self.failed_category: IngestionErrorCategory | None = None
        self.completed_candles = ()

    def resolve_mappings(self, source_id, instrument_id, start_time, end_time):
        return self.mappings

    def start_or_resume_run(self, source_id, idempotency_key, availability_time):
        self.run_status = "started"
        return IngestionRun(self.run_id, "started")

    def checkpoints(self, run_id, request_key):
        return tuple(item for item in self.stored if item.request_key == request_key)

    def record_page(
        self,
        run_id,
        checkpoint,
        *,
        attempt_started_at,
        received_count,
        accepted_count,
        rejected_count,
    ):
        self.stored.append(checkpoint)
        return len(self.stored)

    def record_failed_attempt(
        self, run_id, *, attempt_started_at, finished_at, category, retryable, retry_after_seconds
    ):
        self.failed_attempts.append(category)
        return len(self.failed_attempts)

    def fail_run(self, run_id, *, finished_at, category):
        self.run_status = "failed"
        self.failed_category = category

    def complete_run(self, run_id, *, finished_at, candles, **kwargs):
        self.run_status = "completed"
        self.completed_candles = candles
        reference = ObjectReference("root.json", "file:///root.json", "a" * 64, 0)
        return DatasetPublication(
            manifest_id=uuid4(),
            root_manifest=reference,
            shards=(),
            record_count=len(candles),
            coverage_start=None,
            coverage_end=None,
        )


def make_request() -> CandleRequest:
    return CandleRequest(
        instrument=InstrumentRef(
            instrument_id=INSTRUMENT_ID,
            specification_id=SPECIFICATION_ID,
            effective_start=START - timedelta(days=365),
        ),
        timeframe=Timeframe.M1,
        start_time=START,
        end_time=END,
    )


def make_page(
    request_key: str,
    *,
    page_number: int = 0,
    cursor_in: str | None = None,
    cursor_out: str | None = None,
    coverage_start: datetime = START,
    coverage_end: datetime = END,
) -> HistoricalPage:
    payload = f"page-{page_number}".encode()
    return HistoricalPage(
        raw_page=RawPage(
            source_id=SOURCE_ID,
            request_key=request_key,
            page_number=page_number,
            received_at=START,
            payload=payload,
            cursor_in=cursor_in,
            cursor_out=cursor_out,
        ),
        coverage_start=coverage_start,
        coverage_end=coverage_end,
    )


def make_service(
    tmp_path: Path,
    provider: FakeProvider,
    repository: FakeRepository,
    *,
    authorized: bool = True,
) -> IngestionService:
    return IngestionService(
        provider,
        repository,  # type: ignore[arg-type]
        RawPageArchive(FilesystemObjectStore(tmp_path / "objects")),
        ParquetCandleStore(FilesystemObjectStore(tmp_path / "datasets")),
        lambda _page, _mapping, _run_id: (),
        schema_version_id=uuid4(),
        data_version_id=uuid4(),
        license_reference="test-license",
        retention_reference="test-retention",
        raw_retention_authorized=authorized,
        sleep=lambda _seconds: None,
    )


def test_transient_provider_error_retries_and_completes(tmp_path: Path) -> None:
    provider = FakeProvider(
        [
            IngestionError(IngestionErrorCategory.TRANSIENT_PROVIDER, "temporary"),
            make_page("placeholder"),
        ]
    )
    repository = FakeRepository()
    service = make_service(tmp_path, provider, repository)
    segment = service._segments(make_request(), repository.mappings)[0]
    provider.responses[1] = make_page(segment.request_key)

    result = service.ingest(make_request())

    assert result.page_count == 1
    assert result.publication is not None
    assert provider.calls == [
        (segment.request_key, MAPPING_ID, 0, None),
        (segment.request_key, MAPPING_ID, 0, None),
    ]
    assert repository.failed_attempts == [IngestionErrorCategory.TRANSIENT_PROVIDER]
    assert len(repository.stored) == 1
    assert repository.run_status == "completed"


def test_mapping_gap_is_rejected_before_run_creation(tmp_path: Path) -> None:
    mapping = MappingResolution(
        mapping=InstrumentMapping(
            mapping_id=MAPPING_ID,
            instrument_id=INSTRUMENT_ID,
            source_id=SOURCE_ID,
            provider_symbol="EURUSD",
            effective_start=START,
            effective_end=START + timedelta(minutes=1),
        ),
        valid_from=START,
        valid_to=START + timedelta(minutes=1),
    )
    repository = FakeRepository(mappings=(mapping,))
    service = make_service(tmp_path, FakeProvider([]), repository)

    with pytest.raises(IngestionError, match="does not cover"):
        service.ingest(make_request())

    assert repository.run_status == "new"


def test_mapping_change_splits_the_request_and_scopes_each_segment_key(
    tmp_path: Path,
) -> None:
    midpoint = START + timedelta(minutes=1)
    second_mapping_id = UUID("ffffffff-ffff-4fff-8fff-ffffffffffff")
    mappings = (
        MappingResolution(
            mapping=InstrumentMapping(
                mapping_id=MAPPING_ID,
                instrument_id=INSTRUMENT_ID,
                source_id=SOURCE_ID,
                provider_symbol="EURUSD",
                effective_start=START,
                effective_end=midpoint,
            ),
            valid_from=START,
            valid_to=midpoint,
        ),
        MappingResolution(
            mapping=InstrumentMapping(
                mapping_id=second_mapping_id,
                instrument_id=INSTRUMENT_ID,
                source_id=SOURCE_ID,
                provider_symbol="EUR/USD",
                effective_start=midpoint,
                effective_end=END,
            ),
            valid_from=midpoint,
            valid_to=END,
        ),
    )
    repository = FakeRepository(mappings=mappings)
    provider = FakeProvider([])
    service = make_service(tmp_path, provider, repository)
    segments = service._segments(make_request(), mappings)
    provider.responses = [
        make_page(
            segment.request_key,
            coverage_start=segment.start,
            coverage_end=segment.end,
        )
        for segment in segments
    ]

    result = service.ingest(make_request())

    assert result.page_count == 2
    assert [call[:2] for call in provider.calls] == [
        (segments[0].request_key, MAPPING_ID),
        (segments[1].request_key, second_mapping_id),
    ]


def test_overlapping_mapping_intervals_are_rejected(tmp_path: Path) -> None:
    first_end = START + timedelta(minutes=2)
    mappings = (
        MappingResolution(
            mapping=InstrumentMapping(
                mapping_id=MAPPING_ID,
                instrument_id=INSTRUMENT_ID,
                source_id=SOURCE_ID,
                provider_symbol="EURUSD",
                effective_start=START,
                effective_end=first_end,
            ),
            valid_from=START,
            valid_to=first_end,
        ),
        MappingResolution(
            mapping=InstrumentMapping(
                mapping_id=UUID("ffffffff-ffff-4fff-8fff-ffffffffffff"),
                instrument_id=INSTRUMENT_ID,
                source_id=SOURCE_ID,
                provider_symbol="EUR/USD",
                effective_start=START + timedelta(minutes=1),
                effective_end=END,
            ),
            valid_from=START + timedelta(minutes=1),
            valid_to=END,
        ),
    )
    repository = FakeRepository(mappings=mappings)
    service = make_service(tmp_path, FakeProvider([]), repository)

    with pytest.raises(IngestionError, match="ambiguous or overlapping"):
        service.ingest(make_request())

    assert repository.run_status == "new"


def test_repeated_cursor_fails_without_false_completion(tmp_path: Path) -> None:
    provider = FakeProvider([make_page("placeholder")])
    repository = FakeRepository()
    service = make_service(tmp_path, provider, repository)
    segment = service._segments(make_request(), repository.mappings)[0]
    provider.responses = [
        make_page(
            segment.request_key,
            cursor_out="next",
            coverage_end=START + timedelta(minutes=1),
        ),
        make_page(
            segment.request_key,
            page_number=1,
            cursor_in="next",
            cursor_out="next",
            coverage_start=START + timedelta(minutes=1),
        ),
    ]

    with pytest.raises(IngestionFailure, match="non-advancing"):
        service.ingest(make_request())

    assert repository.run_status == "failed"
    assert repository.failed_category is IngestionErrorCategory.PAGINATION_ERROR
    assert len(repository.stored) == 1


def test_resume_rehydrates_terminal_checkpoint_without_refetching(tmp_path: Path) -> None:
    provider = FakeProvider([])
    repository = FakeRepository()
    service = make_service(tmp_path, provider, repository)
    segment = service._segments(make_request(), repository.mappings)[0]
    page = make_page(segment.request_key)
    service.archive.put(SOURCE_ID, RUN_ID, segment.request_key, page, segment.mapping)
    repository.stored.append(
        StoredCheckpoint(
            request_key=segment.request_key,
            page_number=0,
            cursor_in=None,
            cursor_out=None,
            page_sha256=hashlib.sha256(page.raw_page.payload).hexdigest(),
            coverage_start=START,
            coverage_end=END,
            checkpointed_at=START,
        )
    )

    result = service.ingest(make_request())

    assert result.page_count == 1
    assert provider.calls == []
    assert repository.run_status == "completed"


def test_raw_archival_requires_explicit_authorization(tmp_path: Path) -> None:
    provider = FakeProvider([])
    repository = FakeRepository()
    service = make_service(tmp_path, provider, repository, authorized=False)
    segment = service._segments(make_request(), repository.mappings)[0]
    provider.responses = [make_page(segment.request_key)]

    # Ingestion should succeed but not touch the archive disk
    service.ingest(make_request())

    assert repository.run_status == "completed"
    # Verify no pages were archived
    archive = service.archive
    assert not list(archive.object_store.root.glob("raw/**/[0-9]*"))


@pytest.mark.parametrize(
    ("cursor", "provider_options"),
    [(None, {"symbol": "EURUSD"}), ("caller-cursor", {})],
)
def test_request_rejects_unmanaged_cursor_and_unallowlisted_options(
    tmp_path: Path,
    cursor: str | None,
    provider_options: dict[str, str],
) -> None:
    provider = FakeProvider([])
    repository = FakeRepository()
    service = make_service(tmp_path, provider, repository)
    request = make_request()
    request = CandleRequest(
        instrument=request.instrument,
        timeframe=request.timeframe,
        start_time=request.start_time,
        end_time=request.end_time,
        cursor=cursor,
        provider_options=provider_options,
    )

    with pytest.raises(IngestionError, match="pagination cursors|allow-listed"):
        service.ingest(request)

    assert repository.run_status == "new"


def test_unsafe_cursor_fails_before_archiving_or_checkpointing(tmp_path: Path) -> None:
    provider = FakeProvider([make_page("placeholder")])
    repository = FakeRepository()
    service = make_service(tmp_path, provider, repository)
    segment = service._segments(make_request(), repository.mappings)[0]
    provider.responses = [
        make_page(
            segment.request_key,
            cursor_out="sensitive-token",
            coverage_end=START + timedelta(minutes=1),
        )
    ]

    with pytest.raises(IngestionFailure, match="not safe to persist"):
        service.ingest(make_request())

    assert repository.run_status == "failed"
    assert repository.failed_category is IngestionErrorCategory.CHECKPOINT_ERROR
    assert repository.stored == []
