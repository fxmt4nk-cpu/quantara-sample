"""Idempotent market-catalog seed for the first real ingestion run (TASK-004).

Seeds the catalog rows a real Coinbase BTC-USD run needs: schema/data version
registrations, the data source, instrument and specification, the provider
mapping, and a *pending* license-terms record. License terms stay conservative:
no usage permission is asserted until JAY's licensing decision (ADR-07).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid5

from sqlalchemy import Engine, text

from quantara.datasets import CANDLE_SCHEMA_NAME, CANDLE_SCHEMA_VERSION
from quantara.ingestion.providers.coinbase import CoinbaseHistoricalProvider

SEED_NAMESPACE = UUID("7b3f9c2e-5a1d-4e8b-9c6a-2d4f0a1b3c5d")

_COINBASE_HISTORY_START = datetime(2015, 1, 1, tzinfo=UTC)
_TERMS_EFFECTIVE = datetime(2026, 10, 5, tzinfo=UTC)


def _fingerprint(*parts: str) -> str:
    return hashlib.sha256(":".join(parts).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CatalogSeed:
    """Deterministic identity and row payloads for the first-run catalog seed."""

    source_id: UUID
    instrument_id: UUID
    specification_id: UUID
    mapping_id: UUID
    schema_version_id: UUID
    data_version_id: UUID
    license_terms_id: UUID

    def statements(self) -> tuple[tuple[str, dict[str, Any]], ...]:
        """Idempotent INSERT statements in dependency order."""
        schema_fingerprint = _fingerprint(CANDLE_SCHEMA_NAME, CANDLE_SCHEMA_VERSION)
        data_fingerprint = _fingerprint("quantara.market.candles", "data", "v1")
        return (
            (
                """
                INSERT INTO system.schema_versions (id, domain, version, fingerprint, description)
                VALUES (:id, :domain, :version, :fingerprint, :description)
                ON CONFLICT (domain, version) DO NOTHING
                """,
                {
                    "id": self.schema_version_id,
                    "domain": "market",
                    "version": CANDLE_SCHEMA_VERSION,
                    "fingerprint": schema_fingerprint,
                    "description": "Phase 3C Parquet candle dataset schema (market.v1)",
                },
            ),
            (
                """
                INSERT INTO system.data_versions (id, domain, version, fingerprint, description)
                VALUES (:id, :domain, :version, :fingerprint, :description)
                ON CONFLICT (domain, version) DO NOTHING
                """,
                {
                    "id": self.data_version_id,
                    "domain": "market.candles",
                    "version": "v1",
                    "fingerprint": data_fingerprint,
                    "description": "Initial candle data version (TASK-004 first real ingestion)",
                },
            ),
            (
                """
                INSERT INTO market.data_sources (
                    id, code, name, source_type, license_reference, retention_reference
                ) VALUES (
                    :id, :code, :name, :source_type, :license_reference, :retention_reference
                )
                ON CONFLICT (code) DO NOTHING
                """,
                {
                    "id": self.source_id,
                    "code": "coinbase-exchange",
                    "name": "Coinbase Exchange",
                    "source_type": "exchange",
                    "license_reference": "coinbase-market-data-terms-unverified",
                    "retention_reference": "retention-pending-jay-decision",
                },
            ),
            (
                """
                INSERT INTO market.instruments (
                    id, asset_class, canonical_symbol, base_asset, quote_asset, venue
                ) VALUES (
                    :id, :asset_class, :canonical_symbol, :base_asset, :quote_asset, :venue
                )
                ON CONFLICT (asset_class, canonical_symbol, venue) DO NOTHING
                """,
                {
                    "id": self.instrument_id,
                    "asset_class": "crypto",
                    "canonical_symbol": "BTC/USD",
                    "base_asset": "BTC",
                    "quote_asset": "USD",
                    "venue": "coinbase",
                },
            ),
            (
                """
                INSERT INTO market.instrument_specs (
                    id, instrument_id, spec_version, product_type, base_asset, quote_asset,
                    venue, contract_code, tick_size, quantity_step, quantity_unit,
                    price_scale, effective_start, provenance_reference
                ) VALUES (
                    :id, :instrument_id, :spec_version, :product_type, :base_asset,
                    :quote_asset, :venue, :contract_code, :tick_size, :quantity_step,
                    :quantity_unit, :price_scale, :effective_start, :provenance_reference
                )
                ON CONFLICT (instrument_id, spec_version) DO NOTHING
                """,
                {
                    "id": self.specification_id,
                    "instrument_id": self.instrument_id,
                    "spec_version": 1,
                    "product_type": "crypto",
                    "base_asset": "BTC",
                    "quote_asset": "USD",
                    "venue": "coinbase",
                    "contract_code": "BTC-USD",
                    "tick_size": Decimal("0.01"),
                    "quantity_step": Decimal("0.00000001"),
                    "quantity_unit": "BTC",
                    "price_scale": 2,
                    "effective_start": _COINBASE_HISTORY_START,
                    "provenance_reference": "task-004-seed:coinbase-btc-usd",
                },
            ),
            (
                """
                INSERT INTO market.instrument_provider_mappings (
                    id, instrument_id, source_id, provider_symbol, valid_from, is_primary
                ) VALUES (
                    :id, :instrument_id, :source_id, :provider_symbol, :valid_from, TRUE
                )
                ON CONFLICT (source_id, provider_symbol, valid_from) DO NOTHING
                """,
                {
                    "id": self.mapping_id,
                    "instrument_id": self.instrument_id,
                    "source_id": self.source_id,
                    "provider_symbol": "BTC-USD",
                    "valid_from": _COINBASE_HISTORY_START,
                },
            ),
            (
                """
                INSERT INTO market.provider_license_terms (
                    id, source_id, license_version, effective_start,
                    research_allowed, backtesting_allowed, paper_allowed, live_allowed,
                    commercial_use_allowed, retention_terms, redistribution_allowed,
                    attribution_required, attribution_text, derived_data_restrictions,
                    api_limits, evidence_reference, review_status
                ) VALUES (
                    :id, :source_id, :license_version, :effective_start,
                    :research_allowed, :backtesting_allowed, :paper_allowed, :live_allowed,
                    :commercial_use_allowed, :retention_terms, :redistribution_allowed,
                    :attribution_required, NULL, :derived_data_restrictions,
                    CAST(:api_limits AS JSONB), :evidence_reference, :review_status
                )
                ON CONFLICT (source_id, license_version) DO NOTHING
                """,
                {
                    "id": self.license_terms_id,
                    "source_id": self.source_id,
                    "license_version": "coinbase-market-data-2026-10",
                    "research_allowed": False,
                    "backtesting_allowed": False,
                    "paper_allowed": False,
                    "live_allowed": False,
                    "commercial_use_allowed": False,
                    "redistribution_allowed": False,
                    "attribution_required": True,
                    "review_status": "pending",
                    "effective_start": _TERMS_EFFECTIVE,
                    "retention_terms": (
                        "Unverified: raw and normalized retention requires written provider "
                        "confirmation; JAY decision pending (TASK-004 blocked)."
                    ),
                    "derived_data_restrictions": "Unresolved — see evidence reference.",
                    "api_limits": json.dumps(
                        {"public_rest_per_second": 10, "burst_per_second": 15}
                    ),
                    "evidence_reference": (
                        "docs/phases/PHASE_3G_PROVIDER_DUE_DILIGENCE.txt (Coinbase Exchange row)"
                    ),
                },
            ),
        )

    def apply(self, engine: Engine) -> None:
        """Apply all seed statements in one transaction; safe to re-run."""
        with engine.begin() as connection:
            for sql, params in self.statements():
                connection.execute(text(sql), params)


def coinbase_btc_usd_seed() -> CatalogSeed:
    """The deterministic seed for the Coinbase Exchange BTC-USD first run."""
    source_id = CoinbaseHistoricalProvider().source_id
    return CatalogSeed(
        source_id=source_id,
        instrument_id=uuid5(SEED_NAMESPACE, "instrument:crypto:BTC/USD:coinbase"),
        specification_id=uuid5(SEED_NAMESPACE, "spec:crypto:BTC/USD:coinbase:v1"),
        mapping_id=uuid5(SEED_NAMESPACE, "mapping:coinbase-exchange:BTC-USD"),
        schema_version_id=uuid5(SEED_NAMESPACE, "schema-version:market:market.v1"),
        data_version_id=uuid5(SEED_NAMESPACE, "data-version:market.candles:v1"),
        license_terms_id=uuid5(
            SEED_NAMESPACE, "license-terms:coinbase-exchange:coinbase-market-data-2026-10"
        ),
    )
