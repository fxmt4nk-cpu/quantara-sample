"""Create strategy knowledge base for Hermes AI autonomous learning.

Revision ID: 0016_strategy_knowledge_base
Revises: 0015_dual_track_strategy_enrollment
Create Date: 2026-11-12 14:10:00
"""

from alembic import op

revision = "0016_strategy_knowledge_base"
down_revision = "0015_dual_track_strategy_enrollment"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS experiments.strategy_knowledge_base (
            knowledge_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            strategy_id VARCHAR(128) NOT NULL,
            hypothesis_id UUID,
            symbol VARCHAR(32) NOT NULL,
            timeframe VARCHAR(16) NOT NULL DEFAULT 'M15',
            regime_type VARCHAR(64) NOT NULL,
            conditions_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            parameters_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            validation_metrics JSONB NOT NULL DEFAULT '{}'::jsonb,
            gate_verdict VARCHAR(64) NOT NULL,
            reason_codes JSONB NOT NULL DEFAULT '[]'::jsonb,
            ai_failure_analysis TEXT,
            ai_learned_rules JSONB NOT NULL DEFAULT '[]'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE INDEX IF NOT EXISTS idx_skb_symbol ON experiments.strategy_knowledge_base(symbol);
        CREATE INDEX IF NOT EXISTS idx_skb_regime ON experiments.strategy_knowledge_base(regime_type);
        CREATE INDEX IF NOT EXISTS idx_skb_verdict ON experiments.strategy_knowledge_base(gate_verdict);
        CREATE INDEX IF NOT EXISTS idx_skb_strategy_id ON experiments.strategy_knowledge_base(strategy_id);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS experiments.strategy_knowledge_base;
        """
    )
