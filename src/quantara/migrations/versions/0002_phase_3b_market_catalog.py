"""Add the Phase 3B market-data catalog."""

from alembic import op
from sqlalchemy import text

revision = "0002_phase_3b_market_catalog"
down_revision = "0001_data_foundation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conflicts = (
        op.get_bind()
        .execute(
            text(
                """
            SELECT left_mapping.id AS left_id, right_mapping.id AS right_id,
                   left_mapping.source_id, left_mapping.provider_symbol
            FROM market.instrument_provider_mappings AS left_mapping
            JOIN market.instrument_provider_mappings AS right_mapping
              ON left_mapping.id < right_mapping.id
             AND left_mapping.source_id = right_mapping.source_id
             AND left_mapping.provider_symbol = right_mapping.provider_symbol
             AND tstzrange(left_mapping.valid_from, left_mapping.valid_to, '[)')
                 && tstzrange(right_mapping.valid_from, right_mapping.valid_to, '[)')
            ORDER BY left_mapping.source_id, left_mapping.provider_symbol
            LIMIT 10
            """
            )
        )
        .all()
    )
    if conflicts:
        raise RuntimeError(
            "Cannot add provider mapping overlap protection; resolve existing conflicts "
            f"without deleting or rewriting history. Sample conflicts: {conflicts}"
        )

    op.execute(
        """
        CREATE EXTENSION IF NOT EXISTS btree_gist;

        CREATE TABLE market.trading_calendars (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            calendar_code TEXT NOT NULL,
            version TEXT NOT NULL,
            timezone TEXT NOT NULL,
            definition JSONB NOT NULL,
            definition_sha256 CHAR(64) NOT NULL,
            provenance_reference TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (calendar_code, version),
            CHECK (calendar_code <> ''),
            CHECK (version <> ''),
            CHECK (timezone <> ''),
            CHECK (jsonb_typeof(definition) = 'object'),
            CHECK (definition_sha256 ~ '^[0-9a-f]{64}$')
        );

        CREATE TABLE market.instrument_specs (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            instrument_id UUID NOT NULL REFERENCES market.instruments(id),
            spec_version INTEGER NOT NULL,
            product_type TEXT NOT NULL,
            base_asset TEXT,
            quote_asset TEXT,
            venue TEXT,
            contract_code TEXT,
            tick_size NUMERIC(38, 18) NOT NULL,
            quantity_step NUMERIC(38, 18) NOT NULL,
            quantity_unit TEXT NOT NULL,
            price_scale SMALLINT NOT NULL,
            trading_calendar_id UUID REFERENCES market.trading_calendars(id),
            effective_start TIMESTAMPTZ NOT NULL,
            effective_end TIMESTAMPTZ,
            provenance_reference TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (instrument_id, spec_version),
            UNIQUE (id, instrument_id),
            EXCLUDE USING gist (
                instrument_id WITH =,
                tstzrange(effective_start, effective_end, '[)') WITH &&
            ),
            CHECK (spec_version > 0),
            CHECK (product_type IN ('forex', 'crypto', 'future', 'index', 'unknown')),
            CHECK (base_asset IS NULL OR base_asset <> ''),
            CHECK (quote_asset IS NULL OR quote_asset <> ''),
            CHECK (tick_size > 0),
            CHECK (quantity_step > 0),
            CHECK (quantity_unit <> ''),
            CHECK (price_scale BETWEEN 0 AND 18),
            CHECK (effective_end IS NULL OR effective_end > effective_start),
            CHECK (provenance_reference <> '')
        );

        CREATE INDEX ix_instrument_specs_instrument_effective
            ON market.instrument_specs (instrument_id, effective_start, effective_end);

        ALTER TABLE market.instrument_provider_mappings
            ADD CONSTRAINT ex_instrument_provider_mappings_effective_overlap
            EXCLUDE USING gist (
                source_id WITH =,
                provider_symbol WITH =,
                tstzrange(valid_from, valid_to, '[)') WITH &&
            );

        CREATE TABLE market.provider_license_terms (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            source_id UUID NOT NULL REFERENCES market.data_sources(id),
            license_version TEXT NOT NULL,
            effective_start TIMESTAMPTZ NOT NULL,
            effective_end TIMESTAMPTZ,
            research_allowed BOOLEAN NOT NULL,
            backtesting_allowed BOOLEAN NOT NULL,
            paper_allowed BOOLEAN NOT NULL,
            live_allowed BOOLEAN NOT NULL,
            commercial_use_allowed BOOLEAN NOT NULL,
            retention_terms TEXT NOT NULL,
            redistribution_allowed BOOLEAN NOT NULL,
            attribution_required BOOLEAN NOT NULL,
            attribution_text TEXT,
            derived_data_restrictions TEXT NOT NULL,
            api_limits JSONB NOT NULL DEFAULT '{}'::jsonb,
            evidence_reference TEXT NOT NULL,
            review_status TEXT NOT NULL,
            reviewed_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (source_id, license_version),
            CHECK (license_version <> ''),
            CHECK (effective_end IS NULL OR effective_end > effective_start),
            CHECK (jsonb_typeof(api_limits) = 'object'),
            CHECK (evidence_reference <> ''),
            CHECK (review_status IN ('pending', 'approved', 'rejected', 'revoked', 'expired')),
            CHECK (review_status <> 'approved' OR reviewed_at IS NOT NULL)
        );

        CREATE INDEX ix_provider_license_terms_source_effective
            ON market.provider_license_terms (source_id, effective_start, effective_end);

        CREATE TABLE market.ingestion_attempts (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            ingestion_run_id UUID NOT NULL REFERENCES market.ingestion_runs(id),
            attempt_number INTEGER NOT NULL,
            started_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            finished_at TIMESTAMPTZ NOT NULL,
            status TEXT NOT NULL,
            error_class TEXT,
            retryable BOOLEAN NOT NULL DEFAULT FALSE,
            retry_after_seconds INTEGER,
            received_count BIGINT NOT NULL DEFAULT 0,
            accepted_count BIGINT NOT NULL DEFAULT 0,
            rejected_count BIGINT NOT NULL DEFAULT 0,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (ingestion_run_id, attempt_number),
            CHECK (attempt_number > 0),
            CHECK (finished_at >= started_at),
            CHECK (status IN ('completed', 'partial', 'failed')),
            CHECK (
                error_class IS NULL OR error_class IN (
                    'timeout', 'rate_limit', 'authentication', 'entitlement',
                    'invalid_request', 'parse', 'network', 'database',
                    'object_store', 'unknown'
                )
            ),
            CHECK (retry_after_seconds IS NULL OR retry_after_seconds >= 0),
            CHECK (
                received_count >= 0 AND accepted_count >= 0 AND rejected_count >= 0
                AND accepted_count + rejected_count <= received_count
            )
        );

        CREATE INDEX ix_ingestion_attempts_run_started
            ON market.ingestion_attempts (ingestion_run_id, started_at);

        CREATE TABLE market.ingestion_checkpoints (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            ingestion_run_id UUID NOT NULL REFERENCES market.ingestion_runs(id),
            request_key TEXT NOT NULL,
            page_number BIGINT NOT NULL,
            cursor_in_redacted TEXT,
            cursor_out_redacted TEXT,
            page_sha256 CHAR(64) NOT NULL,
            coverage_start TIMESTAMPTZ,
            coverage_end TIMESTAMPTZ,
            checkpointed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (ingestion_run_id, request_key, page_number),
            CHECK (request_key <> ''),
            CHECK (page_number >= 0),
            CHECK (page_sha256 ~ '^[0-9a-f]{64}$'),
            CHECK (
                (coverage_start IS NULL AND coverage_end IS NULL)
                OR (
                    coverage_start IS NOT NULL AND coverage_end IS NOT NULL
                    AND coverage_end > coverage_start
                )
            )
        );

        CREATE INDEX ix_ingestion_checkpoints_run_request_page
            ON market.ingestion_checkpoints (ingestion_run_id, request_key, page_number);

        ALTER TABLE market.dataset_manifests
            ADD COLUMN normalizer_version TEXT,
            ADD COLUMN configuration_version_id UUID REFERENCES system.data_versions(id),
            ADD COLUMN coverage_summary JSONB,
            ADD CONSTRAINT ck_dataset_manifests_coverage_summary_object
                CHECK (
                    coverage_summary IS NULL
                    OR jsonb_typeof(coverage_summary) = 'object'
                );

        CREATE INDEX ix_dataset_manifests_configuration_version
            ON market.dataset_manifests (configuration_version_id)
            WHERE configuration_version_id IS NOT NULL;

        CREATE TABLE market.dataset_manifest_files (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            manifest_id UUID NOT NULL REFERENCES market.dataset_manifests(id),
            object_key TEXT NOT NULL,
            checksum CHAR(64) NOT NULL,
            byte_size BIGINT NOT NULL,
            record_count BIGINT NOT NULL,
            schema_version_id UUID NOT NULL REFERENCES system.schema_versions(id),
            instrument_id UUID REFERENCES market.instruments(id),
            instrument_spec_id UUID,
            event_type TEXT NOT NULL,
            timeframe TEXT,
            coverage_start TIMESTAMPTZ,
            coverage_end TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (manifest_id, object_key),
            FOREIGN KEY (instrument_spec_id, instrument_id)
                REFERENCES market.instrument_specs(id, instrument_id),
            CHECK (object_key <> ''),
            CHECK (checksum ~ '^[0-9a-f]{64}$'),
            CHECK (byte_size >= 0 AND record_count >= 0),
            CHECK (event_type IN ('candle', 'quote')),
            CHECK (
                timeframe IS NULL
                OR timeframe IN ('M1', 'M5', 'M15', 'M30', 'H1', 'H4', 'D1')
            ),
            CHECK (
                (coverage_start IS NULL AND coverage_end IS NULL)
                OR (
                    coverage_start IS NOT NULL AND coverage_end IS NOT NULL
                    AND coverage_end > coverage_start
                )
            ),
            CHECK (instrument_spec_id IS NULL OR instrument_id IS NOT NULL)
        );

        CREATE INDEX ix_dataset_manifest_files_instrument_coverage
            ON market.dataset_manifest_files (instrument_id, event_type, timeframe,
                                              coverage_start, coverage_end);

        CREATE TABLE market.dataset_coverage (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            manifest_id UUID NOT NULL REFERENCES market.dataset_manifests(id),
            instrument_id UUID NOT NULL REFERENCES market.instruments(id),
            timeframe TEXT NOT NULL,
            coverage_start TIMESTAMPTZ NOT NULL,
            coverage_end TIMESTAMPTZ NOT NULL,
            observed_start TIMESTAMPTZ,
            observed_end TIMESTAMPTZ,
            expected_record_count BIGINT,
            observed_record_count BIGINT,
            completeness TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (
                manifest_id, instrument_id, timeframe, coverage_start, coverage_end
            ),
            CHECK (timeframe IN ('M1', 'M5', 'M15', 'M30', 'H1', 'H4', 'D1')),
            CHECK (coverage_end > coverage_start),
            CHECK (
                (observed_start IS NULL AND observed_end IS NULL)
                OR (
                    observed_start IS NOT NULL AND observed_end IS NOT NULL
                    AND observed_end > observed_start
                    AND observed_start >= coverage_start
                    AND observed_end <= coverage_end
                )
            ),
            CHECK (
                expected_record_count IS NULL OR expected_record_count >= 0
            ),
            CHECK (
                observed_record_count IS NULL OR observed_record_count >= 0
            ),
            CHECK (
                expected_record_count IS NULL OR observed_record_count IS NULL
                OR observed_record_count <= expected_record_count
            ),
            CHECK (completeness IN ('complete', 'partial', 'unknown')),
            CHECK (
                completeness <> 'complete'
                OR (
                    observed_start = coverage_start
                    AND observed_end = coverage_end
                )
            )
        );

        CREATE INDEX ix_dataset_coverage_instrument_range
            ON market.dataset_coverage (instrument_id, timeframe, coverage_start, coverage_end);

        ALTER TABLE market.data_quality_results
            ADD COLUMN severity TEXT,
            ADD COLUMN check_version TEXT,
            ADD COLUMN evaluated_count BIGINT,
            ADD COLUMN affected_count BIGINT,
            ADD COLUMN affected_range_start TIMESTAMPTZ,
            ADD COLUMN affected_range_end TIMESTAMPTZ,
            ADD CONSTRAINT ck_data_quality_severity
                CHECK (
                    severity IS NULL
                    OR severity IN ('info', 'warning', 'error', 'critical')
                ),
            ADD CONSTRAINT ck_data_quality_counts
                CHECK (
                    (evaluated_count IS NULL OR evaluated_count >= 0)
                    AND (affected_count IS NULL OR affected_count >= 0)
                    AND (
                        evaluated_count IS NULL OR affected_count IS NULL
                        OR affected_count <= evaluated_count
                    )
                ),
            ADD CONSTRAINT ck_data_quality_affected_range
                CHECK (
                    (affected_range_start IS NULL AND affected_range_end IS NULL)
                    OR (
                        affected_range_start IS NOT NULL
                        AND affected_range_end IS NOT NULL
                        AND affected_range_end > affected_range_start
                    )
                );

        CREATE INDEX ix_data_quality_severity_checked
            ON market.data_quality_results (severity, checked_at);

        CREATE FUNCTION market.reject_catalog_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            RAISE EXCEPTION '% is append-only; write a new version instead', TG_TABLE_NAME
                USING ERRCODE = '55000';
        END;
        $$;

        CREATE FUNCTION market.protect_trading_calendar()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            RAISE EXCEPTION 'trading calendar definitions are immutable'
                USING ERRCODE = '55000';
        END;
        $$;

        CREATE TRIGGER trading_calendars_immutable
            BEFORE UPDATE OR DELETE ON market.trading_calendars
            FOR EACH ROW EXECUTE FUNCTION market.protect_trading_calendar();

        CREATE TRIGGER ingestion_attempts_immutable
            BEFORE UPDATE OR DELETE ON market.ingestion_attempts
            FOR EACH ROW EXECUTE FUNCTION market.reject_catalog_mutation();

        CREATE TRIGGER ingestion_checkpoints_immutable
            BEFORE UPDATE OR DELETE ON market.ingestion_checkpoints
            FOR EACH ROW EXECUTE FUNCTION market.reject_catalog_mutation();

        CREATE TRIGGER dataset_manifest_files_immutable
            BEFORE UPDATE OR DELETE ON market.dataset_manifest_files
            FOR EACH ROW EXECUTE FUNCTION market.reject_catalog_mutation();

        CREATE TRIGGER dataset_coverage_immutable
            BEFORE UPDATE OR DELETE ON market.dataset_coverage
            FOR EACH ROW EXECUTE FUNCTION market.reject_catalog_mutation();

        CREATE TRIGGER data_quality_results_immutable
            BEFORE UPDATE OR DELETE ON market.data_quality_results
            FOR EACH ROW EXECUTE FUNCTION market.reject_catalog_mutation();

        CREATE FUNCTION market.protect_approved_license_terms()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'provider license terms cannot be deleted'
                    USING ERRCODE = '55000';
            END IF;
            IF OLD.review_status = 'approved' THEN
                RAISE EXCEPTION 'approved provider license terms are immutable'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $$;

        CREATE TRIGGER provider_license_terms_immutable_after_approval
            BEFORE UPDATE OR DELETE ON market.provider_license_terms
            FOR EACH ROW EXECUTE FUNCTION market.protect_approved_license_terms();

        CREATE FUNCTION market.protect_instrument_spec_effective_period()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        DECLARE
            event_time TIMESTAMPTZ := clock_timestamp();
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'instrument specifications cannot be deleted'
                    USING ERRCODE = '55000';
            END IF;

            IF TG_OP = 'UPDATE' THEN
                IF OLD.effective_end IS NULL
                   AND NEW.effective_end IS NOT NULL
                   AND (to_jsonb(NEW) - 'effective_end') = (to_jsonb(OLD) - 'effective_end')
                THEN
                    INSERT INTO audit.events (
                        idempotency_key, actor_type, actor_id, action, entity_type,
                        entity_id, event_time, availability_time, details
                    )
                    VALUES (
                        gen_random_uuid()::text, 'database_role', session_user,
                        'close_effective_interval', 'instrument_spec', OLD.id::text,
                        event_time, event_time,
                        jsonb_build_object(
                            'instrument_id', OLD.instrument_id,
                            'effective_end', NEW.effective_end
                        )
                    );
                    RETURN NEW;
                END IF;
                RAISE EXCEPTION 'instrument specifications are immutable except interval closure'
                    USING ERRCODE = '55000';
            END IF;
        END;
        $$;

        CREATE TRIGGER instrument_specs_effective_period
            BEFORE UPDATE OR DELETE ON market.instrument_specs
            FOR EACH ROW EXECUTE FUNCTION market.protect_instrument_spec_effective_period();

        CREATE FUNCTION market.protect_provider_mapping_effective_period()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        DECLARE
            event_time TIMESTAMPTZ := clock_timestamp();
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'provider mappings cannot be deleted'
                    USING ERRCODE = '55000';
            END IF;

            IF TG_OP = 'UPDATE' THEN
                IF OLD.valid_to IS NULL
                   AND NEW.valid_to IS NOT NULL
                   AND (to_jsonb(NEW) - 'valid_to') = (to_jsonb(OLD) - 'valid_to')
                THEN
                    INSERT INTO audit.events (
                        idempotency_key, actor_type, actor_id, action, entity_type,
                        entity_id, event_time, availability_time, details
                    )
                    VALUES (
                        gen_random_uuid()::text, 'database_role', session_user,
                        'close_effective_interval', 'instrument_provider_mapping',
                        OLD.id::text, event_time, event_time,
                        jsonb_build_object(
                            'source_id', OLD.source_id,
                            'provider_symbol', OLD.provider_symbol,
                            'instrument_id', OLD.instrument_id,
                            'valid_to', NEW.valid_to
                        )
                    );
                    RETURN NEW;
                END IF;
                RAISE EXCEPTION 'provider mappings are immutable except interval closure'
                    USING ERRCODE = '55000';
            END IF;
        END;
        $$;

        CREATE TRIGGER instrument_provider_mappings_effective_period
            BEFORE UPDATE OR DELETE ON market.instrument_provider_mappings
            FOR EACH ROW EXECUTE FUNCTION market.protect_provider_mapping_effective_period();

        CREATE FUNCTION market.protect_manifest_publication()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'dataset manifests cannot be deleted'
                    USING ERRCODE = '55000';
            END IF;

            IF OLD.status = 'available' THEN
                IF NEW.status = 'expired'
                   AND (to_jsonb(NEW) - 'status') = (to_jsonb(OLD) - 'status')
                THEN
                    RETURN NEW;
                END IF;
                RAISE EXCEPTION 'available dataset manifests are immutable'
                    USING ERRCODE = '55000';
            END IF;

            IF OLD.status IN ('rejected', 'expired') THEN
                RAISE EXCEPTION 'terminal dataset manifests are immutable'
                    USING ERRCODE = '55000';
            END IF;

            IF NEW.status IS DISTINCT FROM OLD.status
               AND NOT (
                    (OLD.status = 'staged' AND NEW.status IN ('verified', 'rejected'))
                    OR (OLD.status = 'verified' AND NEW.status IN ('available', 'rejected'))
               )
            THEN
                RAISE EXCEPTION 'invalid dataset manifest status transition: % to %',
                    OLD.status, NEW.status
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $$;

        CREATE TRIGGER dataset_manifests_publication_immutable
            BEFORE UPDATE OR DELETE ON market.dataset_manifests
            FOR EACH ROW EXECUTE FUNCTION market.protect_manifest_publication();

        CREATE FUNCTION market.require_unpublished_manifest()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        DECLARE
            parent_status TEXT;
        BEGIN
            SELECT status INTO parent_status
            FROM market.dataset_manifests
            WHERE id = NEW.manifest_id
            FOR SHARE;

            IF parent_status IS NULL OR parent_status NOT IN ('staged', 'verified') THEN
                RAISE EXCEPTION 'catalog entries require a staged or verified manifest'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $$;

        CREATE TRIGGER dataset_manifest_files_require_unpublished_parent
            BEFORE INSERT ON market.dataset_manifest_files
            FOR EACH ROW EXECUTE FUNCTION market.require_unpublished_manifest();

        CREATE TRIGGER dataset_coverage_require_unpublished_parent
            BEFORE INSERT ON market.dataset_coverage
            FOR EACH ROW EXECUTE FUNCTION market.require_unpublished_manifest();

        REVOKE UPDATE, DELETE ON market.data_quality_results FROM quantara_app;
        GRANT SELECT, INSERT ON market.data_quality_results TO quantara_app;

        REVOKE UPDATE, DELETE ON market.dataset_manifests FROM quantara_app;
        GRANT SELECT, INSERT ON market.dataset_manifests TO quantara_app;
        GRANT UPDATE (status, normalizer_version, configuration_version_id, coverage_summary)
            ON market.dataset_manifests TO quantara_app;

        REVOKE UPDATE, DELETE ON market.instrument_provider_mappings FROM quantara_app;
        GRANT UPDATE (valid_to) ON market.instrument_provider_mappings TO quantara_app;

        REVOKE UPDATE, DELETE ON market.trading_calendars FROM quantara_app;
        GRANT SELECT, INSERT ON market.trading_calendars TO quantara_app;
        REVOKE UPDATE, DELETE ON market.instrument_specs FROM quantara_app;
        GRANT SELECT, INSERT ON market.instrument_specs TO quantara_app;
        GRANT UPDATE (effective_end) ON market.instrument_specs TO quantara_app;
        GRANT SELECT, INSERT, UPDATE ON market.provider_license_terms TO quantara_app;
        REVOKE DELETE ON market.provider_license_terms FROM quantara_app;
        REVOKE UPDATE, DELETE ON market.ingestion_attempts FROM quantara_app;
        GRANT SELECT, INSERT ON market.ingestion_attempts TO quantara_app;
        REVOKE UPDATE, DELETE ON market.ingestion_checkpoints FROM quantara_app;
        GRANT SELECT, INSERT ON market.ingestion_checkpoints TO quantara_app;
        REVOKE UPDATE, DELETE ON market.dataset_manifest_files FROM quantara_app;
        GRANT SELECT, INSERT ON market.dataset_manifest_files TO quantara_app;
        REVOKE UPDATE, DELETE ON market.dataset_coverage FROM quantara_app;
        GRANT SELECT, INSERT ON market.dataset_coverage TO quantara_app;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TRIGGER IF EXISTS dataset_coverage_require_unpublished_parent
            ON market.dataset_coverage;
        DROP TRIGGER IF EXISTS dataset_manifest_files_require_unpublished_parent
            ON market.dataset_manifest_files;
        DROP TRIGGER IF EXISTS dataset_manifests_publication_immutable
            ON market.dataset_manifests;
        DROP TRIGGER IF EXISTS instrument_provider_mappings_effective_period
            ON market.instrument_provider_mappings;
        DROP TRIGGER IF EXISTS instrument_specs_effective_period
            ON market.instrument_specs;
        DROP TRIGGER IF EXISTS provider_license_terms_immutable_after_approval
            ON market.provider_license_terms;
        DROP TRIGGER IF EXISTS data_quality_results_immutable
            ON market.data_quality_results;
        DROP TRIGGER IF EXISTS dataset_coverage_immutable
            ON market.dataset_coverage;
        DROP TRIGGER IF EXISTS dataset_manifest_files_immutable
            ON market.dataset_manifest_files;
        DROP TRIGGER IF EXISTS ingestion_checkpoints_immutable
            ON market.ingestion_checkpoints;
        DROP TRIGGER IF EXISTS ingestion_attempts_immutable
            ON market.ingestion_attempts;
        DROP TRIGGER IF EXISTS trading_calendars_immutable
            ON market.trading_calendars;

        DROP FUNCTION IF EXISTS market.require_unpublished_manifest();
        DROP FUNCTION IF EXISTS market.protect_manifest_publication();
        DROP FUNCTION IF EXISTS market.protect_provider_mapping_effective_period();
        DROP FUNCTION IF EXISTS market.protect_instrument_spec_effective_period();
        DROP FUNCTION IF EXISTS market.protect_approved_license_terms();
        DROP FUNCTION IF EXISTS market.protect_trading_calendar();
        DROP FUNCTION IF EXISTS market.reject_catalog_mutation();

        ALTER TABLE market.instrument_provider_mappings
            DROP CONSTRAINT IF EXISTS ex_instrument_provider_mappings_effective_overlap;

        REVOKE UPDATE (valid_to) ON market.instrument_provider_mappings FROM quantara_app;
        GRANT UPDATE ON market.instrument_provider_mappings TO quantara_app;
        GRANT UPDATE ON market.dataset_manifests TO quantara_app;
        GRANT UPDATE ON market.data_quality_results TO quantara_app;

        DROP INDEX IF EXISTS market.ix_data_quality_severity_checked;
        DROP INDEX IF EXISTS market.ix_dataset_coverage_instrument_range;
        DROP INDEX IF EXISTS market.ix_dataset_manifest_files_instrument_coverage;
        DROP INDEX IF EXISTS market.ix_dataset_manifests_configuration_version;

        DROP TABLE IF EXISTS market.dataset_coverage;
        DROP TABLE IF EXISTS market.dataset_manifest_files;
        DROP TABLE IF EXISTS market.ingestion_checkpoints;
        DROP TABLE IF EXISTS market.ingestion_attempts;
        DROP TABLE IF EXISTS market.provider_license_terms;
        DROP TABLE IF EXISTS market.instrument_specs;
        DROP TABLE IF EXISTS market.trading_calendars;

        ALTER TABLE market.data_quality_results
            DROP CONSTRAINT ck_data_quality_affected_range,
            DROP CONSTRAINT ck_data_quality_counts,
            DROP CONSTRAINT ck_data_quality_severity,
            DROP COLUMN affected_range_end,
            DROP COLUMN affected_range_start,
            DROP COLUMN affected_count,
            DROP COLUMN evaluated_count,
            DROP COLUMN check_version,
            DROP COLUMN severity;

        ALTER TABLE market.dataset_manifests
            DROP CONSTRAINT ck_dataset_manifests_coverage_summary_object,
            DROP COLUMN coverage_summary,
            DROP COLUMN configuration_version_id,
            DROP COLUMN normalizer_version;
        """
    )
