from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from importlib import import_module
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, Engine, create_engine, inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from quantara.database import check_database, database_url
from quantara.datasets import ParquetCandleStore, calculate_checksum, publish_candle_dataset
from quantara.ingestion.repository import SQLAlchemyIngestionRepository, StoredCheckpoint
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
from quantara.object_store import FilesystemObjectStore
from quantara.quality import (
    QualitySeverity,
    SQLAlchemyQualityRepository,
    evaluate_quality,
)


@pytest.fixture(scope="session")
def postgres_engine() -> Iterator[Engine]:
    app_url_string = os.environ.get("QUANTARA_TEST_DATABASE_URL")
    migration_url_string = os.environ.get("QUANTARA_TEST_MIGRATION_URL")
    if not app_url_string or not migration_url_string:
        pytest.skip("Set dedicated local test and migration database URLs to run PostgreSQL tests")

    app_url = database_url({"QUANTARA_DATABASE_URL": app_url_string})
    migration_url = database_url({"QUANTARA_DATABASE_URL": migration_url_string})
    if app_url.database != "quantara_test" or migration_url.database != app_url.database:
        pytest.fail("Integration tests must use the dedicated quantara_test database")
    if app_url.username != "quantara_app" or migration_url.username != "quantara_migrator":
        pytest.fail("Use quantara_app for tests and quantara_migrator for schema migrations")

    previous_url = os.environ.get("QUANTARA_DATABASE_URL")
    os.environ["QUANTARA_DATABASE_URL"] = migration_url.render_as_string(hide_password=False)
    try:
        command.upgrade(Config("alembic.ini"), "head")
    finally:
        if previous_url is None:
            os.environ.pop("QUANTARA_DATABASE_URL", None)
        else:
            os.environ["QUANTARA_DATABASE_URL"] = previous_url

    engine = create_engine(app_url, pool_pre_ping=True)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def connection(postgres_engine: Engine) -> Iterator[Connection]:
    with postgres_engine.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection
        finally:
            transaction.rollback()


def add_source(connection: Connection) -> UUID:
    return connection.execute(
        text(
            """INSERT INTO market.data_sources (code, name, source_type)
            VALUES (:code, :name, 'test') RETURNING id"""
        ),
        {"code": f"test-{datetime.now(UTC).timestamp()}", "name": "Test source"},
    ).scalar_one()


def add_instrument(
    connection: Connection,
    symbol: str = "EUR/USD",
    instrument_id: UUID | None = None,
) -> UUID:
    return connection.execute(
        text(
            """INSERT INTO market.instruments
            (id, asset_class, canonical_symbol, base_asset, quote_asset, venue)
            VALUES (COALESCE(:id, gen_random_uuid()), 'forex', :symbol, 'EUR', 'USD', 'otc')
            RETURNING id"""
        ),
        {"symbol": symbol, "id": instrument_id},
    ).scalar_one()


def add_run(connection: Connection, source_id: UUID) -> UUID:
    return connection.execute(
        text(
            """INSERT INTO market.ingestion_runs
            (source_id, idempotency_key, status, availability_time)
            VALUES (:source_id, :key, 'started', CURRENT_TIMESTAMP) RETURNING id"""
        ),
        {"source_id": source_id, "key": f"run-{datetime.now(UTC).timestamp()}"},
    ).scalar_one()


def add_candle(source_id: UUID, run_id: UUID) -> NormalizedCandle:
    return NormalizedCandle(
        instrument_id=UUID("11111111-1111-4111-8111-111111111111"),
        specification_id=UUID("22222222-2222-4222-8222-222222222222"),
        source_id=source_id,
        mapping_id=UUID("44444444-4444-4444-8444-444444444444"),
        run_id=run_id,
        timeframe=Timeframe.M1,
        bar_start_ns=1_767_225_600_123_456_789,
        bar_end_ns=1_767_225_660_123_456_789,
        open=Decimal("1.000000000000000001"),
        high=Decimal("1.1"),
        low=Decimal("0.9"),
        close=Decimal("1.05"),
        volume=Decimal("2.5"),
        volume_unit=VolumeUnit.BASE,
        availability_time=datetime(2026, 1, 1, tzinfo=UTC),
        ingestion_time=datetime(2026, 1, 1, tzinfo=UTC),
        normalizer_version="catalog-fixture",
        schema_version="market.v1",
    )


def test_migration_creates_owned_schemas_and_foundation_tables(postgres_engine: Engine) -> None:
    inspector = inspect(postgres_engine)
    expected_schemas = {
        "market",
        "research",
        "experiments",
        "journal",
        "audit",
        "system",
        "registry",
    }
    assert expected_schemas <= set(inspector.get_schema_names())
    assert {
        "instruments",
        "instrument_provider_mappings",
        "data_sources",
        "ingestion_runs",
        "ingestion_attempts",
        "ingestion_checkpoints",
        "instrument_specs",
        "trading_calendars",
        "provider_license_terms",
        "dataset_manifests",
        "dataset_manifest_files",
        "dataset_coverage",
        "data_quality_results",
    } <= set(inspector.get_table_names(schema="market"))
    assert {
        "documents",
        "news_items",
        "macro_events",
    } <= set(inspector.get_table_names(schema="research"))
    assert {
        "strategy_definitions",
        "strategy_versions",
        "experiments",
        "experiment_artifacts",
        "ai_configuration_refs",
        "experiment_metrics",
    } <= set(inspector.get_table_names(schema="experiments"))
    assert {
        "holdout_tickets",
        "strategy_state_transitions",
        "sealed_holdouts",
        "promoted_strategies",
    } <= set(inspector.get_table_names(schema="registry"))
    assert "events" in inspector.get_table_names(schema="audit")
    assert "records" in inspector.get_table_names(schema="journal")
    assert {"events", "schema_versions", "data_versions"} <= set(
        inspector.get_table_names(schema="system")
    )
    assert {
        "severity",
        "check_version",
        "evaluated_count",
        "affected_count",
        "affected_range_start",
        "affected_range_end",
    } <= {
        column["name"] for column in inspector.get_columns("data_quality_results", schema="market")
    }
    assert {
        "normalizer_version",
        "configuration_version_id",
        "coverage_summary",
    } <= {column["name"] for column in inspector.get_columns("dataset_manifests", schema="market")}


def test_ingestion_repository_persists_mapping_attempt_and_checkpoint(
    postgres_engine: Engine,
) -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    end = start + timedelta(minutes=1)
    with postgres_engine.begin() as connection:
        source_id = add_source(connection)
        instrument_id = add_instrument(connection, f"INGESTION-{uuid4()}")
        mapping_id = connection.execute(
            text(
                """
                INSERT INTO market.instrument_provider_mappings (
                    instrument_id, source_id, provider_symbol, valid_from, valid_to
                ) VALUES (:instrument_id, :source_id, 'TEST-ALIAS', :start, :end)
                RETURNING id
                """
            ),
            {
                "instrument_id": instrument_id,
                "source_id": source_id,
                "start": start,
                "end": end,
            },
        ).scalar_one()

    repository = SQLAlchemyIngestionRepository(postgres_engine)
    mappings = repository.resolve_mappings(source_id, instrument_id, start, end)
    assert len(mappings) == 1
    assert mappings[0].mapping.mapping_id == mapping_id

    run = repository.start_or_resume_run(source_id, f"test-{uuid4()}", start)
    checkpoint = StoredCheckpoint(
        request_key="a" * 64,
        page_number=0,
        cursor_in=None,
        cursor_out=None,
        page_sha256="b" * 64,
        coverage_start=start,
        coverage_end=end,
        checkpointed_at=start + timedelta(minutes=2),
    )
    repository.record_page(
        run.run_id,
        checkpoint,
        attempt_started_at=start,
        received_count=0,
        accepted_count=0,
        rejected_count=0,
    )

    stored = repository.checkpoints(run.run_id, checkpoint.request_key)
    assert stored == (checkpoint,)
    with postgres_engine.connect() as connection:
        status, received, accepted = connection.execute(
            text(
                """
                SELECT status, received_count, accepted_count
                FROM market.ingestion_runs WHERE id = :run_id
                """
            ),
            {"run_id": run.run_id},
        ).one()
        attempt_count = connection.execute(
            text("SELECT COUNT(*) FROM market.ingestion_attempts WHERE ingestion_run_id = :run_id"),
            {"run_id": run.run_id},
        ).scalar_one()
    assert (status, received, accepted) == ("started", 0, 0)
    assert attempt_count == 1


def test_ingestion_completion_publishes_manifest_and_run_atomically(
    postgres_engine: Engine, tmp_path
) -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    instrument_id = uuid4()
    specification_id = uuid4()
    with postgres_engine.begin() as connection:
        source_id = add_source(connection)
        add_instrument(connection, f"INGESTION-COMPLETE-{uuid4()}", instrument_id)
        connection.execute(
            text(
                """
                INSERT INTO market.instrument_specs (
                    id, instrument_id, spec_version, product_type, tick_size,
                    quantity_step, quantity_unit, price_scale, effective_start,
                    provenance_reference
                ) VALUES (
                    :specification_id, :instrument_id, 1, 'forex', 0.00001,
                    0.01, 'base', 5, '2026-01-01T00:00:00Z', 'ingestion-test'
                )
                """
            ),
            {"specification_id": specification_id, "instrument_id": instrument_id},
        )
        schema_version_id = connection.execute(
            text(
                """
                SELECT id FROM system.schema_versions
                WHERE domain = 'foundation' AND version = '0001_data_foundation'
                """
            )
        ).scalar_one()
        data_version_id = connection.execute(
            text(
                """
                INSERT INTO system.data_versions (domain, version, fingerprint, description)
                VALUES ('market', :version, repeat('5', 64), 'Ingestion completion test')
                RETURNING id
                """
            ),
            {"version": f"ingestion-complete-{uuid4()}"},
        ).scalar_one()

    repository = SQLAlchemyIngestionRepository(postgres_engine)
    run = repository.start_or_resume_run(source_id, f"completion-{uuid4()}", start)
    candle = replace(
        add_candle(source_id, run.run_id),
        instrument_id=instrument_id,
        specification_id=specification_id,
    )
    publication = repository.complete_run(
        run.run_id,
        finished_at=start + timedelta(minutes=2),
        candles=(candle,),
        storage=ParquetCandleStore(FilesystemObjectStore(tmp_path)),
        dataset_name="ingestion-completion-test",
        source_id=source_id,
        schema_version_id=schema_version_id,
        data_version_id=data_version_id,
        license_reference="test-license",
        retention_reference="test-retention",
        normalizer_version="catalog-fixture",
        configuration_version_id=data_version_id,
        normalization_configuration_hash="a" * 64,
    )

    with postgres_engine.connect() as connection:
        run_status = connection.execute(
            text("SELECT status FROM market.ingestion_runs WHERE id = :run_id"),
            {"run_id": run.run_id},
        ).scalar_one()
        manifest_status = connection.execute(
            text("SELECT status FROM market.dataset_manifests WHERE id = :manifest_id"),
            {"manifest_id": publication.manifest_id},
        ).scalar_one()
        configuration_id = connection.execute(
            text(
                "SELECT configuration_version_id FROM market.dataset_manifests "
                "WHERE id = :manifest_id"
            ),
            {"manifest_id": publication.manifest_id},
        ).scalar_one()
        manifest_metadata = connection.execute(
            text("SELECT metadata FROM market.dataset_manifests WHERE id = :manifest_id"),
            {"manifest_id": publication.manifest_id},
        ).scalar_one()
    assert (run_status, manifest_status, configuration_id) == (
        "completed",
        "available",
        data_version_id,
    )
    assert manifest_metadata == {"normalization_configuration_hash": "a" * 64}


def test_migration_downgrade_preserves_phase_2_catalog(postgres_engine: Engine) -> None:
    config = Config("alembic.ini")
    previous_url = os.environ.get("QUANTARA_DATABASE_URL")
    migration_url = os.environ["QUANTARA_TEST_MIGRATION_URL"]
    os.environ["QUANTARA_DATABASE_URL"] = migration_url
    migrator_engine = create_engine(migration_url)
    try:
        with migrator_engine.begin() as conn:
            conn.execute(
                text(
                    "DO $$ BEGIN "
                    "IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema = 'trading' AND table_name = 'executions') THEN "
                    "TRUNCATE TABLE trading.executions CASCADE; "
                    "END IF; "
                    "IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema = 'trading' AND table_name = 'active_orders') THEN "
                    "TRUNCATE TABLE trading.active_orders CASCADE; "
                    "END IF; "
                    "IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema = 'trading' AND table_name = 'mt5_order_context') THEN "
                    "TRUNCATE TABLE trading.mt5_order_context CASCADE; "
                    "END IF; "
                    "IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema = 'factory' AND table_name = 'cycle_results') THEN "
                    "TRUNCATE TABLE factory.cycle_results CASCADE; "
                    "END IF; "
                    "IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema = 'factory' AND table_name = 'research_jobs') THEN "
                    "TRUNCATE TABLE factory.research_jobs CASCADE; "
                    "END IF; "
                    "END $$;"
                )
            )
        command.downgrade(config, "0001_data_foundation")
        inspector = inspect(postgres_engine)
        market_tables = set(inspector.get_table_names(schema="market"))
        assert "instruments" in market_tables
        assert "dataset_manifests" in market_tables
        assert "instrument_specs" not in market_tables
        assert "dataset_manifest_files" not in market_tables
        assert "severity" not in {
            column["name"]
            for column in inspector.get_columns("data_quality_results", schema="market")
        }
    finally:
        try:
            command.upgrade(config, "head")
        finally:
            migrator_engine.dispose()
            if previous_url is None:
                os.environ.pop("QUANTARA_DATABASE_URL", None)
            else:
                os.environ["QUANTARA_DATABASE_URL"] = previous_url


def test_instrument_specs_and_provider_mappings_are_effective_dated(
    connection: Connection,
) -> None:
    source_id = add_source(connection)
    instrument_id = add_instrument(connection, f"EFFECTIVE-DATED-{uuid4()}")
    other_instrument_id = add_instrument(connection, "GBP/USD")
    start = datetime(2026, 1, 1, tzinfo=UTC)
    end = start + timedelta(days=30)
    calendar_id = connection.execute(
        text(
            """INSERT INTO market.trading_calendars
            (calendar_code, version, timezone, definition, definition_sha256,
             provenance_reference)
            VALUES ('fx-otc', 'v1', 'UTC', '{}'::jsonb, :checksum, 'test-fixture')
            RETURNING id"""
        ),
        {"checksum": "b" * 64},
    ).scalar_one()
    with pytest.raises(DBAPIError), connection.begin_nested():
        connection.execute(
            text("UPDATE market.trading_calendars SET timezone = 'Europe/London' WHERE id = :id"),
            {"id": calendar_id},
        )
    spec_id = connection.execute(
        text(
            """INSERT INTO market.instrument_specs
            (instrument_id, spec_version, product_type, base_asset, quote_asset, venue,
             tick_size, quantity_step, quantity_unit, price_scale, trading_calendar_id,
             effective_start, effective_end, provenance_reference)
            VALUES (:instrument_id, 1, 'forex', 'EUR', 'USD', 'otc',
                    0.00001, 0.01, 'base', 5, :calendar_id,
                    :start, NULL, 'test-fixture')
            RETURNING id"""
        ),
        {
            "instrument_id": instrument_id,
            "calendar_id": calendar_id,
            "start": start,
        },
    ).scalar_one()
    assert spec_id is not None

    with pytest.raises(DBAPIError), connection.begin_nested():
        connection.execute(
            text(
                """INSERT INTO market.instrument_specs
                (instrument_id, spec_version, product_type, tick_size, quantity_step,
                 quantity_unit, price_scale, effective_start, provenance_reference)
                VALUES (:instrument_id, 2, 'forex', 0.00001, 0.01, 'base', 5,
                        :start, 'overlapping-fixture')"""
            ),
            {"instrument_id": instrument_id, "start": start + timedelta(days=1)},
        )

    spec_end = start + timedelta(days=10)
    connection.execute(
        text("UPDATE market.instrument_specs SET effective_end = :end WHERE id = :id"),
        {"end": spec_end, "id": spec_id},
    )
    next_spec_id = connection.execute(
        text(
            """INSERT INTO market.instrument_specs
            (instrument_id, spec_version, product_type, base_asset, quote_asset, venue,
             tick_size, quantity_step, quantity_unit, price_scale, trading_calendar_id,
             effective_start, provenance_reference)
            VALUES (:instrument_id, 2, 'forex', 'EUR', 'USD', 'otc',
                    0.00001, 0.01, 'base', 5, :calendar_id,
                    :start, 'test-fixture') RETURNING id"""
        ),
        {
            "instrument_id": instrument_id,
            "calendar_id": calendar_id,
            "start": spec_end,
        },
    ).scalar_one()
    assert next_spec_id is not None

    connection.execute(
        text(
            """INSERT INTO market.instrument_provider_mappings
            (instrument_id, source_id, provider_symbol, valid_from, valid_to)
            VALUES (:instrument_id, :source_id, 'EURUSD', :start, NULL)"""
        ),
        {"instrument_id": instrument_id, "source_id": source_id, "start": start},
    )
    with pytest.raises(DBAPIError), connection.begin_nested():
        connection.execute(
            text(
                """INSERT INTO market.instrument_provider_mappings
                (instrument_id, source_id, provider_symbol, valid_from, valid_to)
                VALUES (:instrument_id, :source_id, 'EURUSD', :start, NULL)"""
            ),
            {
                "instrument_id": other_instrument_id,
                "source_id": source_id,
                "start": start + timedelta(days=1),
            },
        )

    mapping_id = connection.execute(
        text(
            """SELECT id FROM market.instrument_provider_mappings
            WHERE source_id = :source_id AND provider_symbol = 'EURUSD'"""
        ),
        {"source_id": source_id},
    ).scalar_one()
    connection.execute(
        text(
            """UPDATE market.instrument_provider_mappings
            SET valid_to = :end WHERE id = :mapping_id"""
        ),
        {"end": end, "mapping_id": mapping_id},
    )
    connection.execute(
        text(
            """INSERT INTO market.instrument_provider_mappings
            (instrument_id, source_id, provider_symbol, valid_from, valid_to)
            VALUES (:instrument_id, :source_id, 'EURUSD', :end, NULL)"""
        ),
        {"instrument_id": other_instrument_id, "source_id": source_id, "end": end},
    )
    assert (
        connection.execute(
            text(
                """SELECT count(*) FROM audit.events
            WHERE entity_type = 'instrument_provider_mapping'
              AND entity_id = :mapping_id AND action = 'close_effective_interval'"""
            ),
            {"mapping_id": str(mapping_id)},
        ).scalar_one()
        == 1
    )
    assert (
        connection.execute(
            text(
                """SELECT count(*) FROM audit.events
            WHERE entity_type = 'instrument_spec' AND entity_id = :spec_id
              AND action = 'close_effective_interval'"""
            ),
            {"spec_id": str(spec_id)},
        ).scalar_one()
        == 1
    )


def test_ingestion_attempts_and_checkpoints_are_append_only(connection: Connection) -> None:
    source_id = add_source(connection)
    run_id = add_run(connection, source_id)
    with pytest.raises(IntegrityError), connection.begin_nested():
        connection.execute(
            text(
                """INSERT INTO market.ingestion_attempts
                (ingestion_run_id, attempt_number, status, finished_at)
                VALUES (:run_id, 1, 'failed', CURRENT_TIMESTAMP)"""
            ),
            {"run_id": UUID(int=0)},
        )
    attempt_id = connection.execute(
        text(
            """INSERT INTO market.ingestion_attempts
            (ingestion_run_id, attempt_number, status, finished_at,
             received_count, accepted_count)
            VALUES (:run_id, 1, 'failed', CURRENT_TIMESTAMP, 1, 0) RETURNING id"""
        ),
        {"run_id": run_id},
    ).scalar_one()
    with pytest.raises(IntegrityError), connection.begin_nested():
        connection.execute(
            text(
                """INSERT INTO market.ingestion_attempts
                (ingestion_run_id, attempt_number, status)
                VALUES (:run_id, 1, 'started')"""
            ),
            {"run_id": run_id},
        )
    with pytest.raises(DBAPIError), connection.begin_nested():
        connection.execute(
            text("UPDATE market.ingestion_attempts SET status = 'completed' WHERE id = :id"),
            {"id": attempt_id},
        )

    checkpoint_id = connection.execute(
        text(
            """INSERT INTO market.ingestion_checkpoints
            (ingestion_run_id, request_key, page_number, cursor_out_redacted, page_sha256)
            VALUES (:run_id, 'request-1', 0, 'opaque-redacted-cursor', :checksum)
            RETURNING id"""
        ),
        {"run_id": run_id, "checksum": "c" * 64},
    ).scalar_one()
    with pytest.raises(IntegrityError), connection.begin_nested():
        connection.execute(
            text(
                """INSERT INTO market.ingestion_checkpoints
                (ingestion_run_id, request_key, page_number, page_sha256)
                VALUES (:run_id, 'request-1', 0, :checksum)"""
            ),
            {"run_id": run_id, "checksum": "d" * 64},
        )
    with pytest.raises(DBAPIError), connection.begin_nested():
        connection.execute(
            text("UPDATE market.ingestion_checkpoints SET page_number = 1 WHERE id = :id"),
            {"id": checkpoint_id},
        )


def test_license_terms_are_immutable_after_approval(connection: Connection) -> None:
    source_id = add_source(connection)
    license_id = connection.execute(
        text(
            """INSERT INTO market.provider_license_terms
            (source_id, license_version, effective_start, research_allowed,
             backtesting_allowed, paper_allowed, live_allowed, commercial_use_allowed,
             retention_terms, redistribution_allowed, attribution_required,
             derived_data_restrictions, evidence_reference, review_status)
            VALUES (:source_id, 'v1', CURRENT_TIMESTAMP, TRUE, TRUE, FALSE, FALSE,
                    FALSE, '30 days', FALSE, TRUE, 'No redistribution',
                    'https://example.invalid/license', 'pending')
            RETURNING id"""
        ),
        {"source_id": source_id},
    ).scalar_one()
    connection.execute(
        text(
            """UPDATE market.provider_license_terms
            SET review_status = 'approved', reviewed_at = CURRENT_TIMESTAMP
            WHERE id = :id"""
        ),
        {"id": license_id},
    )
    with pytest.raises(DBAPIError), connection.begin_nested():
        connection.execute(
            text(
                "UPDATE market.provider_license_terms SET retention_terms = 'forever' "
                "WHERE id = :id"
            ),
            {"id": license_id},
        )
    with pytest.raises(DBAPIError), connection.begin_nested():
        connection.execute(
            text("DELETE FROM market.provider_license_terms WHERE id = :id"),
            {"id": license_id},
        )


def test_manifest_files_coverage_and_quality_catalog(connection: Connection) -> None:
    source_id = add_source(connection)
    instrument_id = add_instrument(connection)
    schema_version_id = connection.execute(
        text(
            """SELECT id FROM system.schema_versions
            WHERE domain = 'foundation' AND version = '0001_data_foundation'"""
        )
    ).scalar_one()
    data_version_id = connection.execute(
        text(
            """INSERT INTO system.data_versions
            (domain, version, fingerprint, description)
            VALUES ('market', :version, repeat('2', 64), 'Phase 3B test data version')
            RETURNING id"""
        ),
        {"version": f"test-{datetime.now(UTC).timestamp()}"},
    ).scalar_one()
    run_id = add_run(connection, source_id)
    manifest_id = connection.execute(
        text(
            """INSERT INTO market.dataset_manifests
            (dataset_name, source_id, ingestion_run_id, object_uri, checksum, byte_size,
             record_count, schema_version_id, data_version_id, license_reference,
             retention_reference, status)
            VALUES ('catalog-fixture', :source_id, :run_id, 'file:///tmp/root.json',
                    :checksum, 10, 1, :schema_id, :data_id, 'test-license',
                    'test-retention', 'staged')
            RETURNING id"""
        ),
        {
            "source_id": source_id,
            "run_id": run_id,
            "checksum": "e" * 64,
            "schema_id": schema_version_id,
            "data_id": data_version_id,
        },
    ).scalar_one()
    start = datetime(2026, 3, 1, tzinfo=UTC)
    end = start + timedelta(days=1)
    file_id = connection.execute(
        text(
            """INSERT INTO market.dataset_manifest_files
            (manifest_id, object_key, checksum, byte_size, record_count,
             schema_version_id, instrument_id, event_type, timeframe,
             coverage_start, coverage_end)
            VALUES (:manifest_id, 'normalized/eurusd/m1/part-1', :checksum, 10, 1,
                    :schema_id, :instrument_id, 'candle', 'M1', :start, :end)
            RETURNING id"""
        ),
        {
            "manifest_id": manifest_id,
            "checksum": "f" * 64,
            "schema_id": schema_version_id,
            "instrument_id": instrument_id,
            "start": start,
            "end": end,
        },
    ).scalar_one()
    coverage = {
        "manifest_id": manifest_id,
        "instrument_id": instrument_id,
        "start": start,
        "end": end,
    }
    coverage_statement = text(
        """INSERT INTO market.dataset_coverage
        (manifest_id, instrument_id, timeframe, coverage_start, coverage_end,
         observed_start, observed_end, expected_record_count, observed_record_count,
         completeness)
        VALUES (:manifest_id, :instrument_id, 'M1', :start, :end, :start, :end,
                1440, 1440, 'complete')"""
    )
    connection.execute(coverage_statement, coverage)
    with pytest.raises(IntegrityError), connection.begin_nested():
        connection.execute(coverage_statement, coverage)

    quality_id = connection.execute(
        text(
            """INSERT INTO market.data_quality_results
            (ingestion_run_id, manifest_id, check_name, passed, severity, check_version,
             evaluated_count, affected_count, affected_range_start, affected_range_end,
             details)
            VALUES (:run_id, :manifest_id, 'fixture-check', TRUE, 'info', 'v1',
                    1, 0, :start, :end, '{\"source\":\"test\"}'::jsonb)
            RETURNING id"""
        ),
        {"run_id": run_id, "manifest_id": manifest_id, "start": start, "end": end},
    ).scalar_one()

    connection.execute(
        text("UPDATE market.dataset_manifests SET status = 'verified' WHERE id = :id"),
        {"id": manifest_id},
    )
    connection.execute(
        text(
            """UPDATE market.dataset_manifests SET status = 'available',
            normalizer_version = 'v1', coverage_summary = '{}'::jsonb WHERE id = :id"""
        ),
        {"id": manifest_id},
    )
    with pytest.raises(DBAPIError), connection.begin_nested():
        connection.execute(
            text(
                """INSERT INTO market.dataset_manifest_files
                (manifest_id, object_key, checksum, byte_size, record_count,
                 schema_version_id, event_type)
                VALUES (:manifest_id, 'too-late', :checksum, 0, 0, :schema_id, 'quote')"""
            ),
            {
                "manifest_id": manifest_id,
                "checksum": "1" * 64,
                "schema_id": schema_version_id,
            },
        )
    with pytest.raises(DBAPIError), connection.begin_nested():
        connection.execute(
            text("UPDATE market.dataset_manifests SET normalizer_version = 'v2' WHERE id = :id"),
            {"id": manifest_id},
        )
    with pytest.raises(DBAPIError), connection.begin_nested():
        connection.execute(
            text("DELETE FROM market.dataset_manifests WHERE id = :id"),
            {"id": manifest_id},
        )
    with pytest.raises(DBAPIError), connection.begin_nested():
        connection.execute(
            text("UPDATE market.dataset_manifest_files SET record_count = 2 WHERE id = :id"),
            {"id": file_id},
        )
    with pytest.raises(DBAPIError), connection.begin_nested():
        connection.execute(
            text("DELETE FROM market.dataset_coverage WHERE manifest_id = :id"),
            {"id": manifest_id},
        )
    with pytest.raises(DBAPIError), connection.begin_nested():
        connection.execute(
            text("UPDATE market.data_quality_results SET passed = FALSE WHERE id = :id"),
            {"id": quality_id},
        )


def test_catalog_runtime_permissions_remain_least_privilege(connection: Connection) -> None:
    permissions = connection.execute(
        text(
            """SELECT
                has_schema_privilege(current_user, 'market', 'CREATE'),
                pg_has_role(current_user, 'quantara_owner', 'MEMBER'),
                has_table_privilege(current_user, 'market.ingestion_attempts', 'UPDATE'),
                has_table_privilege(current_user, 'market.ingestion_checkpoints', 'DELETE'),
                has_table_privilege(current_user, 'market.dataset_manifest_files', 'UPDATE'),
                has_table_privilege(current_user, 'market.dataset_coverage', 'DELETE'),
                has_table_privilege(current_user, 'market.data_quality_results', 'UPDATE'),
                has_column_privilege(current_user, 'market.instrument_specs',
                                     'effective_end', 'UPDATE'),
                has_table_privilege('quantara_migrator', 'market.instrument_specs', 'INSERT'),
                pg_has_role('quantara_migrator', 'quantara_owner', 'MEMBER'),
                (SELECT rolsuper FROM pg_roles WHERE rolname = 'quantara_bootstrap'),
                has_database_privilege('quantara_bootstrap', current_database(), 'CREATE')"""
        )
    ).one()

    assert permissions == (
        False,
        False,
        False,
        False,
        False,
        False,
        False,
        True,
        True,
        True,
        True,
        True,
    )


def test_parquet_publication_is_verified_before_catalog_availability(
    connection: Connection, tmp_path
) -> None:
    source_id = add_source(connection)
    instrument_id = add_instrument(connection, f"PARQUET-{uuid4()}")
    specification_id = uuid4()
    connection.execute(
        text(
            """INSERT INTO market.instrument_specs
            (id, instrument_id, spec_version, product_type, tick_size, quantity_step,
             quantity_unit, price_scale, effective_start, provenance_reference)
            VALUES (:specification_id, :instrument_id, 1, 'forex', 0.00001, 0.01,
                    'base', 5, '2026-01-01T00:00:00Z', 'parquet-fixture')"""
        ),
        {
            "specification_id": specification_id,
            "instrument_id": instrument_id,
        },
    )
    run_id = add_run(connection, source_id)
    schema_version_id = connection.execute(
        text(
            """SELECT id FROM system.schema_versions
            WHERE domain = 'foundation' AND version = '0001_data_foundation'"""
        )
    ).scalar_one()
    data_version_id = connection.execute(
        text(
            """INSERT INTO system.data_versions
            (domain, version, fingerprint, description)
            VALUES ('market', :version, repeat('3', 64), 'Parquet publication fixture')
            RETURNING id"""
        ),
        {"version": f"parquet-{datetime.now(UTC).timestamp()}"},
    ).scalar_one()
    candle = replace(
        add_candle(source_id, run_id),
        instrument_id=instrument_id,
        specification_id=specification_id,
    )
    store = ParquetCandleStore(FilesystemObjectStore(tmp_path))

    publication = publish_candle_dataset(
        connection,
        store,
        [candle],
        dataset_name="fixture-candles",
        source_id=source_id,
        ingestion_run_id=run_id,
        schema_version_id=schema_version_id,
        data_version_id=data_version_id,
        license_reference="fixture-license",
        retention_reference="fixture-retention",
        normalizer_version="catalog-fixture",
    )

    assert publication.record_count == 1
    assert publication.shards[0].record_count == 1
    assert store.read_shard(publication.shards[0]) == (candle,)
    manifest = connection.execute(
        text(
            """SELECT status, checksum, byte_size, record_count, range_start, range_end,
                      normalizer_version, coverage_summary
            FROM market.dataset_manifests WHERE id = :id"""
        ),
        {"id": publication.manifest_id},
    ).one()
    assert manifest.status == "available"
    assert manifest.checksum == publication.root_manifest.checksum
    assert manifest.byte_size == publication.root_manifest.byte_size
    assert manifest.record_count == 1
    assert manifest.normalizer_version == "catalog-fixture"
    assert manifest.range_start == datetime(2026, 1, 1, 0, 0, 0, 123456, tzinfo=UTC)
    assert manifest.range_end == datetime(2026, 1, 1, 0, 1, 0, 123457, tzinfo=UTC)
    root_bytes = store.object_store.get(publication.root_manifest.key)
    assert calculate_checksum(root_bytes) == manifest.checksum

    shard_catalog = connection.execute(
        text(
            """SELECT object_key, checksum, byte_size, record_count, schema_version_id,
                      instrument_id, instrument_spec_id, event_type, timeframe
            FROM market.dataset_manifest_files WHERE manifest_id = :id"""
        ),
        {"id": publication.manifest_id},
    ).one()
    shard_reference = publication.shards[0]
    assert shard_catalog.object_key == shard_reference.object.key
    assert shard_catalog.checksum == shard_reference.object.checksum
    assert shard_catalog.byte_size == shard_reference.object.byte_size
    assert shard_catalog.record_count == shard_reference.record_count
    assert shard_catalog.schema_version_id == schema_version_id
    assert shard_catalog.instrument_id == instrument_id
    assert shard_catalog.instrument_spec_id == specification_id
    assert (shard_catalog.event_type, shard_catalog.timeframe) == ("candle", "M1")
    coverage = connection.execute(
        text(
            """SELECT completeness, observed_record_count FROM market.dataset_coverage
            WHERE manifest_id = :id"""
        ),
        {"id": publication.manifest_id},
    ).one()
    assert (coverage.completeness, coverage.observed_record_count) == ("unknown", 1)


def test_database_failure_after_object_write_leaves_no_false_catalog_publication(
    connection: Connection, tmp_path
) -> None:
    source_id = add_source(connection)
    run_id = add_run(connection, source_id)
    data_version_id = connection.execute(
        text(
            """INSERT INTO system.data_versions
            (domain, version, fingerprint, description)
            VALUES ('market', :version, repeat('4', 64), 'Failed Parquet publication fixture')
            RETURNING id"""
        ),
        {"version": f"failed-parquet-{datetime.now(UTC).timestamp()}"},
    ).scalar_one()
    candle = add_candle(source_id, run_id)
    object_store = FilesystemObjectStore(tmp_path)
    store = ParquetCandleStore(object_store)

    with pytest.raises(IntegrityError), connection.begin_nested():
        publish_candle_dataset(
            connection,
            store,
            [candle],
            dataset_name="orphan-fixture",
            source_id=source_id,
            ingestion_run_id=run_id,
            schema_version_id=UUID(int=0),
            data_version_id=data_version_id,
            license_reference="fixture-license",
            retention_reference="fixture-retention",
            normalizer_version="catalog-fixture",
        )

    assert list(tmp_path.rglob("*.parquet"))
    assert not connection.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM market.dataset_manifests "
            "WHERE dataset_name = 'orphan-fixture')"
        )
    ).scalar_one()


def test_database_health_check_reports_postgresql_18(postgres_engine: Engine) -> None:
    from quantara.database import DatabaseHealthError

    with postgres_engine.connect() as conn:
        major_version = conn.execute(
            text("SELECT current_setting('server_version_num')::integer / 10000")
        ).scalar_one()

    if major_version != 18:
        with pytest.raises(DatabaseHealthError, match="PostgreSQL 18 is required"):
            check_database(postgres_engine)
        pytest.skip(f"Host PostgreSQL major version is {major_version}; PostgreSQL 18 not installed")

    health = check_database(postgres_engine)

    assert health.database == "quantara_test"
    assert health.server_version == "18"


def test_quality_results_persist_with_scope_and_remain_append_only(
    connection: Connection,
    postgres_engine: Engine,
) -> None:
    source_id = add_source(connection)
    instrument_id = add_instrument(connection, f"QUALITY-{uuid4()}")
    run_id = add_run(connection, source_id)
    start = datetime(2026, 1, 1, tzinfo=UTC)
    mapping_id = uuid4()
    specification_id = uuid4()
    connection.execute(
        text(
            """
            INSERT INTO market.instrument_provider_mappings (
                id, instrument_id, source_id, provider_symbol, valid_from
            ) VALUES (:mapping_id, :instrument_id, :source_id, 'QUALITY', :valid_from)
            """
        ),
        {
            "mapping_id": mapping_id,
            "instrument_id": instrument_id,
            "source_id": source_id,
            "valid_from": start - timedelta(days=1),
        },
    )
    instrument = InstrumentRef(
        instrument_id=instrument_id,
        specification_id=specification_id,
        product_type=ProductType.FOREX,
        base="EUR",
        quote="USD",
        effective_start=start - timedelta(days=1),
    )
    mapping = InstrumentMapping(
        mapping_id=mapping_id,
        instrument_id=instrument_id,
        source_id=source_id,
        provider_symbol="QUALITY",
        effective_start=start - timedelta(days=1),
    )
    specification = InstrumentSpecification(
        specification_id=specification_id,
        product_type=ProductType.FOREX,
        effective_start=start - timedelta(days=1),
    )
    candle = add_candle(source_id, run_id)
    candle = replace(
        candle,
        instrument_id=instrument_id,
        specification_id=specification_id,
        mapping_id=mapping_id,
        run_id=run_id,
    )
    rejected_candle = replace(
        candle,
        bar_start_ns=candle.bar_start_ns + 60_000_000_000,
        bar_end_ns=candle.bar_end_ns + 60_000_000_000,
        open=Decimal("-1"),
        high=Decimal("1.2"),
        low=Decimal("-1"),
        close=Decimal("1.1"),
    )
    crossed_quote = QuoteEvent(
        instrument_id=instrument_id,
        specification_id=specification_id,
        source_id=source_id,
        mapping_id=mapping_id,
        run_id=run_id,
        event_time_ns=candle.bar_start_ns,
        bid="1.1",
        ask="1.0",
        availability_time=start,
        ingestion_time=start,
    )
    report = evaluate_quality(
        (candle, rejected_candle, crossed_quote),
        run_id=run_id,
        instruments=(instrument,),
        mappings=(mapping,),
        specifications=(specification,),
    )
    assert report.severity is QualitySeverity.REJECT

    repository = SQLAlchemyQualityRepository(postgres_engine)
    first_ids = repository.append(report, connection=connection)
    second_ids = repository.append(report, connection=connection)
    assert len(first_ids) == len(report.results)
    assert len(second_ids) == len(report.results)
    assert set(first_ids).isdisjoint(second_ids)

    persisted = connection.execute(
        text(
            """
            SELECT check_name, severity, check_version, passed, evaluated_count,
                   affected_count, details->>'decision' AS decision,
                   details->>'run_id' AS detail_run_id,
                   details->'affected_observations' AS affected_observations,
                   details->'affected_range_ns' AS affected_range_ns
            FROM market.data_quality_results
            WHERE id = ANY(:ids)
            ORDER BY check_name
            """
        ),
        {"ids": list(first_ids)},
    ).all()
    assert len(persisted) == len(report.results)
    assert all(row.detail_run_id == str(run_id) for row in persisted)
    assert {row.decision for row in persisted} == {"accept", "warning", "reject"}
    crossed_result = next(row for row in persisted if row.check_name == "crossed_bid_ask_quotes")
    assert crossed_result.severity == "warning"
    assert crossed_result.check_version == "1"
    assert crossed_result.passed is True
    assert crossed_result.affected_count == 1
    assert crossed_result.affected_observations[0]["mapping_id"] == str(mapping_id)
    assert crossed_result.affected_range_ns["start"] == candle.bar_start_ns
    rejected_result = next(
        row for row in persisted if row.check_name == "price_quantity_volume_validation"
    )
    assert rejected_result.severity == "reject"
    assert rejected_result.passed is False
    assert rejected_result.affected_count == 1

    with pytest.raises(DBAPIError), connection.begin_nested():
        connection.execute(
            text("UPDATE market.data_quality_results SET passed = FALSE WHERE id = :id"),
            {"id": first_ids[0]},
        )
    with pytest.raises(DBAPIError), connection.begin_nested():
        connection.execute(
            text("DELETE FROM market.data_quality_results WHERE id = :id"),
            {"id": first_ids[0]},
        )

    phase_3f_migration = import_module(
        "quantara.migrations.versions.0003_phase_3f_quality_severity"
    )
    with (
        Operations.context(MigrationContext.configure(connection)),
        pytest.raises(RuntimeError, match="accept/reject evidence exists"),
    ):
        phase_3f_migration.downgrade()


def test_runtime_role_cannot_update_append_only_records(connection: Connection) -> None:
    permissions = connection.execute(
        text(
            """SELECT has_table_privilege(current_user, 'audit.events', 'UPDATE'),
            has_table_privilege(current_user, 'system.events', 'UPDATE'),
            has_table_privilege(current_user, 'journal.records', 'UPDATE'),
            has_table_privilege(current_user, 'experiments.experiment_metrics', 'UPDATE')"""
        )
    ).one()

    assert permissions == (False, False, False, False)


def test_ingestion_run_idempotency_and_utc_provenance(connection: Connection) -> None:
    source_id = add_source(connection)
    provider_time = datetime(2026, 10, 1, 12, 0, tzinfo=timezone(timedelta(hours=2)))
    availability_time = provider_time + timedelta(seconds=1)
    insert = text(
        """INSERT INTO market.ingestion_runs
        (source_id, idempotency_key, status, provider_timestamp, availability_time)
        VALUES (:source_id, 'same-delivery', 'completed', :provider_time, :available)
        ON CONFLICT (source_id, idempotency_key) DO NOTHING
        RETURNING id"""
    )

    first_id = connection.execute(
        insert,
        {"source_id": source_id, "provider_time": provider_time, "available": availability_time},
    ).scalar_one()
    duplicate_id = connection.execute(
        insert,
        {"source_id": source_id, "provider_time": provider_time, "available": availability_time},
    ).scalar_one_or_none()
    stored = connection.execute(
        text(
            "SELECT provider_timestamp, availability_time, ingestion_time "
            "FROM market.ingestion_runs WHERE id = :id"
        ),
        {"id": first_id},
    ).one()

    assert duplicate_id is None
    assert stored.provider_timestamp == provider_time.astimezone(UTC)
    assert stored.availability_time == availability_time.astimezone(UTC)
    assert stored.ingestion_time.tzinfo is not None


def test_database_rejects_invalid_ingestion_counts(connection: Connection) -> None:
    source_id = add_source(connection)
    statement = text(
        """INSERT INTO market.ingestion_runs
        (source_id, idempotency_key, status, availability_time, received_count,
         accepted_count, rejected_count)
        VALUES (:source_id, 'invalid-counts', 'completed', CURRENT_TIMESTAMP, 1, 2, 0)"""
    )

    with pytest.raises(IntegrityError), connection.begin_nested():
        connection.execute(statement, {"source_id": source_id})


def test_manifest_checksum_and_time_range_constraints(connection: Connection) -> None:
    source_id = add_source(connection)
    schema_version_id = connection.execute(
        text(
            """SELECT id FROM system.schema_versions
            WHERE domain = 'foundation' AND version = '0001_data_foundation'"""
        )
    ).scalar_one()
    data_version_id = connection.execute(
        text(
            """INSERT INTO system.data_versions
            (domain, version, fingerprint, description)
            VALUES ('market', 'test-v1', repeat('1', 64), 'Integration test data version')
            RETURNING id"""
        )
    ).scalar_one()
    statement = text(
        """INSERT INTO market.dataset_manifests
        (dataset_name, source_id, object_uri, checksum, byte_size, record_count,
         schema_version_id, data_version_id, license_reference, retention_reference,
         status, range_start, range_end)
        VALUES ('sample', :source_id, 'file:///tmp/sample', :checksum, :byte_size, 1,
                :schema_version_id, :data_version_id, 'test-license', 'test-retention', 'verified',
                :range_start, :range_end)"""
    )
    now = datetime.now(UTC)
    valid_parameters = {
        "source_id": source_id,
        "checksum": "a" * 64,
        "byte_size": 1,
        "schema_version_id": schema_version_id,
        "data_version_id": data_version_id,
        "range_start": now,
        "range_end": now,
    }
    connection.execute(statement, valid_parameters)

    invalid_parameters = [
        {**valid_parameters, "checksum": "not-a-sha256"},
        {**valid_parameters, "byte_size": -1},
        {**valid_parameters, "range_start": now + timedelta(seconds=1)},
    ]
    for parameters in invalid_parameters:
        with pytest.raises(IntegrityError), connection.begin_nested():
            connection.execute(statement, parameters)


def test_failed_ingestion_is_durably_recordable(connection: Connection) -> None:
    source_id = add_source(connection)
    run_id = add_run(connection, source_id)
    result = connection.execute(
        text(
            """INSERT INTO market.ingestion_runs
            (source_id, idempotency_key, status, availability_time, error_summary)
            VALUES (:source_id, 'failed-provider-poll', 'failed', CURRENT_TIMESTAMP,
                    'provider timeout') RETURNING status, error_summary"""
        ),
        {"source_id": source_id},
    ).one()

    assert result.status == "failed"
    assert result.error_summary == "provider timeout"
    quality_id = connection.execute(
        text(
            """INSERT INTO market.data_quality_results
            (ingestion_run_id, check_name, passed)
            VALUES (:run_id, 'legacy-phase-2-check', TRUE) RETURNING id"""
        ),
        {"run_id": run_id},
    ).scalar_one()
    assert (
        connection.execute(
            text("SELECT severity FROM market.data_quality_results WHERE id = :id"),
            {"id": quality_id},
        ).scalar_one()
        is None
    )
