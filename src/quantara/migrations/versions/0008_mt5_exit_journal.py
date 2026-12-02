"""Broker-observed MT5 exits and restart-safe position checkpoints."""

from alembic import op

revision = "0008_mt5_exit_journal"
down_revision = "0007_phase_6_trading_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE trading.executions
            ADD COLUMN broker_account VARCHAR(128),
            ADD COLUMN broker_position_id BIGINT,
            ADD COLUMN execution_kind VARCHAR(16),
            ADD COLUMN gross_pnl NUMERIC(38,18),
            ADD COLUMN swap NUMERIC(38,18),
            ADD COLUMN realized_pnl NUMERIC(38,18),
            ALTER COLUMN order_id DROP NOT NULL,
            ALTER COLUMN market_state_id DROP NOT NULL,
            ALTER COLUMN feature_context_version DROP NOT NULL,
            ALTER COLUMN intent_id DROP NOT NULL,
            ALTER COLUMN risk_evaluation_id DROP NOT NULL;
        ALTER TABLE trading.executions ADD CONSTRAINT executions_causality CHECK (
            (execution_kind IS NOT DISTINCT FROM 'MT5_EXIT' AND broker_account IS NOT NULL
                AND broker_position_id IS NOT NULL AND realized_pnl IS NOT NULL)
            OR (order_id IS NOT NULL AND market_state_id IS NOT NULL
                AND feature_context_version IS NOT NULL AND intent_id IS NOT NULL
                AND risk_evaluation_id IS NOT NULL)
        );
        CREATE UNIQUE INDEX uq_mt5_exit_deal ON trading.executions
            (broker_account, broker_fill_id) WHERE execution_kind = 'MT5_EXIT';
        CREATE TABLE trading.mt5_position_checkpoints (
            broker_account VARCHAR(128) NOT NULL,
            position_id BIGINT NOT NULL,
            snapshot JSONB NOT NULL,
            PRIMARY KEY (broker_account, position_id)
        );
        GRANT SELECT, INSERT, UPDATE, DELETE ON trading.mt5_position_checkpoints
            TO quantara_trade;
        GRANT SELECT ON trading.mt5_position_checkpoints TO quantara_app;
    """)


def downgrade() -> None:
    # Append-only exits cannot be discarded to make the old NOT NULL schema fit.
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM trading.executions WHERE execution_kind = 'MT5_EXIT') THEN
                RAISE EXCEPTION 'Cannot downgrade while MT5 exit journal contains records';
            END IF;
        END $$;
        DROP TABLE trading.mt5_position_checkpoints;
        DROP INDEX trading.uq_mt5_exit_deal;
        ALTER TABLE trading.executions DROP CONSTRAINT executions_causality,
            DROP COLUMN broker_account, DROP COLUMN broker_position_id,
            DROP COLUMN execution_kind, DROP COLUMN gross_pnl, DROP COLUMN swap,
            DROP COLUMN realized_pnl,
            ALTER COLUMN order_id SET NOT NULL,
            ALTER COLUMN market_state_id SET NOT NULL,
            ALTER COLUMN feature_context_version SET NOT NULL,
            ALTER COLUMN intent_id SET NOT NULL,
            ALTER COLUMN risk_evaluation_id SET NOT NULL;
    """)
