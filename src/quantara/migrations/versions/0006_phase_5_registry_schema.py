"""Phase 5 registry schema, holdout tickets, transitions, and append-only triggers."""

from alembic import op

revision = "0006_phase_5_registry_schema"
down_revision = "0005_phase_4_research_isolation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        -- 1. Create registry schema owned by quantara_owner
        CREATE SCHEMA IF NOT EXISTS registry AUTHORIZATION quantara_owner;

        -- 2. Create roles: quantara_judge and quantara_lab if not exist
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'quantara_judge') THEN
                CREATE ROLE quantara_judge
                    WITH LOGIN PASSWORD 'judge_only_dev_pwd_rotate_in_prod';
            END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'quantara_lab') THEN
                CREATE ROLE quantara_lab
                    WITH LOGIN PASSWORD 'lab_only_dev_pwd_rotate_in_prod';
            END IF;
        END
        $$;

        GRANT CONNECT ON DATABASE quantara_dev, quantara_test TO quantara_judge, quantara_lab;

        -- 3. Create tables in registry schema
        CREATE TABLE registry.holdout_tickets (
            ticket_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            partition_epoch VARCHAR(32) NOT NULL,
            hypothesis_lineage_id UUID NOT NULL,
            strategy_id VARCHAR(64) NOT NULL,
            plan_hash VARCHAR(64) NOT NULL,
            ticket_token_hash VARCHAR(64) NOT NULL UNIQUE,
            state VARCHAR(16) NOT NULL DEFAULT 'ISSUED',
            issued_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            consumed_at TIMESTAMPTZ,
            CONSTRAINT uq_lineage_epoch_ticket UNIQUE (partition_epoch, hypothesis_lineage_id),
            CHECK (state IN ('ISSUED', 'CONSUMED', 'REVOKED'))
        );

        CREATE TABLE registry.strategy_state_transitions (
            transition_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            strategy_id VARCHAR(64) NOT NULL,
            from_state VARCHAR(32) NOT NULL,
            to_state VARCHAR(32) NOT NULL,
            policy_version VARCHAR(32) NOT NULL,
            evidence_packet_hash VARCHAR(64) NOT NULL,
            reason_code VARCHAR(64) NOT NULL,
            actor VARCHAR(64) NOT NULL,
            transitioned_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE registry.sealed_holdouts (
            holdout_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            ticket_id UUID NOT NULL REFERENCES registry.holdout_tickets(ticket_id),
            partition_epoch VARCHAR(32) NOT NULL,
            hypothesis_lineage_id UUID NOT NULL,
            strategy_id VARCHAR(64) NOT NULL,
            evaluated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            metrics_payload BYTEA NOT NULL,
            passed BOOLEAN NOT NULL,
            CONSTRAINT uq_lineage_holdout_eval UNIQUE (partition_epoch, hypothesis_lineage_id)
        );

        CREATE TABLE registry.promoted_strategies (
            strategy_id VARCHAR(64) PRIMARY KEY,
            structure_hash VARCHAR(64) NOT NULL,
            spec_json JSONB NOT NULL,
            promoted_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            promoted_by VARCHAR(64) NOT NULL,
            validation_scope JSONB NOT NULL
        );

        -- 4. Immutability Triggers (Append-Only Enforcement)
        CREATE OR REPLACE FUNCTION registry.prevent_mutation()
        RETURNS TRIGGER AS $$
        BEGIN
            RAISE EXCEPTION
                'Table % is strictly append-only. UPDATE and DELETE are prohibited.', TG_TABLE_NAME;
        END;
        $$ LANGUAGE plpgsql;

        CREATE TRIGGER trg_no_mutate_transitions
        BEFORE UPDATE OR DELETE ON registry.strategy_state_transitions
        FOR EACH ROW EXECUTE FUNCTION registry.prevent_mutation();

        CREATE TRIGGER trg_no_mutate_holdouts
        BEFORE UPDATE OR DELETE ON registry.sealed_holdouts
        FOR EACH ROW EXECUTE FUNCTION registry.prevent_mutation();

        -- 5. Role isolation & permissions
        -- Judge can read/write registry schema
        GRANT USAGE ON SCHEMA registry TO quantara_judge;
        GRANT SELECT, INSERT, UPDATE ON registry.holdout_tickets TO quantara_judge;
        GRANT SELECT, INSERT ON registry.strategy_state_transitions TO quantara_judge;
        GRANT SELECT, INSERT ON registry.sealed_holdouts TO quantara_judge;
        GRANT SELECT, INSERT ON registry.promoted_strategies TO quantara_judge;

        -- Judge can read experiments
        GRANT USAGE ON SCHEMA experiments TO quantara_judge;
        GRANT SELECT ON ALL TABLES IN SCHEMA experiments TO quantara_judge;

        -- quantara_lab has ZERO access to registry schema
        REVOKE ALL ON SCHEMA registry FROM quantara_lab, quantara_research;

        -- quantara_lab can read/write experiments
        GRANT USAGE ON SCHEMA experiments TO quantara_lab;
        GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA experiments TO quantara_lab;

        -- quantara_app can view promoted strategies and transitions
        GRANT USAGE ON SCHEMA registry TO quantara_app;
        GRANT SELECT ON registry.promoted_strategies TO quantara_app;
        GRANT SELECT ON registry.strategy_state_transitions TO quantara_app;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA registry
            FROM quantara_app, quantara_judge, quantara_lab;
        REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA experiments
            FROM quantara_judge, quantara_lab;

        REVOKE ALL ON SCHEMA registry FROM quantara_app, quantara_judge, quantara_lab;
        REVOKE ALL ON SCHEMA experiments FROM quantara_judge, quantara_lab;

        DROP TRIGGER IF EXISTS trg_no_mutate_holdouts ON registry.sealed_holdouts;
        DROP TRIGGER IF EXISTS trg_no_mutate_transitions ON registry.strategy_state_transitions;
        DROP FUNCTION IF EXISTS registry.prevent_mutation();

        DROP TABLE IF EXISTS registry.promoted_strategies;
        DROP TABLE IF EXISTS registry.sealed_holdouts;
        DROP TABLE IF EXISTS registry.strategy_state_transitions;
        DROP TABLE IF EXISTS registry.holdout_tickets;

        DROP SCHEMA IF EXISTS registry CASCADE;

        DO $$
        BEGIN
            EXECUTE format('REVOKE CONNECT ON DATABASE %I FROM quantara_judge, quantara_lab', current_database());
            DROP ROLE IF EXISTS quantara_lab;
            DROP ROLE IF EXISTS quantara_judge;
        EXCEPTION WHEN dependent_objects_still_exist THEN
            NULL;
        END $$;
        """
    )
