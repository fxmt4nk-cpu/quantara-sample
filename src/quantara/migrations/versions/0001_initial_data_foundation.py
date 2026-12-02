"""Create the initial Quantara data foundation."""

import hashlib
from pathlib import Path

from alembic import op
from sqlalchemy import text

revision = "0001_data_foundation"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE SCHEMA market AUTHORIZATION quantara_owner;
        CREATE SCHEMA research AUTHORIZATION quantara_owner;
        CREATE SCHEMA experiments AUTHORIZATION quantara_owner;
        CREATE SCHEMA journal AUTHORIZATION quantara_owner;
        CREATE SCHEMA audit AUTHORIZATION quantara_owner;
        CREATE SCHEMA system AUTHORIZATION quantara_owner;
        GRANT USAGE ON SCHEMA market, research, experiments, journal, audit, system
            TO quantara_app;

        CREATE TABLE system.schema_versions (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            domain TEXT NOT NULL,
            version TEXT NOT NULL,
            fingerprint CHAR(64) NOT NULL,
            description TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (domain, version),
            CHECK (fingerprint ~ '^[0-9a-f]{64}$')
        );

        INSERT INTO system.schema_versions (domain, version, fingerprint, description)
        VALUES (
            'foundation',
            '0001_data_foundation',
            repeat('0', 64),
            'Initial Quantara PostgreSQL data foundation'
        );

        CREATE TABLE system.data_versions (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            domain TEXT NOT NULL,
            version TEXT NOT NULL,
            fingerprint CHAR(64) NOT NULL,
            description TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            supersedes_version_id UUID REFERENCES system.data_versions(id),
            UNIQUE (domain, version),
            CHECK (fingerprint ~ '^[0-9a-f]{64}$')
        );

        CREATE TABLE market.data_sources (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            source_type TEXT NOT NULL,
            license_reference TEXT,
            retention_reference TEXT,
            active BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE market.instruments (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            asset_class TEXT NOT NULL,
            canonical_symbol TEXT NOT NULL,
            base_asset TEXT,
            quote_asset TEXT,
            venue TEXT,
            active BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CHECK (asset_class IN ('forex', 'crypto', 'equity', 'index', 'other')),
            UNIQUE NULLS NOT DISTINCT (asset_class, canonical_symbol, venue)
        );

        CREATE TABLE market.instrument_provider_mappings (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            instrument_id UUID NOT NULL REFERENCES market.instruments(id),
            source_id UUID NOT NULL REFERENCES market.data_sources(id),
            provider_symbol TEXT NOT NULL,
            valid_from TIMESTAMPTZ NOT NULL,
            valid_to TIMESTAMPTZ,
            is_primary BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CHECK (valid_to IS NULL OR valid_to > valid_from),
            UNIQUE (source_id, provider_symbol, valid_from)
        );

        CREATE INDEX ix_instrument_mapping_instrument_validity
            ON market.instrument_provider_mappings (instrument_id, valid_from, valid_to);

        CREATE TABLE market.ingestion_runs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            source_id UUID NOT NULL REFERENCES market.data_sources(id),
            idempotency_key TEXT NOT NULL,
            status TEXT NOT NULL,
            provider_timestamp TIMESTAMPTZ,
            availability_time TIMESTAMPTZ NOT NULL,
            ingestion_time TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            processing_time TIMESTAMPTZ,
            started_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            finished_at TIMESTAMPTZ,
            received_count BIGINT NOT NULL DEFAULT 0,
            accepted_count BIGINT NOT NULL DEFAULT 0,
            rejected_count BIGINT NOT NULL DEFAULT 0,
            error_summary TEXT,
            CHECK (status IN ('started', 'completed', 'partial', 'failed')),
            CHECK (received_count >= 0 AND accepted_count >= 0 AND rejected_count >= 0),
            CHECK (accepted_count + rejected_count <= received_count),
            UNIQUE (source_id, idempotency_key)
        );

        CREATE INDEX ix_ingestion_runs_source_started
            ON market.ingestion_runs (source_id, started_at DESC);

        CREATE TABLE market.dataset_manifests (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            dataset_name TEXT NOT NULL,
            source_id UUID NOT NULL REFERENCES market.data_sources(id),
            ingestion_run_id UUID REFERENCES market.ingestion_runs(id),
            object_uri TEXT NOT NULL,
            checksum CHAR(64) NOT NULL,
            byte_size BIGINT NOT NULL,
            record_count BIGINT NOT NULL,
            range_start TIMESTAMPTZ,
            range_end TIMESTAMPTZ,
            schema_version_id UUID NOT NULL REFERENCES system.schema_versions(id),
            data_version_id UUID NOT NULL REFERENCES system.data_versions(id),
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            license_reference TEXT NOT NULL,
            retention_reference TEXT NOT NULL,
            status TEXT NOT NULL,
            supersedes_manifest_id UUID REFERENCES market.dataset_manifests(id),
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            CHECK (checksum ~ '^[0-9a-f]{64}$'),
            CHECK (byte_size >= 0 AND record_count >= 0),
            CHECK (range_end IS NULL OR range_start IS NULL OR range_end >= range_start),
            CHECK (status IN ('staged', 'verified', 'available', 'rejected', 'expired'))
        );

        CREATE INDEX ix_dataset_manifests_name_created
            ON market.dataset_manifests (dataset_name, created_at DESC);
        CREATE INDEX ix_dataset_manifests_source_range
            ON market.dataset_manifests (source_id, range_start, range_end);

        CREATE TABLE market.data_quality_results (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            ingestion_run_id UUID NOT NULL REFERENCES market.ingestion_runs(id),
            manifest_id UUID REFERENCES market.dataset_manifests(id),
            check_name TEXT NOT NULL,
            passed BOOLEAN NOT NULL,
            checked_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            details JSONB NOT NULL DEFAULT '{}'::jsonb
        );

        CREATE INDEX ix_data_quality_run_checked
            ON market.data_quality_results (ingestion_run_id, checked_at);

        CREATE TABLE research.documents (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            source_id UUID REFERENCES market.data_sources(id),
            ingestion_run_id UUID REFERENCES market.ingestion_runs(id),
            source_record_id TEXT,
            title TEXT NOT NULL,
            source_uri TEXT NOT NULL,
            event_time TIMESTAMPTZ,
            provider_timestamp TIMESTAMPTZ,
            availability_time TIMESTAMPTZ NOT NULL,
            ingestion_time TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            processing_time TIMESTAMPTZ,
            schema_version_id UUID NOT NULL REFERENCES system.schema_versions(id),
            content_checksum CHAR(64),
            object_uri TEXT,
            license_reference TEXT NOT NULL,
            document_type TEXT NOT NULL,
            supersedes_document_id UUID REFERENCES research.documents(id),
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            CHECK (content_checksum IS NULL OR content_checksum ~ '^[0-9a-f]{64}$')
        );

        CREATE UNIQUE INDEX uq_research_document_source_record
            ON research.documents (source_id, source_record_id)
            WHERE source_record_id IS NOT NULL;
        CREATE INDEX ix_research_documents_event_available
            ON research.documents (event_time, availability_time);

        CREATE TABLE research.news_items (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            source_id UUID NOT NULL REFERENCES market.data_sources(id),
            ingestion_run_id UUID REFERENCES market.ingestion_runs(id),
            external_id TEXT NOT NULL,
            headline TEXT NOT NULL,
            source_uri TEXT NOT NULL,
            event_time TIMESTAMPTZ NOT NULL,
            provider_timestamp TIMESTAMPTZ,
            availability_time TIMESTAMPTZ NOT NULL,
            ingestion_time TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            processing_time TIMESTAMPTZ,
            schema_version_id UUID NOT NULL REFERENCES system.schema_versions(id),
            content_checksum CHAR(64),
            object_uri TEXT,
            language TEXT,
            license_reference TEXT NOT NULL,
            supersedes_news_id UUID REFERENCES research.news_items(id),
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            CHECK (content_checksum IS NULL OR content_checksum ~ '^[0-9a-f]{64}$'),
            UNIQUE (source_id, external_id, event_time)
        );

        CREATE INDEX ix_news_items_event_available
            ON research.news_items (event_time, availability_time);

        CREATE TABLE research.macro_events (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            source_id UUID NOT NULL REFERENCES market.data_sources(id),
            ingestion_run_id UUID REFERENCES market.ingestion_runs(id),
            event_key TEXT NOT NULL,
            country_code CHAR(2) NOT NULL,
            title TEXT NOT NULL,
            importance TEXT,
            event_time TIMESTAMPTZ NOT NULL,
            actual_release_time TIMESTAMPTZ,
            provider_timestamp TIMESTAMPTZ,
            availability_time TIMESTAMPTZ NOT NULL,
            ingestion_time TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            processing_time TIMESTAMPTZ,
            schema_version_id UUID NOT NULL REFERENCES system.schema_versions(id),
            actual_value TEXT,
            forecast_value TEXT,
            previous_value TEXT,
            license_reference TEXT NOT NULL,
            supersedes_event_id UUID REFERENCES research.macro_events(id),
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            UNIQUE (source_id, event_key, provider_timestamp)
        );

        CREATE INDEX ix_macro_events_event_available
            ON research.macro_events (event_time, availability_time);

        CREATE TABLE experiments.strategy_definitions (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            strategy_key TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            description TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE experiments.strategy_versions (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            strategy_id UUID NOT NULL REFERENCES experiments.strategy_definitions(id),
            version INTEGER NOT NULL,
            configuration JSONB NOT NULL,
            code_revision TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            supersedes_version_id UUID REFERENCES experiments.strategy_versions(id),
            UNIQUE (strategy_id, version),
            CHECK (version > 0)
        );

        CREATE TABLE experiments.experiments (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            name TEXT NOT NULL,
            strategy_version_id UUID NOT NULL REFERENCES experiments.strategy_versions(id),
            dataset_manifest_id UUID NOT NULL REFERENCES market.dataset_manifests(id),
            status TEXT NOT NULL,
            configuration JSONB NOT NULL,
            code_revision TEXT NOT NULL,
            dependency_lock_hash CHAR(64) NOT NULL,
            random_seed BIGINT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            started_at TIMESTAMPTZ,
            completed_at TIMESTAMPTZ,
            CHECK (status IN ('queued', 'running', 'completed', 'failed', 'cancelled')),
            CHECK (dependency_lock_hash ~ '^[0-9a-f]{64}$')
        );

        CREATE INDEX ix_experiments_status_created
            ON experiments.experiments (status, created_at DESC);

        CREATE TABLE experiments.experiment_artifacts (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            experiment_id UUID NOT NULL REFERENCES experiments.experiments(id),
            artifact_type TEXT NOT NULL,
            object_uri TEXT NOT NULL,
            checksum CHAR(64) NOT NULL,
            byte_size BIGINT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CHECK (checksum ~ '^[0-9a-f]{64}$'),
            CHECK (byte_size >= 0)
        );

        CREATE INDEX ix_experiment_artifacts_experiment
            ON experiments.experiment_artifacts (experiment_id, created_at);

        CREATE TABLE experiments.ai_configuration_refs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            experiment_id UUID NOT NULL REFERENCES experiments.experiments(id),
            reference_type TEXT NOT NULL,
            reference_key TEXT NOT NULL,
            version TEXT NOT NULL,
            configuration_hash CHAR(64),
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CHECK (reference_type IN ('agent', 'model', 'prompt', 'routing', 'feature')),
            CHECK (configuration_hash IS NULL OR configuration_hash ~ '^[0-9a-f]{64}$')
        );

        CREATE INDEX ix_ai_configuration_experiment
            ON experiments.ai_configuration_refs (experiment_id, reference_type);

        CREATE TABLE journal.records (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            record_type TEXT NOT NULL,
            idempotency_key TEXT NOT NULL UNIQUE,
            event_time TIMESTAMPTZ NOT NULL,
            provider_timestamp TIMESTAMPTZ,
            availability_time TIMESTAMPTZ NOT NULL,
            ingestion_time TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            processing_time TIMESTAMPTZ,
            source_id UUID REFERENCES market.data_sources(id),
            ingestion_run_id UUID REFERENCES market.ingestion_runs(id),
            schema_version_id UUID NOT NULL REFERENCES system.schema_versions(id),
            correction_of_id UUID REFERENCES journal.records(id),
            details JSONB NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE INDEX ix_journal_records_type_event
            ON journal.records (record_type, event_time DESC);

        CREATE TABLE audit.events (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            idempotency_key TEXT NOT NULL UNIQUE,
            actor_type TEXT NOT NULL,
            actor_id TEXT NOT NULL,
            action TEXT NOT NULL,
            entity_type TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            event_time TIMESTAMPTZ NOT NULL,
            availability_time TIMESTAMPTZ NOT NULL,
            ingestion_time TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            correlation_id TEXT,
            details JSONB NOT NULL DEFAULT '{}'::jsonb
        );

        CREATE INDEX ix_audit_entity_event
            ON audit.events (entity_type, entity_id, event_time);
        CREATE INDEX ix_audit_correlation
            ON audit.events (correlation_id)
            WHERE correlation_id IS NOT NULL;

        CREATE TABLE system.events (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            event_type TEXT NOT NULL,
            severity TEXT NOT NULL,
            component TEXT NOT NULL,
            event_time TIMESTAMPTZ NOT NULL,
            ingestion_time TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            correlation_id TEXT,
            details JSONB NOT NULL DEFAULT '{}'::jsonb,
            CHECK (severity IN ('debug', 'info', 'warning', 'error', 'critical'))
        );

        CREATE INDEX ix_system_events_component_event
            ON system.events (component, event_time DESC);

        REVOKE UPDATE, DELETE ON audit.events, system.events, journal.records
            FROM quantara_app;
        """
    )
    fingerprint = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    op.execute(
        text(
            """UPDATE system.schema_versions
            SET fingerprint = :fingerprint
            WHERE domain = 'foundation' AND version = :version"""
        ).bindparams(fingerprint=fingerprint, version=revision)
    )


def downgrade() -> None:
    op.execute(
        """
        DROP SCHEMA audit CASCADE;
        DROP SCHEMA journal CASCADE;
        DROP SCHEMA experiments CASCADE;
        DROP SCHEMA research CASCADE;
        DROP SCHEMA market CASCADE;
        DROP SCHEMA system CASCADE;
        """
    )
