"""Add Phase 0 P&L truth, fill quality, ledger reconciliation, and evidence grading columns.

Revision ID: 0022_phase0_pnl_truth_and_grading
Revises: 0021_skb_integrity_and_trust_flags
Create Date: 2026-12-04 12:45:00
"""

from alembic import op

revision = "0022_phase0_pnl_truth_and_grading"
down_revision = "0021_skb_integrity_and_trust_flags"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        -- 1. System evidence configuration table (stores fix_effective_at)
        CREATE SCHEMA IF NOT EXISTS system;
        CREATE TABLE IF NOT EXISTS system.evidence_config (
            config_key VARCHAR(64) PRIMARY KEY,
            fix_effective_at TIMESTAMPTZ NOT NULL,
            notes TEXT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        INSERT INTO system.evidence_config (config_key, fix_effective_at, notes)
        VALUES (
            'phase0_pnl_truth',
            '2026-12-04T12:45:00Z'::timestamptz,
            'Phase 0 fill realism, per-instrument cost model, JPY fee conversion, and ledger reconciliation cutover'
        )
        ON CONFLICT (config_key) DO NOTHING;

        -- 2. Ledger reconciliation columns on trading.paper_accounts
        ALTER TABLE trading.paper_accounts
            ADD COLUMN IF NOT EXISTS opening_balance NUMERIC(24, 8) NOT NULL DEFAULT 100000.0,
            ADD COLUMN IF NOT EXISTS ledger_flag VARCHAR(32) NOT NULL DEFAULT 'CLEAN';

        -- 3. Execution fill quality, cost breakdown, and evidence grading on trading.executions
        ALTER TABLE trading.executions
            ADD COLUMN IF NOT EXISTS requested_quantity NUMERIC(24, 8) NULL,
            ADD COLUMN IF NOT EXISTS fill_ratio NUMERIC(12, 6) NOT NULL DEFAULT 1.0,
            ADD COLUMN IF NOT EXISTS quote_timestamp TIMESTAMPTZ NULL,
            ADD COLUMN IF NOT EXISTS quote_source VARCHAR(64) NULL,
            ADD COLUMN IF NOT EXISTS entry_fee NUMERIC(24, 8) NOT NULL DEFAULT 0.0,
            ADD COLUMN IF NOT EXISTS exit_fee NUMERIC(24, 8) NOT NULL DEFAULT 0.0,
            ADD COLUMN IF NOT EXISTS slippage NUMERIC(24, 8) NOT NULL DEFAULT 0.0,
            ADD COLUMN IF NOT EXISTS net_pnl NUMERIC(24, 8) NULL,
            ADD COLUMN IF NOT EXISTS evidence_grade VARCHAR(4) NOT NULL DEFAULT 'C';

        -- 4. Append-only evidence grade override table (preserves trading.executions immutability)
        CREATE TABLE IF NOT EXISTS trading.execution_evidence_overrides (
            override_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            fill_id UUID NOT NULL REFERENCES trading.executions(fill_id),
            evidence_grade VARCHAR(4) NOT NULL,
            reason TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        );

        INSERT INTO trading.execution_evidence_overrides (fill_id, evidence_grade, reason)
        SELECT e.fill_id, 'X', 'Pre-fix LIVE_FEED/UNKNOWN execution before phase0_pnl_truth cutover'
        FROM trading.executions e
        WHERE e.filled_at < (
            SELECT fix_effective_at FROM system.evidence_config WHERE config_key = 'phase0_pnl_truth'
        )
        AND e.data_mode <> 'HISTORICAL_REPLAY'
        ON CONFLICT DO NOTHING;

        CREATE INDEX IF NOT EXISTS idx_executions_evidence_grade
            ON trading.executions (evidence_grade, filled_at);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS trading.idx_executions_evidence_grade;
        DROP TABLE IF EXISTS trading.execution_evidence_overrides;
        ALTER TABLE trading.executions
            DROP COLUMN IF EXISTS evidence_grade,
            DROP COLUMN IF EXISTS net_pnl,
            DROP COLUMN IF EXISTS slippage,
            DROP COLUMN IF EXISTS exit_fee,
            DROP COLUMN IF EXISTS entry_fee,
            DROP COLUMN IF EXISTS quote_source,
            DROP COLUMN IF EXISTS quote_timestamp,
            DROP COLUMN IF EXISTS fill_ratio,
            DROP COLUMN IF EXISTS requested_quantity;
        ALTER TABLE trading.paper_accounts
            DROP COLUMN IF EXISTS ledger_flag,
            DROP COLUMN IF EXISTS opening_balance;
        DROP TABLE IF EXISTS system.evidence_config;
        """
    )
