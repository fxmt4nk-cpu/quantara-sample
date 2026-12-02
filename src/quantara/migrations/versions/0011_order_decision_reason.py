"""Persist strategy setup reasons alongside submitted orders."""

from alembic import op

revision = "0011_order_decision_reason"
down_revision = "0010_execution_recorded_at"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE trading.active_orders ADD COLUMN decision_reason TEXT")


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (
                SELECT 1 FROM trading.active_orders WHERE decision_reason IS NOT NULL
            ) THEN
                RAISE EXCEPTION
                    'Cannot downgrade while order decision reasons are in use';
            END IF;
        END $$;
        ALTER TABLE trading.active_orders DROP COLUMN decision_reason;
    """)
