"""Tests for the TASK-004 idempotent market-catalog seed."""

from __future__ import annotations

import re
from uuid import UUID, uuid5

import pytest

from quantara.ingestion.seed import (
    SEED_NAMESPACE,
    CatalogSeed,
    coinbase_btc_usd_seed,
)

_HEX_64 = re.compile(r"^[0-9a-f]{64}$")


def test_seed_source_id_matches_coinbase_provider_default() -> None:
    """The seeded source row must use the provider's own deterministic UUID."""
    from quantara.ingestion.providers.coinbase import CoinbaseHistoricalProvider

    seed = coinbase_btc_usd_seed()
    provider = CoinbaseHistoricalProvider()
    assert seed.source_id == provider.source_id


def test_seed_ids_are_deterministic() -> None:
    first = coinbase_btc_usd_seed()
    second = coinbase_btc_usd_seed()
    assert first.instrument_id == second.instrument_id
    assert first.specification_id == second.specification_id
    assert first.mapping_id == second.mapping_id
    assert first.schema_version_id == second.schema_version_id
    assert first.data_version_id == second.data_version_id


def test_seed_ids_derive_from_seed_namespace() -> None:
    seed = coinbase_btc_usd_seed()
    assert seed.instrument_id == uuid5(SEED_NAMESPACE, "instrument:crypto:BTC/USD:coinbase")
    assert seed.mapping_id == uuid5(SEED_NAMESPACE, "mapping:coinbase-exchange:BTC-USD")


def test_seed_version_fingerprints_are_lowercase_sha256() -> None:
    seed = coinbase_btc_usd_seed()
    statements = seed.statements()
    fingerprint_params = [
        value
        for _sql, params in statements
        for key, value in params.items()
        if key == "fingerprint"
    ]
    assert len(fingerprint_params) == 2  # schema_versions + data_versions rows
    for fingerprint in fingerprint_params:
        assert isinstance(fingerprint, str)
        assert _HEX_64.match(fingerprint), fingerprint


def test_seed_license_terms_are_pending_and_conservative() -> None:
    """No permission may be asserted before JAY's licensing decision (ADR-07)."""
    seed = coinbase_btc_usd_seed()
    license_rows = [params for sql, params in seed.statements() if "provider_license_terms" in sql]
    assert len(license_rows) == 1
    row = license_rows[0]
    assert row["review_status"] == "pending"
    assert row["research_allowed"] is False
    assert row["backtesting_allowed"] is False
    assert row["commercial_use_allowed"] is False
    assert row["retention_terms"] != ""
    assert row["evidence_reference"] != ""


def test_seed_statements_are_idempotent() -> None:
    seed = coinbase_btc_usd_seed()
    statements = seed.statements()
    assert len(statements) >= 6  # versions x2, source, instrument, spec, mapping, license
    for sql, _params in statements:
        assert "ON CONFLICT" in sql.upper(), sql


def test_seed_specification_matches_adr06_base_volume() -> None:
    seed = coinbase_btc_usd_seed()
    spec_rows = [params for sql, params in seed.statements() if "instrument_specs" in sql]
    assert len(spec_rows) == 1
    row = spec_rows[0]
    assert row["product_type"] == "crypto"
    assert row["quantity_unit"] == "BTC"
    assert row["tick_size"] > 0


def test_catalog_seed_is_frozen_dataclass() -> None:
    seed = coinbase_btc_usd_seed()
    assert isinstance(seed, CatalogSeed)
    with pytest.raises(AttributeError):
        seed.instrument_id = UUID(int=0)  # type: ignore[misc]
