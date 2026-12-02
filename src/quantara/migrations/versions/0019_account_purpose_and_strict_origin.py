"""Add account_purpose to paper_accounts and enforce strict origin on strategies.

Revision ID: 0019_account_purpose_and_strict_origin
Revises: 0018_factory_funnel_events
Create Date: 2026-11-21 04:00:00
"""

from alembic import op

revision = "0019_account_purpose_and_strict_origin"
down_revision = "0018_factory_funnel_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        -- 1. Add account_purpose to trading.paper_accounts
        ALTER TABLE trading.paper_accounts
            ADD COLUMN IF NOT EXISTS account_purpose VARCHAR(32) NOT NULL DEFAULT 'test';

        ALTER TABLE trading.paper_accounts
            DROP CONSTRAINT IF EXISTS chk_paper_account_purpose;

        ALTER TABLE trading.paper_accounts
            ADD CONSTRAINT chk_paper_account_purpose
            CHECK (account_purpose IN ('paper_primary', 'paper_soak', 'test'));

        -- Set legitimate production paper accounts
        UPDATE trading.paper_accounts
        SET account_purpose = 'paper_primary'
        WHERE account_name = 'QUANTARA_PAPER_PRIMARY'
           OR account_id = 'a0000000-0000-4000-8000-000000000001';

        UPDATE trading.paper_accounts
        SET account_purpose = 'paper_soak'
        WHERE account_name = 'QUANTARA_PAPER_V2'
           OR account_id = 'a0000000-0000-4000-8000-000000000002';

        UPDATE trading.paper_accounts
        SET account_purpose = 'test'
        WHERE account_name NOT IN ('QUANTARA_PAPER_PRIMARY', 'QUANTARA_PAPER_V2')
          AND account_id NOT IN ('a0000000-0000-4000-8000-000000000001', 'a0000000-0000-4000-8000-000000000002');

        CREATE INDEX IF NOT EXISTS idx_paper_accounts_purpose ON trading.paper_accounts(account_purpose);

        -- 2. Add account_purpose to trading.account_profiles if table exists
        ALTER TABLE trading.account_profiles
            ADD COLUMN IF NOT EXISTS account_purpose VARCHAR(32) NOT NULL DEFAULT 'test';

        UPDATE trading.account_profiles
        SET account_purpose = 'paper_primary'
        WHERE account_name = 'QUANTARA_PAPER_PRIMARY';

        UPDATE trading.account_profiles
        SET account_purpose = 'paper_soak'
        WHERE account_name = 'QUANTARA_PAPER_V2';

        -- 3. Origin constraints on promoted_strategies and enrolled_strategies
        ALTER TABLE registry.promoted_strategies
            DROP CONSTRAINT IF EXISTS chk_promoted_strategies_origin;

        ALTER TABLE registry.promoted_strategies
            ADD CONSTRAINT chk_promoted_strategies_origin
            CHECK (origin IN ('production', 'test', 'dogfood'));

        ALTER TABLE trading.enrolled_strategies
            DROP CONSTRAINT IF EXISTS chk_enrolled_strategies_origin;

        ALTER TABLE trading.enrolled_strategies
            ADD CONSTRAINT chk_enrolled_strategies_origin
            CHECK (origin IN ('production', 'test', 'dogfood'));

        -- Default production only for explicitly allow-listed strategies
        UPDATE registry.promoted_strategies
        SET origin = CASE
            WHEN strategy_id ILIKE 'promoted_dogfood%' OR strategy_id ILIKE '%dogfood%' THEN 'dogfood'
            WHEN strategy_id ILIKE 'test_%' OR strategy_id ILIKE 'strat_%' OR strategy_id ILIKE 'vwap_strat%' OR strategy_id ILIKE 'mock_%' THEN 'test'
            WHEN strategy_id ILIKE 'scraped_%' THEN 'test'
            ELSE 'production'
        END;

        UPDATE trading.enrolled_strategies
        SET origin = CASE
            WHEN strategy_id ILIKE 'promoted_dogfood%' OR strategy_id ILIKE '%dogfood%' THEN 'dogfood'
            WHEN strategy_id ILIKE 'test_%' OR strategy_id ILIKE 'strat_%' OR strategy_id ILIKE 'vwap_strat%' OR strategy_id ILIKE 'mock_%' THEN 'test'
            WHEN strategy_id ILIKE 'scraped_%' THEN 'test'
            ELSE 'production'
        END;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS trading.idx_paper_accounts_purpose;

        ALTER TABLE trading.paper_accounts
            DROP CONSTRAINT IF EXISTS chk_paper_account_purpose;

        ALTER TABLE trading.paper_accounts
            DROP COLUMN IF EXISTS account_purpose;

        ALTER TABLE trading.account_profiles
            DROP COLUMN IF EXISTS account_purpose;

        ALTER TABLE registry.promoted_strategies
            DROP CONSTRAINT IF EXISTS chk_promoted_strategies_origin;

        ALTER TABLE trading.enrolled_strategies
            DROP CONSTRAINT IF EXISTS chk_enrolled_strategies_origin;
        """
    )
