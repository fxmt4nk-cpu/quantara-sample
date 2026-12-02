"""Tests for the TASK-004 first-real-ingestion driver."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from quantara.ingestion.runner import (
    RunnerConfig,
    build_coinbase_normalizer_config,
    parse_args,
)
from quantara.market_data import Timeframe, VolumeUnit
from quantara.normalization import EpochTimestampUnit

VALID_ARGS = [
    "--symbol",
    "BTC-USD",
    "--start",
    "2024-02-05T00:00:00Z",
    "--end",
    "2024-02-05T01:00:00Z",
    "--object-root",
    "/tmp/quantara-objects",
    "--license-reference",
    "coinbase-market-data-terms-unverified",
    "--retention-reference",
    "retention-pending-jay-decision",
]


def test_parse_args_full() -> None:
    config = parse_args([*VALID_ARGS, "--retention-authorized"])
    assert config.symbol == "BTC-USD"
    assert config.timeframe is Timeframe.M1
    assert config.start == datetime(2024, 2, 5, 0, 0, tzinfo=UTC)
    assert config.end == datetime(2024, 2, 5, 1, 0, tzinfo=UTC)
    assert config.object_root == Path("/tmp/quantara-objects")
    assert config.license_reference == "coinbase-market-data-terms-unverified"
    assert config.retention_reference == "retention-pending-jay-decision"
    assert config.retention_authorized is True


def test_parse_args_requires_license_and_retention_references() -> None:
    with pytest.raises(SystemExit):
        parse_args(
            [
                "--symbol",
                "BTC-USD",
                "--start",
                "2024-02-05T00:00:00Z",
                "--end",
                "2024-02-05T01:00:00Z",
                "--object-root",
                "/tmp/x",
            ]
        )


def test_parse_args_rejects_naive_timestamps() -> None:
    args = [
        "--symbol",
        "BTC-USD",
        "--start",
        "2024-02-05T00:00:00",
        "--end",
        "2024-02-05T01:00:00Z",
        "--object-root",
        "/tmp/x",
        "--license-reference",
        "x",
        "--retention-reference",
        "y",
    ]
    with pytest.raises(SystemExit):
        parse_args(args)


def test_parse_args_rejects_reversed_window() -> None:
    args = [
        "--symbol",
        "BTC-USD",
        "--start",
        "2024-02-05T01:00:00Z",
        "--end",
        "2024-02-05T00:00:00Z",
        "--object-root",
        "/tmp/x",
        "--license-reference",
        "x",
        "--retention-reference",
        "y",
    ]
    with pytest.raises(SystemExit):
        parse_args(args)


def test_parse_args_retention_flag_defaults_off() -> None:
    config = parse_args(VALID_ARGS)
    assert config.retention_authorized is False


def test_coinbase_normalizer_config_matches_provider_layout() -> None:
    config = build_coinbase_normalizer_config()
    assert config.version == "v1"
    assert config.epoch_timestamp_unit is EpochTimestampUnit.SECONDS
    assert config.volume_unit is VolumeUnit.BASE
    for field in ("timestamp", "timeframe", "open", "high", "low", "close", "volume"):
        assert field in config.field_mapping.fields


def test_main_refuses_without_retention_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No engine, no network, no fetch when retention is not explicitly authorized."""
    import quantara.ingestion.runner as runner

    def _forbidden_engine(*args: object, **kwargs: object) -> Any:
        raise AssertionError("engine must not be created when retention is unauthorized")

    monkeypatch.setattr(runner, "create_database_engine", _forbidden_engine)
    with pytest.raises(SystemExit) as excinfo:
        runner.main([*VALID_ARGS, "--json"])
    assert excinfo.value.code == 2


def test_runner_config_carries_refresh_generation() -> None:
    config = parse_args([*VALID_ARGS, "--refresh-generation", "test-gen-1"])
    assert config.refresh_generation == "test-gen-1"


def test_runner_config_is_frozen() -> None:
    config = parse_args(VALID_ARGS)
    assert isinstance(config, RunnerConfig)
    with pytest.raises(AttributeError):
        config.symbol = "ETH-USD"  # type: ignore[misc]


# --- PostgreSQL integration (skip-guarded; first real rehearsal) ---


@pytest.fixture()
def seeded_engine(postgres_engine: Any) -> Any:
    from quantara.ingestion.seed import coinbase_btc_usd_seed

    seed = coinbase_btc_usd_seed()
    seed.apply(postgres_engine)
    return postgres_engine


def test_first_real_ingestion_rehearsal(seeded_engine: Any, tmp_path: Path) -> None:
    """Full driver path against PostgreSQL with a recorded provider payload."""
    from sqlalchemy import text

    from quantara.ingestion.runner import run_ingestion
    from quantara.ingestion.seed import coinbase_btc_usd_seed

    seed = coinbase_btc_usd_seed()
    candles = [
        [1707091200, 42000.0, 42500.0, 42100.0, 42400.0, 12.5],
        [1707091260, 42400.0, 42600.0, 42400.0, 42550.0, 8.3],
    ]

    class _MockTransport:
        def get(self, url: str) -> bytes:
            return json.dumps(candles).encode("utf-8")

    config = parse_args(
        [
            *VALID_ARGS,
            "--object-root",
            str(tmp_path / "objects"),
            "--retention-authorized",
            "--refresh-generation",
            f"test-{datetime.now(UTC).timestamp()}",
        ]
    )
    result = run_ingestion(config, engine=seeded_engine, transport=_MockTransport())

    assert result.publication is not None
    assert len(result.candles) == 2
    assert result.candles[0].close == Decimal("42400.0")

    parquet_files = list((tmp_path / "objects").rglob("*.parquet"))
    assert parquet_files, "normalized shard must exist on disk"

    with seeded_engine.connect() as connection:
        manifest_status = connection.execute(
            text("SELECT status FROM market.dataset_manifests WHERE id = :id"),
            {"id": result.publication.manifest_id},
        ).scalar_one()
        assert manifest_status == "available"

        file_count = connection.execute(
            text("SELECT count(*) FROM market.dataset_manifest_files WHERE manifest_id = :id"),
            {"id": result.publication.manifest_id},
        ).scalar_one()
        assert file_count == len(result.publication.shards)

    # Idempotent rerun with the same refresh generation returns the existing manifest.
    rerun = run_ingestion(config, engine=seeded_engine, transport=_MockTransport())
    assert rerun.existing_manifest_id == result.publication.manifest_id
    assert rerun.page_count == 0
    assert rerun.existing_manifest_id == result.publication.manifest_id
    assert rerun.page_count == 0

    # Re-seeding is a no-op.
    seed.apply(seeded_engine)
    with seeded_engine.connect() as connection:
        source_count = connection.execute(
            text("SELECT count(*) FROM market.data_sources WHERE id = :id"),
            {"id": seed.source_id},
        ).scalar_one()
        assert source_count == 1
