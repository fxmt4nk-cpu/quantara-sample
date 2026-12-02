"""Create factory funnel events append-only table for Alpha Factory observability.

Revision ID: 0018_factory_funnel_events
Revises: 0017_strategy_origin_and_dedupe
Create Date: 2026-11-20 12:15:00
"""

from alembic import op

revision = "0018_factory_funnel_events"
down_revision = "0017_strategy_origin_and_dedupe"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS registry.factory_funnel_events (
            event_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            cycle_id VARCHAR(64) NOT NULL,
            hypothesis_id VARCHAR(64) NOT NULL,
            strategy_id VARCHAR(128) NOT NULL,
            theme VARCHAR(64) NOT NULL,
            archetype VARCHAR(64) NOT NULL,
            instrument VARCHAR(32) NOT NULL,
            timeframe VARCHAR(16) NOT NULL DEFAULT 'M15',
            stage VARCHAR(64) NOT NULL,
            status VARCHAR(32) NOT NULL,
            rejection_reason TEXT,
            metrics_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            recorded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE INDEX IF NOT EXISTS idx_ffe_recorded_at ON registry.factory_funnel_events(recorded_at);
        CREATE INDEX IF NOT EXISTS idx_ffe_stage ON registry.factory_funnel_events(stage);
        CREATE INDEX IF NOT EXISTS idx_ffe_status ON registry.factory_funnel_events(status);
        CREATE INDEX IF NOT EXISTS idx_ffe_theme ON registry.factory_funnel_events(theme);
        CREATE INDEX IF NOT EXISTS idx_ffe_instrument ON registry.factory_funnel_events(instrument);
        CREATE INDEX IF NOT EXISTS idx_ffe_cycle_id ON registry.factory_funnel_events(cycle_id);

        GRANT SELECT, INSERT ON registry.factory_funnel_events TO quantara_app;
        GRANT SELECT, INSERT ON registry.factory_funnel_events TO quantara_trade;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS registry.factory_funnel_events;
        """
    )
