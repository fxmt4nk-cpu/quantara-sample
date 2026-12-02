"""First real ingestion driver (TASK-004): CLI and pipeline assembly.

Runs a bounded historical Coinbase candle request through the real
``SQLAlchemyIngestionRepository`` and object store. Licensing is explicit:
the run is refused unless ``--retention-authorized`` is passed, and the
license/retention references are recorded on the published manifest.

Usage (from the repository root, PostgreSQL up and migrated)::

    python -m quantara.ingestion.runner \
        --symbol BTC-USD --timeframe M1 \
        --start 2024-02-05T00:00:00Z --end 2024-02-05T01:00:00Z \
        --object-root /path/to/object-root \
        --license-reference <manifest license reference> \
        --retention-reference <manifest retention reference> \
        --retention-authorized
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from sqlalchemy import Engine, text

from quantara.database import create_database_engine
from quantara.datasets import ParquetCandleStore
from quantara.ingestion.archive import RawPageArchive
from quantara.ingestion.errors import IngestionError, IngestionErrorCategory
from quantara.ingestion.pipeline import IngestionPipeline, JsonCandlePageProcessor
from quantara.ingestion.providers.coinbase import (
    CoinbaseHistoricalProvider,
    HttpTransport,
)
from quantara.ingestion.repository import SQLAlchemyIngestionRepository
from quantara.ingestion.seed import coinbase_btc_usd_seed
from quantara.ingestion.service import IngestionResult
from quantara.market_data import (
    CandleRequest,
    InstrumentRef,
    InstrumentSpecification,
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
from quantara.object_store import FilesystemObjectStore


@dataclass(frozen=True)
class RunnerConfig:
    """Validated driver configuration."""

    symbol: str
    timeframe: Timeframe
    start: datetime
    end: datetime
    object_root: Path
    license_reference: str
    retention_reference: str
    retention_authorized: bool
    refresh_generation: str = "initial"
    dataset_name: str = "market.candles"
    normalizer_version: str = "v1"
    json_output: bool = False


def _aware_utc(value: str) -> datetime:
    candidate = value.strip()
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"invalid ISO-8601 timestamp: {value!r}") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise argparse.ArgumentTypeError(f"timestamp must be timezone-aware: {value!r}")
    return parsed.astimezone(UTC)


def parse_args(argv: Sequence[str]) -> RunnerConfig:
    """Parse and validate CLI arguments into a RunnerConfig."""
    parser = argparse.ArgumentParser(
        prog="python -m quantara.ingestion.runner",
        description="First real historical ingestion run (TASK-004)",
    )
    parser.add_argument("--symbol", required=True, help="provider symbol, e.g. BTC-USD")
    parser.add_argument(
        "--timeframe",
        choices=[timeframe.value for timeframe in Timeframe],
        default=Timeframe.M1.value,
    )
    parser.add_argument("--start", required=True, type=_aware_utc)
    parser.add_argument("--end", required=True, type=_aware_utc)
    parser.add_argument("--object-root", required=True, type=Path)
    parser.add_argument("--license-reference", required=True)
    parser.add_argument("--retention-reference", required=True)
    parser.add_argument(
        "--retention-authorized",
        action="store_true",
        help="explicitly authorize raw + normalized retention (JAY licensing decision)",
    )
    parser.add_argument("--refresh-generation", default="initial")
    parser.add_argument("--dataset-name", default="market.candles")
    parser.add_argument("--normalizer-version", default="v1")
    parser.add_argument("--json", dest="json_output", action="store_true")
    arguments = parser.parse_args(argv)
    if arguments.end <= arguments.start:
        parser.error("--end must be after --start")
    return RunnerConfig(
        symbol=arguments.symbol,
        timeframe=Timeframe(arguments.timeframe),
        start=arguments.start,
        end=arguments.end,
        object_root=arguments.object_root,
        license_reference=arguments.license_reference,
        retention_reference=arguments.retention_reference,
        retention_authorized=arguments.retention_authorized,
        refresh_generation=arguments.refresh_generation,
        dataset_name=arguments.dataset_name,
        normalizer_version=arguments.normalizer_version,
        json_output=arguments.json_output,
    )


def build_coinbase_normalizer_config() -> NormalizationConfig:
    """Normalization settings matching the Coinbase candle payload layout."""
    return NormalizationConfig(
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


def _volume_unit_for(
    quantity_unit: str, base_asset: str | None, quote_asset: str | None
) -> VolumeUnit:
    """Map a catalog quantity unit to canonical volume semantics (ADR-06)."""
    if base_asset and quantity_unit.upper() == base_asset.upper():
        return VolumeUnit.BASE
    if quote_asset and quantity_unit.upper() == quote_asset.upper():
        return VolumeUnit.QUOTE
    return VolumeUnit.PROVIDER_DEFINED


def load_catalog_context(
    engine: Engine,
    *,
    source_id: UUID,
    provider_symbol: str,
    at: datetime,
) -> tuple[InstrumentRef, InstrumentSpecification]:
    """Resolve the seeded instrument and specification for a provider symbol."""
    with engine.connect() as connection:
        row = connection.execute(
            text(
                """
                SELECT i.id AS instrument_id, i.canonical_symbol, i.asset_class,
                       i.base_asset, i.quote_asset, i.venue,
                       s.id AS specification_id, s.product_type, s.tick_size,
                       s.quantity_unit, s.effective_start, s.effective_end
                FROM market.instrument_provider_mappings m
                JOIN market.instruments i ON i.id = m.instrument_id
                JOIN market.instrument_specs s ON s.instrument_id = i.id
                WHERE m.source_id = :source_id AND m.provider_symbol = :symbol
                  AND m.valid_from <= :at AND (m.valid_to IS NULL OR m.valid_to > :at)
                  AND s.effective_start <= :at
                  AND (s.effective_end IS NULL OR s.effective_end > :at)
                ORDER BY s.spec_version DESC
                LIMIT 1
                """
            ),
            {"source_id": source_id, "symbol": provider_symbol, "at": at},
        ).one_or_none()
    if row is None:
        raise IngestionError(
            IngestionErrorCategory.MAPPING_ERROR,
            f"catalog context not seeded for provider symbol {provider_symbol!r}",
        )
    product = ProductType(row.product_type)
    instrument = InstrumentRef(
        instrument_id=row.instrument_id,
        specification_id=row.specification_id,
        product_type=product,
        base=row.base_asset,
        quote=row.quote_asset,
        venue=row.venue,
        canonical_symbol=row.canonical_symbol,
        effective_start=row.effective_start,
        effective_end=row.effective_end,
    )
    specification = InstrumentSpecification(
        specification_id=row.specification_id,
        product_type=product,
        base=row.base_asset,
        quote=row.quote_asset,
        venue=row.venue,
        tick_size=Decimal(row.tick_size),
        contract_multiplier=Decimal(1),
        volume_unit=_volume_unit_for(row.quantity_unit, row.base_asset, row.quote_asset),
        effective_start=row.effective_start,
        effective_end=row.effective_end,
    )
    return instrument, specification


def run_ingestion(
    config: RunnerConfig,
    *,
    engine: Engine,
    transport: HttpTransport | None = None,
) -> IngestionResult:
    """Assemble the pipeline from the seeded catalog and execute the request."""
    seed = coinbase_btc_usd_seed()
    instrument, specification = load_catalog_context(
        engine,
        source_id=seed.source_id,
        provider_symbol=config.symbol,
        at=config.start,
    )
    object_store = FilesystemObjectStore(config.object_root)
    provider = CoinbaseHistoricalProvider(source_id=seed.source_id, transport=transport)
    pipeline = IngestionPipeline(
        provider=provider,
        repository=SQLAlchemyIngestionRepository(engine),
        archive=RawPageArchive(object_store),
        storage=ParquetCandleStore(object_store),
        processor=JsonCandlePageProcessor(
            normalizer=DeterministicNormalizer(build_coinbase_normalizer_config()),
            instrument=instrument,
            specification=specification,
            timeframe=config.timeframe,
            source_format="coinbase",
        ),
        schema_version_id=seed.schema_version_id,
        data_version_id=seed.data_version_id,
        license_reference=config.license_reference,
        retention_reference=config.retention_reference,
        dataset_name=config.dataset_name,
        normalizer_version=config.normalizer_version,
        raw_retention_authorized=config.retention_authorized,
        refresh_generation=config.refresh_generation,
    )
    request = CandleRequest(
        instrument=instrument,
        timeframe=config.timeframe,
        start_time=config.start,
        end_time=config.end,
    )
    return pipeline.run(request)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point: seed the catalog, then execute the ingestion run."""
    config = parse_args(sys.argv[1:] if argv is None else argv)
    if not config.retention_authorized:
        print(
            "refusing to run: raw and normalized retention is not authorized. "
            "Pass --retention-authorized only after JAY's licensing decision (ADR-07).",
            file=sys.stderr,
        )
        raise SystemExit(2)
    engine = create_database_engine()
    try:
        coinbase_btc_usd_seed().apply(engine)
        result = run_ingestion(config, engine=engine)
    finally:
        engine.dispose()
    summary = {
        "run_id": str(result.run_id),
        "idempotency_key": result.idempotency_key,
        "page_count": result.page_count,
        "candle_count": len(result.candles),
        "manifest_id": (
            str(result.publication.manifest_id) if result.publication is not None else None
        ),
        "existing_manifest_id": (
            str(result.existing_manifest_id) if result.existing_manifest_id else None
        ),
    }
    if config.json_output:
        print(json.dumps(summary, sort_keys=True))
    else:
        for key, value in summary.items():
            print(f"{key}: {value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
