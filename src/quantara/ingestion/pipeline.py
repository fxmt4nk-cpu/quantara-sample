"""High-level historical market-data ingestion pipeline assembly."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from quantara.datasets import ParquetCandleStore
from quantara.ingestion.archive import RawPageArchive
from quantara.ingestion.errors import IngestionError, IngestionErrorCategory
from quantara.ingestion.protocols import HistoricalPage, HistoricalProvider, PageProcessingStats
from quantara.ingestion.repository import SQLAlchemyIngestionRepository
from quantara.ingestion.service import IngestionResult, IngestionService, PageProcessor
from quantara.market_data import (
    CandleRequest,
    InstrumentMapping,
    InstrumentRef,
    InstrumentSpecification,
    NormalizedCandle,
    Timeframe,
)
from quantara.normalization import (
    DeterministicNormalizer,
    NormalizationContext,
    NormalizationError,
)


class JsonCandlePageProcessor:
    """Interpret raw JSON page arrays (Coinbase, Kraken, etc.) into canonical candles.

    Every payload row is accounted: accepted, or dropped with a count. A
    non-empty payload that yields zero canonical candles fails closed with
    ``PROVIDER_DATA_ERROR`` — a completed run must never hide total row loss.
    """

    def __init__(
        self,
        normalizer: DeterministicNormalizer,
        instrument: InstrumentRef,
        specification: InstrumentSpecification,
        *,
        timeframe: Timeframe = Timeframe.M1,
        source_format: str = "coinbase",
    ) -> None:
        self.normalizer = normalizer
        self.instrument = instrument
        self.specification = specification
        self.timeframe = timeframe
        self.source_format = source_format
        self._last_page_stats: PageProcessingStats | None = None

    @property
    def last_page_stats(self) -> PageProcessingStats | None:
        """Accounting of the most recently processed page (None before the first)."""
        return self._last_page_stats

    def __call__(
        self,
        page: HistoricalPage,
        mapping: InstrumentMapping,
        run_id: UUID,
    ) -> tuple[NormalizedCandle, ...]:
        raw_bytes = page.raw_page.payload
        if raw_bytes is None:
            self._last_page_stats = PageProcessingStats(payload_rows=0, accepted=0, dropped=0)
            return ()

        try:
            parsed = json.loads(raw_bytes, parse_float=Decimal, parse_int=int)
        except Exception as error:
            raise IngestionError(
                IngestionErrorCategory.PROVIDER_DATA_ERROR,
                f"Page payload is not valid JSON: {error}",
            ) from error

        rows, skipped = self._extract_rows(parsed)
        context = NormalizationContext(
            instrument=self.instrument,
            mapping=mapping,
            specification=self.specification,
            run_id=run_id,
            availability_time=page.raw_page.received_at,
            ingestion_time=datetime.now(UTC),
            raw_page=page.raw_page,
        )

        candles: list[NormalizedCandle] = []
        dropped = skipped
        rejections = []
        for row in rows:
            record: dict[str, object] = dict(row)
            record["timeframe"] = self.timeframe.value
            try:
                result = self.normalizer.normalize_candle(record, context)
                if isinstance(result.observation, NormalizedCandle):
                    candles.append(result.observation)
            except NormalizationError as err:
                dropped += 1
                rejections.append(err)

        self._last_page_stats = PageProcessingStats(
            payload_rows=len(rows) + skipped,
            accepted=len(candles),
            dropped=dropped,
            rejections=tuple(rejections),
        )
        if self._last_page_stats.payload_rows > 0 and not candles:
            raise IngestionError(
                IngestionErrorCategory.PROVIDER_DATA_ERROR,
                "page payload yielded 0 canonical candles from "
                f"{self._last_page_stats.payload_rows} rows "
                f"({self._last_page_stats.dropped} dropped); refusing silent loss",
            )
        return tuple(candles)

    def _extract_rows(self, data: Any) -> tuple[list[dict[str, object]], int]:
        records: list[dict[str, object]] = []
        skipped = 0
        if self.source_format == "coinbase":
            if not isinstance(data, list):
                raise IngestionError(
                    IngestionErrorCategory.PROVIDER_DATA_ERROR,
                    "Coinbase candle payload is not a JSON array",
                )
            for item in data:
                if isinstance(item, list) and len(item) == 6:
                    ts, low, high, open_val, close_val, vol = item
                    records.append(
                        {
                            "timestamp": ts,
                            "open": open_val,
                            "high": high,
                            "low": low,
                            "close": close_val,
                            "volume": vol,
                        }
                    )
                else:
                    skipped += 1
        elif self.source_format == "kraken":
            if not isinstance(data, dict):
                raise IngestionError(
                    IngestionErrorCategory.PROVIDER_DATA_ERROR,
                    "Kraken OHLC payload is not a JSON object",
                )
            provider_errors = data.get("error")
            if provider_errors:
                raise IngestionError(
                    IngestionErrorCategory.PROVIDER_DATA_ERROR,
                    f"Kraken payload reports an error: {provider_errors}",
                )
            result = data.get("result", {})
            for key, val in result.items():
                if key != "last" and isinstance(val, list):
                    for item in val:
                        # Kraken OHLC rows are [time, o, h, l, c, vwap, volume, count];
                        # without index 6 there is no volume — refuse, never relabel vwap.
                        if isinstance(item, list) and len(item) >= 7:
                            records.append(
                                {
                                    "timestamp": item[0],
                                    "open": item[1],
                                    "high": item[2],
                                    "low": item[3],
                                    "close": item[4],
                                    "volume": item[6],
                                }
                            )
                        else:
                            skipped += 1
        return records, skipped


class IngestionPipeline:
    """Assemble and coordinate a complete historical ingestion run."""

    def __init__(
        self,
        *,
        provider: HistoricalProvider,
        repository: SQLAlchemyIngestionRepository,
        archive: RawPageArchive,
        storage: ParquetCandleStore,
        processor: PageProcessor,
        schema_version_id: UUID,
        data_version_id: UUID,
        license_reference: str,
        retention_reference: str,
        dataset_name: str = "market.candles",
        normalizer_version: str = "v1",
        raw_retention_authorized: bool = False,
        refresh_generation: str = "initial",
    ) -> None:
        self.service = IngestionService(
            provider=provider,
            repository=repository,
            archive=archive,
            storage=storage,
            processor=processor,
            schema_version_id=schema_version_id,
            data_version_id=data_version_id,
            license_reference=license_reference,
            retention_reference=retention_reference,
            dataset_name=dataset_name,
            normalizer_version=normalizer_version,
            raw_retention_authorized=raw_retention_authorized,
            refresh_generation=refresh_generation,
        )

    def run(self, request: CandleRequest) -> IngestionResult:
        """Execute historical ingestion for the given candle request."""
        return self.service.ingest(request)
