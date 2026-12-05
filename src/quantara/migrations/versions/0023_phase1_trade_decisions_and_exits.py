"""Add append-only trading.trade_decisions and exit_reason_code/detail on trading.executions.

Revision ID: 0023_phase1_trade_decisions_and_exits
Revises: 0022_phase0_pnl_truth_and_grading
Create Date: 2026-12-04 12:55:00
"""

from alembic import op

revision = "0023_phase1_trade_decisions_and_exits"
down_revision = "0022_phase0_pnl_truth_and_grading"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS trading.trade_decisions (
            decision_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            client_order_id VARCHAR(64) NOT NULL UNIQUE,
            order_id UUID NULL,
            strategy_id VARCHAR(128) NOT NULL,
            account_id UUID NOT NULL,
            symbol VARCHAR(32) NOT NULL,
            side VARCHAR(16) NOT NULL,
            decision_bar_close_at TIMESTAMPTZ NOT NULL,
            data_mode VARCHAR(32) NOT NULL,
            decision_reason TEXT NOT NULL,
            canonical_json JSONB NOT NULL,
            decision_sha256 VARCHAR(64) NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        DROP TRIGGER IF EXISTS trg_trade_decisions_immutable ON trading.trade_decisions;
        CREATE TRIGGER trg_trade_decisions_immutable
            BEFORE UPDATE OR DELETE ON trading.trade_decisions
            FOR EACH ROW EXECUTE FUNCTION trading.prevent_mutation();

        CREATE INDEX IF NOT EXISTS idx_trade_decisions_strategy
            ON trading.trade_decisions (strategy_id, decision_bar_close_at);

        ALTER TABLE trading.executions
            ADD COLUMN IF NOT EXISTS exit_reason_code VARCHAR(32) NULL,
            ADD COLUMN IF NOT EXISTS exit_reason_detail TEXT NULL;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE trading.executions
            DROP COLUMN IF EXISTS exit_reason_detail,
            DROP COLUMN IF EXISTS exit_reason_code;
        DROP INDEX IF EXISTS trading.idx_trade_decisions_strategy;
        DROP TRIGGER IF EXISTS trg_trade_decisions_immutable ON trading.trade_decisions;
        DROP TABLE IF EXISTS trading.trade_decisions;
        """
    )
