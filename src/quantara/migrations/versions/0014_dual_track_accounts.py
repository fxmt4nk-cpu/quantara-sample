"""Dual-track account architecture, rule profiles, and prop firm lifecycle persistence (v2.1)."""

from alembic import op

revision = "0014_dual_track_accounts"
down_revision = "0013_alpha_factory_worker_durability"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        -- 1. Account Profiles table (Track 1 Personal Live, Track 2 Prop Evaluation, Research Paper)
        CREATE TABLE IF NOT EXISTS trading.account_profiles (
            account_id UUID PRIMARY KEY,
            account_name VARCHAR(64) NOT NULL UNIQUE,
            account_type VARCHAR(32) NOT NULL,
            broker_id VARCHAR(64) NOT NULL,
            currency VARCHAR(8) NOT NULL DEFAULT 'USD',
            nominal_size NUMERIC(38, 18) NOT NULL,
            status VARCHAR(16) NOT NULL DEFAULT 'active',
            kill_switch_active BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT chk_account_type CHECK (
                account_type IN ('personal_live', 'prop_evaluation', 'prop_funded', 'paper_research')
            ),
            CONSTRAINT chk_account_status CHECK (
                status IN ('active', 'paused', 'halted', 'breached', 'retired')
            )
        );

        CREATE INDEX IF NOT EXISTS ix_account_profiles_type ON trading.account_profiles (account_type);
        CREATE INDEX IF NOT EXISTS ix_account_profiles_broker ON trading.account_profiles (broker_id);

        -- 2. Account Rule Profiles (Contractual & Internal Safety Buffers)
        CREATE TABLE IF NOT EXISTS trading.account_rule_profiles (
            profile_id UUID PRIMARY KEY,
            account_id UUID NOT NULL REFERENCES trading.account_profiles(account_id) ON DELETE CASCADE,
            name VARCHAR(64) NOT NULL,
            version INTEGER NOT NULL DEFAULT 1,
            drawdown_type VARCHAR(32) NOT NULL DEFAULT 'static',
            nominal_size NUMERIC(38, 18) NOT NULL,
            contractual_daily_loss_pct NUMERIC(10, 6) NOT NULL,
            contractual_max_drawdown_pct NUMERIC(10, 6) NOT NULL,
            profit_target_pct NUMERIC(10, 6),
            internal_daily_loss_pct NUMERIC(10, 6) NOT NULL,
            internal_max_drawdown_pct NUMERIC(10, 6) NOT NULL,
            risk_per_trade_pct NUMERIC(10, 6) NOT NULL,
            daily_reset_timezone VARCHAR(32) NOT NULL DEFAULT 'UTC',
            allow_news_trading BOOLEAN NOT NULL DEFAULT FALSE,
            allow_weekend_holding BOOLEAN NOT NULL DEFAULT FALSE,
            minimum_trading_days INTEGER NOT NULL DEFAULT 5,
            max_leverage NUMERIC(10, 4) NOT NULL DEFAULT 30.0,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT chk_drawdown_type CHECK (
                drawdown_type IN ('static', 'trailing_equity', 'trailing_balance')
            )
        );

        CREATE INDEX IF NOT EXISTS ix_account_rule_profiles_acc ON trading.account_rule_profiles (account_id);

        -- 3. Prop Firm Lifecycle Audit Events (ADR-26 append-only state journal)
        CREATE TABLE IF NOT EXISTS trading.prop_lifecycle_events (
            event_id UUID PRIMARY KEY,
            account_id UUID NOT NULL REFERENCES trading.account_profiles(account_id) ON DELETE CASCADE,
            from_state VARCHAR(32) NOT NULL,
            to_state VARCHAR(32) NOT NULL,
            reason TEXT NOT NULL,
            net_profit NUMERIC(38, 18) NOT NULL,
            trading_days INTEGER NOT NULL,
            timestamp TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        CREATE INDEX IF NOT EXISTS ix_prop_lifecycle_acc_time ON trading.prop_lifecycle_events (account_id, timestamp DESC);

        -- 4. Seed Canonical Initial Accounts (Track 1 Personal, Track 2 Prop 5K, Research Paper)
        INSERT INTO trading.account_profiles (
            account_id, account_name, account_type, broker_id, currency, nominal_size, status
        ) VALUES 
        (
            'c0000000-0000-4000-8000-000000000001',
            'QUANTARA_PERSONAL_VANTAGE',
            'personal_live',
            'vantage_mt5',
            'USD',
            1000.000000000000000000,
            'active'
        ),
        (
            'b0000000-0000-4000-8000-000000000005',
            'QUANTARA_PROP_5000',
            'prop_evaluation',
            'prop_mt5_bridge',
            'USD',
            5000.000000000000000000,
            'active'
        ),
        (
            'a0000000-0000-4000-8000-000000000001',
            'QUANTARA_PAPER_PRIMARY',
            'paper_research',
            'paper_sim',
            'USD',
            100000.000000000000000000,
            'active'
        )
        ON CONFLICT (account_id) DO NOTHING;

        -- 5. Seed Rule Profiles for Canonical Accounts
        INSERT INTO trading.account_rule_profiles (
            profile_id, account_id, name, version, drawdown_type, nominal_size,
            contractual_daily_loss_pct, contractual_max_drawdown_pct, profit_target_pct,
            internal_daily_loss_pct, internal_max_drawdown_pct, risk_per_trade_pct,
            daily_reset_timezone, allow_news_trading, allow_weekend_holding, minimum_trading_days, max_leverage
        ) VALUES 
        (
            'd0000000-0000-4000-8000-000000000005',
            'b0000000-0000-4000-8000-000000000005',
            'FTMO_EVALUATION_5K_V1',
            1,
            'static',
            5000.000000000000000000,
            0.050000,  -- 5% ($250.00 contractual daily loss)
            0.100000,  -- 10% ($500.00 contractual max drawdown)
            0.080000,  -- 8% ($400.00 profit target)
            0.025000,  -- 2.5% ($125.00 internal safety halt)
            0.050000,  -- 5.0% ($250.00 internal safety halt)
            0.005000,  -- 0.5% ($25.00 risk per trade)
            'UTC',
            FALSE,
            FALSE,
            5,
            30.0
        ),
        (
            'd0000000-0000-4000-8000-000000000001',
            'c0000000-0000-4000-8000-000000000001',
            'VANTAGE_PERSONAL_LIVE_V1',
            1,
            'static',
            1000.000000000000000000,
            0.050000,
            0.150000,
            NULL,
            0.020000,
            0.100000,  -- 10% ($100.00 hard drawdown policy, ADR-31)
            0.005000,
            'UTC',
            TRUE,
            TRUE,
            1,
            100.0
        )
        ON CONFLICT (profile_id) DO NOTHING;

        -- Permissions grant to quantara_app and quantara_trade
        GRANT SELECT, INSERT, UPDATE ON trading.account_profiles TO quantara_app, quantara_trade;
        GRANT SELECT, INSERT, UPDATE ON trading.account_rule_profiles TO quantara_app, quantara_trade;
        GRANT SELECT, INSERT ON trading.prop_lifecycle_events TO quantara_app, quantara_trade;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS trading.prop_lifecycle_events;
        DROP TABLE IF EXISTS trading.account_rule_profiles;
        DROP TABLE IF EXISTS trading.account_profiles;
        """
    )
