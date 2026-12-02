"""Update enrolled_strategies account foreign key to reference account_profiles.

Revision ID: 0015_dual_track_strategy_enrollment
Revises: 0014_dual_track_accounts
Create Date: 2026-11-12 10:38:00
"""

from alembic import op

revision = "0015_dual_track_strategy_enrollment"
down_revision = "0014_dual_track_accounts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE trading.enrolled_strategies
            DROP CONSTRAINT IF EXISTS enrolled_strategies_account_id_fkey;

        ALTER TABLE trading.enrolled_strategies
            ADD CONSTRAINT enrolled_strategies_account_id_fkey
            FOREIGN KEY (account_id) REFERENCES trading.account_profiles(account_id)
            ON DELETE CASCADE;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE trading.enrolled_strategies
            DROP CONSTRAINT IF EXISTS enrolled_strategies_account_id_fkey;

        ALTER TABLE trading.enrolled_strategies
            ADD CONSTRAINT enrolled_strategies_account_id_fkey
            FOREIGN KEY (account_id) REFERENCES trading.paper_accounts(account_id)
            ON DELETE CASCADE;
        """
    )
