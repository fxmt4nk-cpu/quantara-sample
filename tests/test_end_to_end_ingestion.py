"""End-to-end integration tests for historical market-data ingestion pipeline."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from quantara.datasets import DatasetPublication, ParquetCandleStore
from quantara.ingestion.archive import RawPageArchive
from quantara.ingestion.errors import (
    IngestionError,
    IngestionErrorCategory,
    IngestionFailure,
)
from quantara.ingestion.pipeline import (
    IngestionPipeline,
    JsonCandlePageProcessor,
)
from quantara.ingestion.protocols import MappingResolution
from quantara.ingestion.providers.coinbase import CoinbaseHistoricalProvider
from quantara.ingestion.repository import IngestionRun, StoredCheckpoint
from quantara.market_data import (
    CandleRequest,
    InstrumentMapping,
    InstrumentRef,
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    Timeframe,
    VolumeUnit,
)
from quantara.normalization import (
    DeterministicNormalizer,
    EpochTimestampUnit,
    NormalizationConfig,
    ProviderFieldMapping,
)
from quantara.object_store import FilesystemObjectStore, ObjectReference

SOURCE_ID = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
INSTRUMENT_ID = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
SPECIFICATION_ID = UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc")
MAPPING_ID = UUID("dddddddd-dddd-4ddd-8ddd-dddddddddddd")
SCHEMA_VERSION_ID = UUID("11111111-1111-4111-8111-111111111111")
DATA_VERSION_ID = UUID("22222222-2222-4222-8222-222222222222")

START = datetime(2024, 2, 5, 0, 0, tzinfo=UTC)
END = START + timedelta(hours=2)


class MockHttpTransport:
    def __init__(self, responses: list[bytes]) -> None:
        self.responses = list(responses)
        self.urls: list[str] = []

    def get(self, url: str) -> bytes:
        self.urls.append(url)
        return self.responses.pop(0)


class MockIngestionRepository:
    """Mock repository satisfying IngestionRepository boundary for integration tests."""

    def __init__(self, mappings: tuple[MappingResolution, ...]) -> None:
        self.mappings = mappings
        self.runs: dict[str, IngestionRun] = {}
        self._checkpoints_store: list[StoredCheckpoint] = []
        self.failed_attempts: list[IngestionErrorCategory] = []
        self.failed_runs: list[IngestionErrorCategory] = []

    def resolve_mappings(
        self, source_id: UUID, instrument_id: UUID, start: datetime, end: datetime
    ) -> tuple[MappingResolution, ...]:
        return self.mappings

    def start_or_resume_run(
        self, source_id: UUID, idempotency_key: str, started_at: datetime
    ) -> IngestionRun:
        key = f"{source_id}:{idempotency_key}"
        if key in self.runs:
            return self.runs[key]
        run_id = uuid4()
        run = IngestionRun(
            run_id=run_id,
            status="started",
            manifest_id=None,
        )
        self.runs[key] = run
        return run

    def record_attempt(self, *args: object, **kwargs: object) -> int:
        return 1

    def store_checkpoint(self, checkpoint: StoredCheckpoint) -> None:
        self._checkpoints_store.append(checkpoint)

    def record_page(
        self,
        run_id: UUID,
        checkpoint: StoredCheckpoint,
        *,
        attempt_started_at: datetime,
        received_count: int,
        accepted_count: int,
        rejected_count: int,
    ) -> int:
        self._checkpoints_store.append(checkpoint)
        return 1

    def record_failed_attempt(
        self,
        run_id: UUID,
        *,
        attempt_started_at: datetime,
        finished_at: datetime,
        category: IngestionErrorCategory,
        retryable: bool,
        retry_after_seconds: int | None,
    ) -> int:
        self.failed_attempts.append(category)
        return 1

    def checkpoints(self, run_id: UUID, request_key: str) -> tuple[StoredCheckpoint, ...]:
        return tuple(cp for cp in self._checkpoints_store if cp.request_key == request_key)

    def complete_run(
        self,
        run_id: UUID,
        *,
        finished_at: datetime,
        candles: tuple[NormalizedCandle, ...],
        storage: ParquetCandleStore,
        dataset_name: str,
        source_id: UUID,
        schema_version_id: UUID,
        data_version_id: UUID,
        license_reference: str,
        retention_reference: str,
        normalizer_version: str,
        **kwargs: object,
    ) -> DatasetPublication:
        manifest_id = uuid4()
        shards = storage.write_dataset(
            candles,
            normalizer_version=normalizer_version,
        )
        fake_root = ObjectReference(
            key="manifests/root.json",
            uri="file:///tmp/root.json",
            checksum="0000000000000000000000000000000000000000000000000000000000000000",
            byte_size=128,
        )
        return DatasetPublication(
            manifest_id=manifest_id,
            root_manifest=fake_root,
            shards=shards,
            record_count=len(candles),
            coverage_start=START,
            coverage_end=END,
        )

    def fail_run(
        self,
        run_id: UUID,
        *,
        finished_at: datetime,
        category: IngestionErrorCategory,
    ) -> None:
        self.failed_runs.append(category)


@pytest.fixture
def test_environment(tmp_path: Path) -> dict[str, Any]:
    object_store = FilesystemObjectStore(tmp_path / "objects")
    archive = RawPageArchive(object_store)
    storage = ParquetCandleStore(object_store)

    instrument = InstrumentRef(
        instrument_id=INSTRUMENT_ID,
        specification_id=SPECIFICATION_ID,
        product_type=ProductType.CRYPTO,
        base="BTC",
        quote="USD",
        effective_start=START - timedelta(days=1),
    )
    mapping = InstrumentMapping(
        mapping_id=MAPPING_ID,
        instrument_id=INSTRUMENT_ID,
        source_id=SOURCE_ID,
        provider_symbol="BTC-USD",
        effective_start=START - timedelta(days=1),
    )
    specification = InstrumentSpecification(
        specification_id=SPECIFICATION_ID,
        product_type=ProductType.CRYPTO,
        base="BTC",
        quote="USD",
        tick_size=Decimal("0.01"),
        contract_multiplier=Decimal("1"),
        volume_unit=VolumeUnit.BASE,
        effective_start=START - timedelta(days=1),
    )
    request = CandleRequest(
        instrument=instrument,
        timeframe=Timeframe.M1,
        start_time=START,
        end_time=END,
    )
    resolution = MappingResolution(mapping=mapping, valid_from=START, valid_to=END)
    repo = MockIngestionRepository(mappings=(resolution,))

    normalizer_config = NormalizationConfig(
        version="v1",
        field_mapping=ProviderFieldMapping(
            {
                "timestamp": "timestamp",
                "timeframe": "timeframe",
                "open": "open",
                "high": "high",
                "low": "low",
                "close": "close",
                "volume": "volume",
            }
        ),
        epoch_timestamp_unit=EpochTimestampUnit.SECONDS,
        volume_unit=VolumeUnit.BASE,
    )
    normalizer = DeterministicNormalizer(normalizer_config)

    processor = JsonCandlePageProcessor(
        normalizer=normalizer,
        instrument=instrument,
        specification=specification,
        timeframe=Timeframe.M1,
        source_format="coinbase",
    )

    return {
        "repo": repo,
        "archive": archive,
        "storage": storage,
        "processor": processor,
        "request": request,
        "mapping": mapping,
        "object_store": object_store,
    }


def test_end_to_end_coinbase_ingestion(test_environment: dict[str, Any]) -> None:
    coinbase_candles = [
        [1707091200, 42000.0, 42500.0, 42100.0, 42400.0, 12.5],
        [1707091260, 42400.0, 42600.0, 42400.0, 42550.0, 8.3],
    ]
    raw_payload = json.dumps(coinbase_candles).encode("utf-8")
    transport = MockHttpTransport([raw_payload])
    provider = CoinbaseHistoricalProvider(source_id=SOURCE_ID, transport=transport)

    pipeline = IngestionPipeline(
        provider=provider,
        repository=test_environment["repo"],
        archive=test_environment["archive"],
        storage=test_environment["storage"],
        processor=test_environment["processor"],
        schema_version_id=SCHEMA_VERSION_ID,
        data_version_id=DATA_VERSION_ID,
        license_reference="coinbase-market-data-terms-unverified",
        retention_reference="raw-retention-authorized-for-test",
        raw_retention_authorized=True,
    )

    result = pipeline.run(test_environment["request"])

    assert result.page_count == 1
    assert len(result.candles) == 2
    assert result.publication is not None

    c1, c2 = result.candles
    assert c1.open == Decimal("42100.0")
    assert c1.high == Decimal("42500.0")
    assert c1.low == Decimal("42000.0")
    assert c1.close == Decimal("42400.0")
    assert c1.volume == Decimal("12.5")

    # Read back through storage shards
    storage: ParquetCandleStore = test_environment["storage"]
    read_back = storage.read_shard(result.publication.shards[0])
    assert len(read_back) == 2
    assert read_back[0].close == Decimal("42400.0")


def test_pipeline_requires_explicit_license_and_retention_references(
    test_environment: dict[str, Any],
) -> None:
    """Licensing provenance must never silently default (ADR-07, spec section 14)."""
    transport = MockHttpTransport([b"[]"])
    provider = CoinbaseHistoricalProvider(source_id=SOURCE_ID, transport=transport)

    with pytest.raises(TypeError):
        IngestionPipeline(  # type: ignore[call-arg]
            provider=provider,
            repository=test_environment["repo"],
            archive=test_environment["archive"],
            storage=test_environment["storage"],
            processor=test_environment["processor"],
            schema_version_id=SCHEMA_VERSION_ID,
            data_version_id=DATA_VERSION_ID,
        )


def test_pipeline_raw_retention_defaults_to_unauthorized(
    test_environment: dict[str, Any],
) -> None:
    """Without an explicit authorization flag the run must be refused, not archived."""
    coinbase_candles = [[1707091200, 42000.0, 42500.0, 42100.0, 42400.0, 12.5]]
    raw_payload = json.dumps(coinbase_candles).encode("utf-8")
    transport = MockHttpTransport([raw_payload])
    provider = CoinbaseHistoricalProvider(source_id=SOURCE_ID, transport=transport)

    pipeline = IngestionPipeline(
        provider=provider,
        repository=test_environment["repo"],
        archive=test_environment["archive"],
        storage=test_environment["storage"],
        processor=test_environment["processor"],
        schema_version_id=SCHEMA_VERSION_ID,
        data_version_id=DATA_VERSION_ID,
        license_reference="coinbase-market-data-terms-unverified",
        retention_reference="raw-retention-not-authorized",
    )
    assert pipeline.service.raw_retention_authorized is False

    # With authorization=False, the run succeeds but leaves no raw bytes on disk.
    result = pipeline.run(test_environment["request"])
    assert result.page_count == 1

    archive = test_environment["archive"]
    # The archive directory should be empty
    assert not list(archive.object_store.root.glob("raw/**/[0-9]*"))


def test_pipeline_forwards_refresh_generation(test_environment: dict[str, Any]) -> None:
    """Refresh generation must reach the service idempotency key (spec section 13)."""
    transport = MockHttpTransport([b"[]"])
    provider = CoinbaseHistoricalProvider(source_id=SOURCE_ID, transport=transport)
    pipeline = IngestionPipeline(
        provider=provider,
        repository=test_environment["repo"],
        archive=test_environment["archive"],
        storage=test_environment["storage"],
        processor=test_environment["processor"],
        schema_version_id=SCHEMA_VERSION_ID,
        data_version_id=DATA_VERSION_ID,
        license_reference="coinbase-market-data-terms-unverified",
        retention_reference="raw-retention-authorized-for-test",
        raw_retention_authorized=True,
        refresh_generation="corrections-2026-10",
    )
    assert pipeline.service.refresh_generation == "corrections-2026-10"


def _payload_page(payload: bytes) -> Any:
    """A raw page carrying the payload's true checksum, as the provider would."""
    from quantara.ingestion.protocols import HistoricalPage
    from quantara.market_data import RawPage

    raw_page = RawPage(
        source_id=SOURCE_ID,
        request_key="test-request-key",
        page_number=0,
        received_at=datetime.now(UTC),
        payload_sha256=hashlib.sha256(payload).hexdigest(),
        payload=payload,
    )
    return HistoricalPage(raw_page=raw_page, coverage_start=START, coverage_end=END)


def _process_payload(test_environment: dict[str, Any], payload: bytes) -> JsonCandlePageProcessor:
    """Run the fixture processor against one raw payload page."""
    processor: JsonCandlePageProcessor = test_environment["processor"]
    processor(_payload_page(payload), test_environment["mapping"], uuid4())
    return processor


def test_processor_counts_dropped_un_normalizable_rows(
    test_environment: dict[str, Any],
) -> None:
    """Every dropped row must be accounted — never silently lost (ARES BLOCK-1)."""
    payload = json.dumps(
        [
            [1707091200, 42000.0, 42500.0, 42100.0, 42400.0, 12.5],
            [1707091260, 42400.0, 42600.0, "not-a-number", 42550.0, 8.3],
            ["malformed"],
        ]
    ).encode("utf-8")
    processor = _process_payload(test_environment, payload)
    stats = processor.last_page_stats
    assert stats is not None
    assert stats.payload_rows == 3
    assert stats.accepted == 1
    assert stats.dropped == 2
    assert len(stats.rejections) == 1


def test_processor_raises_when_non_empty_payload_yields_zero_candles(
    test_environment: dict[str, Any],
) -> None:
    """A non-empty payload accepting zero candles fails closed (ARES BLOCK-1)."""
    payload = json.dumps([[1707091200, 42000.0, 42500.0, "bad", 42400.0, 12.5]]).encode("utf-8")
    processor: JsonCandlePageProcessor = test_environment["processor"]
    with pytest.raises(IngestionError) as excinfo:
        processor(_payload_page(payload), test_environment["mapping"], uuid4())
    assert excinfo.value.category is IngestionErrorCategory.PROVIDER_DATA_ERROR
    stats = processor.last_page_stats
    assert stats is not None
    assert stats.accepted == 0 and stats.dropped == 1


def test_pipeline_run_fails_closed_when_page_yields_zero_candles(
    test_environment: dict[str, Any],
) -> None:
    """The run must fail with recorded evidence instead of publishing silence."""
    payload = json.dumps([[1707091200, 42000.0, 42500.0, "bad", 42400.0, 12.5]]).encode("utf-8")
    provider = CoinbaseHistoricalProvider(
        source_id=SOURCE_ID, transport=MockHttpTransport([payload])
    )
    pipeline = IngestionPipeline(
        provider=provider,
        repository=test_environment["repo"],
        archive=test_environment["archive"],
        storage=test_environment["storage"],
        processor=test_environment["processor"],
        schema_version_id=SCHEMA_VERSION_ID,
        data_version_id=DATA_VERSION_ID,
        license_reference="coinbase-market-data-terms-unverified",
        retention_reference="raw-retention-authorized-for-test",
        raw_retention_authorized=True,
    )
    repo: MockIngestionRepository = test_environment["repo"]
    with pytest.raises(IngestionFailure) as excinfo:
        pipeline.run(test_environment["request"])
    assert excinfo.value.category is IngestionErrorCategory.PROVIDER_DATA_ERROR
    assert IngestionErrorCategory.PROVIDER_DATA_ERROR in repo.failed_attempts
    assert IngestionErrorCategory.PROVIDER_DATA_ERROR in repo.failed_runs


def test_kraken_rows_without_volume_are_dropped_not_mislabeled(
    test_environment: dict[str, Any],
) -> None:
    """Kraken 6-element rows lack volume; index 5 is vwap — refuse, don't relabel."""
    payload = json.dumps(
        {
            "result": {
                "XXBTZUSD": [
                    [1707091200, "42100.0", "42500.0", "42000.0", "42400.0", "42300.0"],
                    [
                        1707091260,
                        "42400.0",
                        "42600.0",
                        "42400.0",
                        "42550.0",
                        "42500.0",
                        "8.3",
                        12,
                    ],
                ]
            }
        }
    ).encode("utf-8")
    processor = JsonCandlePageProcessor(
        normalizer=test_environment["processor"].normalizer,
        instrument=test_environment["processor"].instrument,
        specification=test_environment["processor"].specification,
        timeframe=Timeframe.M1,
        source_format="kraken",
    )
    candles = processor(_payload_page(payload), test_environment["mapping"], uuid4())
    assert len(candles) == 1
    stats = processor.last_page_stats
    assert stats is not None
    assert stats.accepted == 1 and stats.dropped == 1
