"""Add data_mode, decision_bar_close_at, and broker_tick_at to trading.executions.

Revision ID: 0020_execution_data_mode_and_freshness
Revises: 0019_account_purpose_and_strict_origin
Create Date: 2026-11-21 07:30:00
"""

from alembic import op

revision = "0020_execution_data_mode_and_freshness"
down_revision = "0019_account_purpose_and_strict_origin"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        -- 1. Add data_mode with default HISTORICAL_REPLAY
        ALTER TABLE trading.executions
            ADD COLUMN IF NOT EXISTS data_mode VARCHAR(32) NOT NULL DEFAULT 'HISTORICAL_REPLAY';

        -- 2. Add constraint on data_mode
        ALTER TABLE trading.executions
            DROP CONSTRAINT IF EXISTS chk_execution_data_mode;

        ALTER TABLE trading.executions
            ADD CONSTRAINT chk_execution_data_mode
            CHECK (data_mode IN ('LIVE_FEED', 'HISTORICAL_REPLAY', 'UNKNOWN'));

        -- 3. Add freshness tracking columns
        ALTER TABLE trading.executions
            ADD COLUMN IF NOT EXISTS decision_bar_close_at TIMESTAMP WITH TIME ZONE NULL;

        ALTER TABLE trading.executions
            ADD COLUMN IF NOT EXISTS broker_tick_at TIMESTAMP WITH TIME ZONE NULL;

        -- 4. Create index for fast filtering
        CREATE INDEX IF NOT EXISTS ix_executions_data_mode ON trading.executions(data_mode);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS trading.ix_executions_data_mode;

        ALTER TABLE trading.executions
            DROP CONSTRAINT IF EXISTS chk_execution_data_mode;

        ALTER TABLE trading.executions
            DROP COLUMN IF EXISTS broker_tick_at;

        ALTER TABLE trading.executions
            DROP COLUMN IF EXISTS decision_bar_close_at;

        ALTER TABLE trading.executions
            DROP COLUMN IF EXISTS data_mode;
        """
    )
