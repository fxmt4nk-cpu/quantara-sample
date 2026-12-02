"""Alpha Factory hypothesis lineage, durable validation ledger, and sealed holdout authority (ADR-18, ADR-23).

Revision ID: 0009_alpha_factory_lineage_and_evidence
Revises: 0008_mt5_exit_journal
Create Date: 2026-10-25
"""

from alembic import op

revision = "0009_alpha_factory_lineage_and_evidence"
down_revision = "0008_mt5_exit_journal"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        -- 1. Ensure schemas exist
        CREATE SCHEMA IF NOT EXISTS experiments AUTHORIZATION quantara_owner;
        CREATE SCHEMA IF NOT EXISTS registry AUTHORIZATION quantara_owner;

        -- 2. Experiments: Hypothesis Lineage
        CREATE TABLE IF NOT EXISTS experiments.hypotheses_lineage (
            lineage_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            hypothesis_id UUID NOT NULL,
            title VARCHAR(256) NOT NULL,
            description TEXT,
            status VARCHAR(32) NOT NULL DEFAULT 'ACTIVE',
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT chk_lineage_status CHECK (status IN ('ACTIVE', 'EXHAUSTED', 'REJECTED', 'ARCHIVED'))
        );

        -- Lineage Hierarchy
        CREATE TABLE IF NOT EXISTS experiments.lineage_hierarchy (
            parent_lineage_id UUID NOT NULL REFERENCES experiments.hypotheses_lineage(lineage_id),
            child_lineage_id UUID NOT NULL REFERENCES experiments.hypotheses_lineage(lineage_id),
            relationship_type VARCHAR(32) NOT NULL DEFAULT 'BRANCH',
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (parent_lineage_id, child_lineage_id)
        );

        -- Validation Plans
        CREATE TABLE IF NOT EXISTS experiments.validation_plans (
            plan_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            hypothesis_lineage_id UUID NOT NULL REFERENCES experiments.hypotheses_lineage(lineage_id),
            hypothesis_id UUID NOT NULL,
            search_space_json JSONB NOT NULL,
            num_folds INT NOT NULL,
            purge_pct NUMERIC(10, 4) NOT NULL,
            embargo_pct NUMERIC(10, 4) NOT NULL,
            plan_hash VARCHAR(64) NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        -- Trial Ledger
        CREATE TABLE IF NOT EXISTS experiments.trial_ledger (
            run_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            hypothesis_lineage_id UUID NOT NULL REFERENCES experiments.hypotheses_lineage(lineage_id),
            strategy_id VARCHAR(64) NOT NULL,
            plan_id UUID REFERENCES experiments.validation_plans(plan_id),
            is_success BOOLEAN NOT NULL,
            sharpe_ratio NUMERIC(18, 6),
            metrics_json JSONB,
            completed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        -- 3. Registry: Evidence Packets
        CREATE TABLE IF NOT EXISTS registry.evidence_packets (
            evidence_hash VARCHAR(64) PRIMARY KEY,
            strategy_id VARCHAR(64) NOT NULL,
            structure_hash VARCHAR(64) NOT NULL,
            params_hash VARCHAR(64) NOT NULL,
            hypothesis_lineage_id UUID NOT NULL,
            plan_hash VARCHAR(64) NOT NULL,
            target_state VARCHAR(32) NOT NULL,
            packet_json JSONB NOT NULL,
            signer_key_id VARCHAR(64) NOT NULL,
            signature VARCHAR(128) NOT NULL,
            submitted_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        -- Holdout Epoch Metadata
        CREATE TABLE IF NOT EXISTS registry.holdout_epoch_metadata (
            epoch_id VARCHAR(32) PRIMARY KEY,
            start_time TIMESTAMPTZ NOT NULL,
            end_time TIMESTAMPTZ NOT NULL,
            candle_count INT NOT NULL,
            manifest_hash VARCHAR(64) NOT NULL,
            is_sealed BOOLEAN NOT NULL DEFAULT TRUE,
            sealed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        -- Holdout Access Log
        CREATE TABLE IF NOT EXISTS registry.holdout_access_log (
            log_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            epoch_id VARCHAR(32) NOT NULL,
            ticket_id UUID NOT NULL,
            hypothesis_lineage_id UUID NOT NULL,
            strategy_id VARCHAR(64) NOT NULL,
            actor VARCHAR(64) NOT NULL,
            access_kind VARCHAR(32) NOT NULL,
            ip_address VARCHAR(45),
            accessed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        -- Governance Approvals
        CREATE TABLE IF NOT EXISTS registry.governance_approvals (
            approval_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            strategy_id VARCHAR(64) NOT NULL,
            approval_type VARCHAR(32) NOT NULL,
            approved_by VARCHAR(64) NOT NULL,
            constraints_json JSONB,
            approved_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            expires_at TIMESTAMPTZ
        );

        -- 4. Immutability Triggers on Evidence and Audit Tables
        CREATE TRIGGER trg_no_mutate_evidence
        BEFORE UPDATE OR DELETE ON registry.evidence_packets
        FOR EACH ROW EXECUTE FUNCTION registry.prevent_mutation();

        CREATE TRIGGER trg_no_mutate_holdout_access
        BEFORE UPDATE OR DELETE ON registry.holdout_access_log
        FOR EACH ROW EXECUTE FUNCTION registry.prevent_mutation();

        CREATE TRIGGER trg_no_mutate_governance
        BEFORE UPDATE OR DELETE ON registry.governance_approvals
        FOR EACH ROW EXECUTE FUNCTION registry.prevent_mutation();

        -- 5. Role Grants & Isolation (External secret rotation, zero plaintext credentials)
        -- quantara_lab: automated research worker (writes to experiments.*, zero grants on registry or trading)
        GRANT USAGE ON SCHEMA experiments TO quantara_lab;
        GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA experiments TO quantara_lab;
        REVOKE ALL ON SCHEMA registry FROM quantara_lab;
        REVOKE ALL ON SCHEMA trading FROM quantara_lab;

        -- quantara_judge: validation authority (sole writer to registry.*, read-only on experiments.*)
        GRANT USAGE ON SCHEMA registry TO quantara_judge;
        GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA registry TO quantara_judge;
        GRANT USAGE ON SCHEMA experiments TO quantara_judge;
        GRANT SELECT ON ALL TABLES IN SCHEMA experiments TO quantara_judge;
        REVOKE ALL ON SCHEMA trading FROM quantara_judge;

        -- quantara_research: read-only on experiments
        GRANT USAGE ON SCHEMA experiments TO quantara_research;
        GRANT SELECT ON ALL TABLES IN SCHEMA experiments TO quantara_research;
        REVOKE ALL ON SCHEMA registry FROM quantara_research;
        REVOKE ALL ON SCHEMA trading FROM quantara_research;

        -- quantara_trade: paper/live execution only (read-only view on promoted strategies and approvals)
        GRANT USAGE ON SCHEMA registry TO quantara_trade;
        GRANT SELECT ON registry.promoted_strategies TO quantara_trade;
        GRANT SELECT ON registry.strategy_state_transitions TO quantara_trade;
        GRANT SELECT ON registry.governance_approvals TO quantara_trade;
        REVOKE ALL ON SCHEMA experiments FROM quantara_trade;

        -- quantara_app: read-only reporting
        GRANT USAGE ON SCHEMA registry TO quantara_app;
        GRANT SELECT ON registry.evidence_packets TO quantara_app;
        GRANT SELECT ON registry.governance_approvals TO quantara_app;
        GRANT SELECT ON registry.holdout_epoch_metadata TO quantara_app;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TRIGGER IF EXISTS trg_no_mutate_governance ON registry.governance_approvals;
        DROP TRIGGER IF EXISTS trg_no_mutate_holdout_access ON registry.holdout_access_log;
        DROP TRIGGER IF EXISTS trg_no_mutate_evidence ON registry.evidence_packets;

        DROP TABLE IF EXISTS registry.governance_approvals;
        DROP TABLE IF EXISTS registry.holdout_access_log;
        DROP TABLE IF EXISTS registry.holdout_epoch_metadata;
        DROP TABLE IF EXISTS registry.evidence_packets;

        DROP TABLE IF EXISTS experiments.trial_ledger;
        DROP TABLE IF EXISTS experiments.validation_plans;
        DROP TABLE IF EXISTS experiments.lineage_hierarchy;
        DROP TABLE IF EXISTS experiments.hypotheses_lineage;
        """
    )
