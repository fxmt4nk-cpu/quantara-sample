"""Alpha Factory worker durability with holdout isolation and correct role grants."""

from alembic import op

revision = "0013_alpha_factory_worker_durability"
down_revision = "0012_mt5_trade_attribution"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        -- 1. Create factory schema for Alpha Factory worker persistence
        CREATE SCHEMA IF NOT EXISTS factory AUTHORIZATION quantara_owner;

        -- 2. Create NOLOGIN service role (no direct authentication)
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'quantara_worker') THEN
                CREATE ROLE quantara_worker NOLOGIN;
            END IF;
        END
        $$;

        GRANT USAGE ON SCHEMA factory TO quantara_worker, quantara_app;

        -- 3. Research jobs table with holdout metadata (not holdout candles themselves)
        CREATE TABLE factory.research_jobs (
            job_id UUID PRIMARY KEY,
            idempotency_key VARCHAR(128) NOT NULL UNIQUE,
            
            -- Job metadata
            status VARCHAR(16) NOT NULL,
            worker_id VARCHAR(64),
            lease_token UUID,
            lease_expires_at TIMESTAMPTZ,
            heartbeat_at TIMESTAMPTZ,
            retry_count INTEGER NOT NULL DEFAULT 0,
            max_retries INTEGER NOT NULL DEFAULT 3,
            error_message TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            completed_at TIMESTAMPTZ,
            
            -- Cycle input state (JSONB for deterministic serialization)
            scope_manifest JSONB NOT NULL,
            hypothesis_manifest JSONB NOT NULL,
            config_manifest JSONB NOT NULL,
            instrument_spec JSONB NOT NULL,
            train_val_candles JSONB NOT NULL,
            
            -- Holdout isolation: metadata only, NOT candles (ADR-15)
            holdout_metadata JSONB NOT NULL,
            
            search_space JSONB,
            
            -- Result reference
            result_cycle_id UUID,
            
            CONSTRAINT chk_job_status CHECK (
                status IN ('PENDING', 'ACQUIRED', 'RUNNING', 'COMPLETED', 'FAILED', 'CANCELLED')
            ),
            CONSTRAINT chk_lease_expiry CHECK (
                (lease_token IS NULL AND lease_expires_at IS NULL) OR
                (lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)
            ),
            CONSTRAINT chk_retry_count CHECK (retry_count >= 0 AND retry_count <= max_retries)
        );

        CREATE INDEX ix_factory_jobs_status_pending ON factory.research_jobs (status)
            WHERE status = 'PENDING';
        CREATE INDEX ix_factory_jobs_lease_expiry ON factory.research_jobs (lease_expires_at)
            WHERE lease_expires_at IS NOT NULL;
        CREATE INDEX ix_factory_jobs_idempotency ON factory.research_jobs (idempotency_key);
        CREATE INDEX ix_factory_jobs_created_at ON factory.research_jobs (created_at DESC);

        -- 4. Cycle results table for recoverable summary metadata
        CREATE TABLE factory.cycle_results (
            cycle_id UUID PRIMARY KEY,
            job_id UUID NOT NULL REFERENCES factory.research_jobs(job_id),
            
            -- Versioned summary contract; not a serialized FactoryCycleOutput
            output_manifest JSONB NOT NULL,
            
            -- Extracted metrics for query optimization
            strategy_id VARCHAR(128) NOT NULL,
            hypothesis_id UUID NOT NULL,
            mean_test_sharpe NUMERIC(10, 4),
            holdout_sharpe NUMERIC(10, 4),
            final_state VARCHAR(32) NOT NULL,
            
            stored_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE INDEX ix_factory_cycle_results_job_id ON factory.cycle_results (job_id);
        CREATE INDEX ix_factory_cycle_results_strategy_id ON factory.cycle_results (strategy_id);
        CREATE INDEX ix_factory_cycle_results_final_state ON factory.cycle_results (final_state);

        -- 5. Inputs are immutable after submission; only lifecycle columns change.
        REVOKE ALL ON TABLE factory.research_jobs FROM quantara_app, quantara_worker;
        REVOKE ALL ON TABLE factory.cycle_results FROM quantara_app, quantara_worker;
        GRANT SELECT, INSERT ON factory.research_jobs TO quantara_app;
        GRANT SELECT ON factory.research_jobs TO quantara_worker;
        GRANT UPDATE (
            status, worker_id, lease_token, lease_expires_at, heartbeat_at,
            retry_count, error_message, result_cycle_id, completed_at
        ) ON factory.research_jobs TO quantara_app, quantara_worker;

        -- Managers store results once and read only fields used for recovery metadata.
        GRANT INSERT ON factory.cycle_results TO quantara_app, quantara_worker;
        GRANT SELECT (
            cycle_id, output_manifest, strategy_id, mean_test_sharpe,
            holdout_sharpe, final_state, stored_at
        ) ON factory.cycle_results TO quantara_app, quantara_worker;

        COMMENT ON TABLE factory.research_jobs IS
            'Durable job queue for Alpha Factory worker with transactional lease semantics and holdout isolation';
        COMMENT ON COLUMN factory.research_jobs.idempotency_key IS
            'Enforces exactly-once job submission across worker restarts';
        COMMENT ON COLUMN factory.research_jobs.holdout_metadata IS
            'Holdout candle count and partition epoch; candles retrieved from JUDGE enclave only (ADR-15)';
        COMMENT ON COLUMN factory.research_jobs.status IS
            'Job lifecycle state; only status/lease columns updated by worker, inputs immutable after INSERT';
        
        COMMENT ON TABLE factory.cycle_results IS
            'Durable summary metadata for cycle recovery after worker/manager restart';
        COMMENT ON COLUMN factory.cycle_results.output_manifest IS
            'factory-cycle-summary/v1; metadata only, cannot reconstruct FactoryCycleOutput';
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$ BEGIN
            IF EXISTS (
                SELECT 1 FROM factory.research_jobs
                WHERE status IN ('ACQUIRED', 'RUNNING')
            ) THEN
                RAISE EXCEPTION
                    'Cannot downgrade while active jobs are in flight';
            END IF;
        END $$;

        DROP TABLE factory.cycle_results;
        DROP TABLE factory.research_jobs;
        DROP SCHEMA factory;
        """
    )
