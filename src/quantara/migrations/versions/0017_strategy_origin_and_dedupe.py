"""Add strategy origin field to promoted_strategies and enrolled_strategies.

Revision ID: 0017_strategy_origin_and_dedupe
Revises: 0016_strategy_knowledge_base
Create Date: 2026-11-20 12:00:00
"""

from alembic import op

revision = "0017_strategy_origin_and_dedupe"
down_revision = "0016_strategy_knowledge_base"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE registry.promoted_strategies
            ADD COLUMN IF NOT EXISTS origin VARCHAR(32) NOT NULL DEFAULT 'production';

        ALTER TABLE trading.enrolled_strategies
            ADD COLUMN IF NOT EXISTS origin VARCHAR(32) NOT NULL DEFAULT 'production';

        UPDATE registry.promoted_strategies
        SET origin = CASE
            WHEN strategy_id ILIKE 'promoted_dogfood%' OR strategy_id ILIKE '%dogfood%' THEN 'dogfood'
            WHEN strategy_id ILIKE 'test_%' OR strategy_id ILIKE 'strat_%' OR strategy_id ILIKE 'vwap_strat%' OR strategy_id ILIKE 'mock_%' THEN 'test'
            ELSE 'production'
        END;

        UPDATE trading.enrolled_strategies
        SET origin = CASE
            WHEN strategy_id ILIKE 'promoted_dogfood%' OR strategy_id ILIKE '%dogfood%' THEN 'dogfood'
            WHEN strategy_id ILIKE 'test_%' OR strategy_id ILIKE 'strat_%' OR strategy_id ILIKE 'vwap_strat%' OR strategy_id ILIKE 'mock_%' THEN 'test'
            ELSE 'production'
        END;

        CREATE INDEX IF NOT EXISTS idx_promoted_strategies_origin ON registry.promoted_strategies(origin);
        CREATE INDEX IF NOT EXISTS idx_enrolled_strategies_origin ON trading.enrolled_strategies(origin);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS registry.idx_promoted_strategies_origin;
        DROP INDEX IF EXISTS trading.idx_enrolled_strategies_origin;

        ALTER TABLE registry.promoted_strategies
            DROP COLUMN IF EXISTS origin;

        ALTER TABLE trading.enrolled_strategies
            DROP COLUMN IF EXISTS origin;
        """
    )
