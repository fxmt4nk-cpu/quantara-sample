"""Track journal ingestion time for execution report completeness."""

from alembic import op

revision = "0010_execution_recorded_at"
down_revision = "0009_alpha_factory_lineage_and_evidence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE trading.executions ADD COLUMN recorded_at TIMESTAMPTZ;
        CREATE INDEX ix_executions_recorded_at
            ON trading.executions (recorded_at) WHERE recorded_at IS NOT NULL;
        CREATE INDEX ix_executions_legacy_filled_at
            ON trading.executions (filled_at) WHERE recorded_at IS NULL;
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (
                SELECT 1 FROM trading.executions WHERE recorded_at IS NOT NULL
            ) THEN
                RAISE EXCEPTION
                    'Cannot downgrade while execution ingestion timestamps are in use';
            END IF;
        END $$;
        DROP INDEX trading.ix_executions_recorded_at;
        DROP INDEX trading.ix_executions_legacy_filled_at;
        ALTER TABLE trading.executions DROP COLUMN recorded_at;
    """)
