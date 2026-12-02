"""Add kb_version, is_trusted, requested_theme, executed_theme, and outcome_class to strategy_knowledge_base.

Revision ID: 0021_skb_integrity_and_trust_flags
Revises: 0020_execution_data_mode_and_freshness
Create Date: 2026-11-21 18:00:00
"""

from alembic import op

revision = "0021_skb_integrity_and_trust_flags"
down_revision = "0020_execution_data_mode_and_freshness"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        -- 1. Add integrity & trust columns to experiments.strategy_knowledge_base
        ALTER TABLE experiments.strategy_knowledge_base
            ADD COLUMN IF NOT EXISTS kb_version VARCHAR(16) NOT NULL DEFAULT 'v1',
            ADD COLUMN IF NOT EXISTS is_trusted BOOLEAN NOT NULL DEFAULT TRUE,
            ADD COLUMN IF NOT EXISTS requested_theme VARCHAR(64) NULL,
            ADD COLUMN IF NOT EXISTS executed_theme VARCHAR(64) NULL,
            ADD COLUMN IF NOT EXISTS outcome_class VARCHAR(64) NULL;

        -- 2. Create indexes for fast filtering of trusted entries and themes
        CREATE INDEX IF NOT EXISTS idx_skb_trusted ON experiments.strategy_knowledge_base(is_trusted);
        CREATE INDEX IF NOT EXISTS idx_skb_version ON experiments.strategy_knowledge_base(kb_version);
        CREATE INDEX IF NOT EXISTS idx_skb_outcome_class ON experiments.strategy_knowledge_base(outcome_class);

        -- 3. Backfill trust flags: Mark historical mislabeled trials as untrusted
        -- Zero-trade runs were mislabeled as WFO decay failures
        UPDATE experiments.strategy_knowledge_base
        SET is_trusted = FALSE,
            outcome_class = 'ZERO_SIGNALS'
        WHERE (validation_metrics->>'total_trades')::int = 0
          AND outcome_class IS NULL;

        -- PEAD_NEWS_DRIFT runs were mismapped to LONDON_SWEEP in FX/Crypto
        UPDATE experiments.strategy_knowledge_base
        SET is_trusted = FALSE,
            requested_theme = 'PEAD_NEWS_DRIFT',
            executed_theme = 'LONDON_SWEEP'
        WHERE regime_type = 'PEAD_NEWS_DRIFT'
          AND requested_theme IS NULL;

        -- Mark remaining legacy trials with executed_theme = regime_type and outcome_class
        UPDATE experiments.strategy_knowledge_base
        SET executed_theme = regime_type
        WHERE executed_theme IS NULL;

        UPDATE experiments.strategy_knowledge_base
        SET requested_theme = regime_type
        WHERE requested_theme IS NULL;

        UPDATE experiments.strategy_knowledge_base
        SET outcome_class = 'PROMOTED'
        WHERE gate_verdict LIKE '%PROMOTED%' AND outcome_class IS NULL;

        UPDATE experiments.strategy_knowledge_base
        SET outcome_class = 'WFO_DECAY'
        WHERE gate_verdict LIKE '%FAILED%' AND outcome_class IS NULL;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS experiments.idx_skb_outcome_class;
        DROP INDEX IF EXISTS experiments.idx_skb_version;
        DROP INDEX IF EXISTS experiments.idx_skb_trusted;

        ALTER TABLE experiments.strategy_knowledge_base
            DROP COLUMN IF EXISTS outcome_class,
            DROP COLUMN IF EXISTS executed_theme,
            DROP COLUMN IF EXISTS requested_theme,
            DROP COLUMN IF EXISTS is_trusted,
            DROP COLUMN IF EXISTS kb_version;
        """
    )
