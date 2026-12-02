"""Phase 6 trading schema, role isolation, causal journaling and append-only triggers."""

from alembic import op

revision = "0007_phase_6_trading_schema"
down_revision = "0006_phase_5_registry_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        -- 1. Create trading schema owned by quantara_owner
        CREATE SCHEMA IF NOT EXISTS trading AUTHORIZATION quantara_owner;

        -- 2. Create role quantara_trade if not exists
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'quantara_trade') THEN
                CREATE ROLE quantara_trade
                    WITH LOGIN PASSWORD 'trade_only_dev_pwd_rotate_in_prod';
            END IF;
        END
        $$;

        GRANT CONNECT ON DATABASE quantara_dev, quantara_test TO quantara_trade;

        -- 3. Create tables in trading schema
        CREATE TABLE trading.paper_accounts (
            account_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            account_name VARCHAR(64) NOT NULL UNIQUE,
            account_type VARCHAR(16) NOT NULL DEFAULT 'PAPER',
            cash_balance NUMERIC(38, 18) NOT NULL,
            currency VARCHAR(16) NOT NULL DEFAULT 'USD',
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT chk_paper_account_type CHECK (account_type = 'PAPER')
        );

        CREATE TABLE trading.enrolled_strategies (
            enrollment_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            strategy_id VARCHAR(64) NOT NULL REFERENCES registry.promoted_strategies(strategy_id),
            account_id UUID NOT NULL REFERENCES trading.paper_accounts(account_id),
            policy_config JSONB NOT NULL,
            enrolled_by VARCHAR(64) NOT NULL,
            enrolled_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            active BOOLEAN NOT NULL DEFAULT TRUE,
            CONSTRAINT uq_strat_account_enrollment UNIQUE (strategy_id, account_id)
        );

        CREATE TABLE trading.active_orders (
            order_id UUID PRIMARY KEY,
            idempotency_key VARCHAR(64) NOT NULL UNIQUE,
            client_order_id VARCHAR(64) NOT NULL UNIQUE,
            broker_order_id VARCHAR(64),
            strategy_id VARCHAR(64) NOT NULL,
            account_id UUID NOT NULL REFERENCES trading.paper_accounts(account_id),
            instrument_id UUID NOT NULL,
            side VARCHAR(8) NOT NULL,
            order_type VARCHAR(16) NOT NULL,
            quantity NUMERIC(38, 18) NOT NULL,
            limit_price NUMERIC(38, 18),
            current_state VARCHAR(32) NOT NULL,
            filled_quantity NUMERIC(38, 18) NOT NULL DEFAULT 0,
            avg_fill_price NUMERIC(38, 18),
            total_fees NUMERIC(38, 18) NOT NULL DEFAULT 0,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE trading.order_events (
            event_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            order_id UUID NOT NULL REFERENCES trading.active_orders(order_id),
            from_state VARCHAR(32) NOT NULL,
            to_state VARCHAR(32) NOT NULL,
            reason VARCHAR(128) NOT NULL,
            event_timestamp TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE trading.paper_positions (
            position_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            account_id UUID NOT NULL REFERENCES trading.paper_accounts(account_id),
            instrument_id UUID NOT NULL,
            symbol VARCHAR(32) NOT NULL,
            quantity NUMERIC(38, 18) NOT NULL DEFAULT 0,
            entry_price NUMERIC(38, 18) NOT NULL DEFAULT 0,
            current_price NUMERIC(38, 18) NOT NULL DEFAULT 0,
            unrealized_pnl NUMERIC(38, 18) NOT NULL DEFAULT 0,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_account_instrument_pos UNIQUE (account_id, instrument_id)
        );

        CREATE TABLE trading.executions (
            fill_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            order_id UUID NOT NULL REFERENCES trading.active_orders(order_id),
            client_order_id VARCHAR(64) NOT NULL,
            broker_fill_id VARCHAR(64) NOT NULL,
            market_state_id VARCHAR(64) NOT NULL,
            feature_context_version VARCHAR(32) NOT NULL,
            intent_id UUID NOT NULL,
            risk_evaluation_id UUID NOT NULL,
            reconciliation_id UUID,
            fill_price NUMERIC(38, 18) NOT NULL,
            fill_quantity NUMERIC(38, 18) NOT NULL,
            fee NUMERIC(38, 18) NOT NULL DEFAULT 0,
            fee_currency VARCHAR(16) NOT NULL DEFAULT 'USD',
            filled_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE trading.reconciliation_events (
            reconciliation_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            order_id UUID REFERENCES trading.active_orders(order_id),
            client_order_id VARCHAR(64) NOT NULL,
            discrepancy_type VARCHAR(64) NOT NULL,
            resolved BOOLEAN NOT NULL DEFAULT FALSE,
            resolution_notes TEXT,
            reconciled_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        -- 4. Immutability Triggers (Append-Only Enforcement)
        CREATE OR REPLACE FUNCTION trading.prevent_mutation()
        RETURNS TRIGGER AS $$
        BEGIN
            RAISE EXCEPTION
                'Table % is strictly append-only. UPDATE and DELETE are prohibited.', TG_TABLE_NAME;
        END;
        $$ LANGUAGE plpgsql;

        CREATE TRIGGER trg_no_mutate_order_events
        BEFORE UPDATE OR DELETE ON trading.order_events
        FOR EACH ROW EXECUTE FUNCTION trading.prevent_mutation();

        CREATE TRIGGER trg_no_mutate_executions
        BEFORE UPDATE OR DELETE ON trading.executions
        FOR EACH ROW EXECUTE FUNCTION trading.prevent_mutation();

        CREATE TRIGGER trg_no_mutate_reconciliation
        BEFORE UPDATE OR DELETE ON trading.reconciliation_events
        FOR EACH ROW EXECUTE FUNCTION trading.prevent_mutation();

        -- 5. Role isolation & permissions (ADR-23)
        -- quantara_trade: Write access to trading schema
        GRANT USAGE ON SCHEMA trading TO quantara_trade;
        GRANT SELECT, INSERT, UPDATE ON trading.paper_accounts TO quantara_trade;
        GRANT SELECT, INSERT, UPDATE ON trading.enrolled_strategies TO quantara_trade;
        GRANT SELECT, INSERT, UPDATE ON trading.active_orders TO quantara_trade;
        GRANT SELECT, INSERT, UPDATE ON trading.paper_positions TO quantara_trade;
        GRANT SELECT, INSERT ON trading.order_events TO quantara_trade;
        GRANT SELECT, INSERT ON trading.executions TO quantara_trade;
        GRANT SELECT, INSERT ON trading.reconciliation_events TO quantara_trade;

        -- quantara_trade: Read-only access to registry promoted strategies and transitions
        GRANT USAGE ON SCHEMA registry TO quantara_trade;
        GRANT SELECT ON registry.promoted_strategies TO quantara_trade;
        GRANT SELECT ON registry.strategy_state_transitions TO quantara_trade;

        -- quantara_trade: Read-only access to market catalog
        GRANT USAGE ON SCHEMA market TO quantara_trade;
        GRANT SELECT ON ALL TABLES IN SCHEMA market TO quantara_trade;

        -- quantara_trade: ZERO access to experiments schema
        REVOKE ALL ON SCHEMA experiments FROM quantara_trade;

        -- quantara_lab and quantara_judge: ZERO access to trading schema
        REVOKE ALL ON SCHEMA trading FROM quantara_lab, quantara_judge;

        -- quantara_app: Read-only reporting access on trading schema
        GRANT USAGE ON SCHEMA trading TO quantara_app;
        GRANT SELECT ON ALL TABLES IN SCHEMA trading TO quantara_app;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA trading
            FROM quantara_app, quantara_trade, quantara_judge, quantara_lab;
        REVOKE ALL ON SCHEMA trading
            FROM quantara_app, quantara_trade, quantara_judge, quantara_lab;

        REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA registry FROM quantara_trade;
        REVOKE ALL ON SCHEMA registry FROM quantara_trade;

        REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA market FROM quantara_trade;
        REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA market FROM quantara_trade;
        REVOKE ALL ON SCHEMA market FROM quantara_trade;

        DROP TRIGGER IF EXISTS trg_no_mutate_reconciliation ON trading.reconciliation_events;
        DROP TRIGGER IF EXISTS trg_no_mutate_executions ON trading.executions;
        DROP TRIGGER IF EXISTS trg_no_mutate_order_events ON trading.order_events;
        DROP FUNCTION IF EXISTS trading.prevent_mutation();

        DROP TABLE IF EXISTS trading.reconciliation_events;
        DROP TABLE IF EXISTS trading.executions;
        DROP TABLE IF EXISTS trading.paper_positions;
        DROP TABLE IF EXISTS trading.order_events;
        DROP TABLE IF EXISTS trading.active_orders;
        DROP TABLE IF EXISTS trading.enrolled_strategies;
        DROP TABLE IF EXISTS trading.paper_accounts;

        DROP SCHEMA IF EXISTS trading CASCADE;

        DO $$
        BEGIN
            EXECUTE format('REVOKE CONNECT ON DATABASE %I FROM quantara_trade', current_database());
            DROP ROLE IF EXISTS quantara_trade;
        EXCEPTION WHEN dependent_objects_still_exist THEN
            NULL;
        END $$;
        """
    )
