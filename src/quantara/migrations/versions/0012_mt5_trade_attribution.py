"""Persist MT5 entry context and broker-reported exit reasons."""

from alembic import op

revision = "0012_mt5_trade_attribution"
down_revision = "0011_order_decision_reason"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE trading.mt5_order_context (
            broker_account VARCHAR(128) NOT NULL,
            broker_order_id BIGINT NOT NULL,
            client_order_id VARCHAR(64) NOT NULL,
            strategy_id VARCHAR(128) NOT NULL,
            symbol VARCHAR(32) NOT NULL,
            side VARCHAR(8) NOT NULL,
            decision_reason TEXT,
            recorded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (broker_account, broker_order_id)
        );
        CREATE TRIGGER trg_no_mutate_mt5_order_context
            BEFORE UPDATE OR DELETE ON trading.mt5_order_context
            FOR EACH ROW EXECUTE FUNCTION trading.prevent_mutation();
        ALTER TABLE trading.executions
            ADD COLUMN broker_order_id BIGINT,
            ADD COLUMN entry_broker_order_id BIGINT,
            ADD COLUMN broker_exit_reason SMALLINT,
            ADD COLUMN broker_comment TEXT;
        CREATE INDEX ix_mt5_execution_entry_context
            ON trading.executions (broker_account, entry_broker_order_id)
            WHERE entry_broker_order_id IS NOT NULL;
        GRANT SELECT, INSERT ON trading.mt5_order_context TO quantara_trade;
        GRANT SELECT ON trading.mt5_order_context TO quantara_app;
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (
                SELECT 1 FROM trading.mt5_order_context
            ) OR EXISTS (
                SELECT 1 FROM trading.executions
                WHERE entry_broker_order_id IS NOT NULL
                   OR broker_order_id IS NOT NULL
                   OR broker_exit_reason IS NOT NULL
                   OR broker_comment IS NOT NULL
            ) THEN
                RAISE EXCEPTION
                    'Cannot downgrade while MT5 attribution data is in use';
            END IF;
        END $$;
        DROP INDEX trading.ix_mt5_execution_entry_context;
        ALTER TABLE trading.executions
            DROP COLUMN broker_order_id,
            DROP COLUMN entry_broker_order_id,
            DROP COLUMN broker_exit_reason,
            DROP COLUMN broker_comment;
        DROP TABLE trading.mt5_order_context;
    """)
