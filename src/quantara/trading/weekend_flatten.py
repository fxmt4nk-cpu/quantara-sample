"""Weekend Flatten Guard and Baseline Equity Snapshot (Point 5).

Enforces Non-Negotiable Core Trading Invariant #6:
- Flat Friday close at 21:00 UTC (1 hour before market close). Zero weekend gap risk.
- Forex and Metals (EUR/USD, GBP/USD, USD/JPY, AUD/USD, USD/CAD, XAU/USD) are flattened.
- Crypto (BTC/USD, ETH/USD) trades 24/7 and is unconditionally exempt.

Also maintains daily 00:00 UTC equity snapshots for trailing drawdown and Option B monitoring.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, time
from decimal import Decimal
from typing import Any
from uuid import UUID

from quantara.database import create_database_engine
from sqlalchemy import text

logger = logging.getLogger(__name__)

# Crypto symbols that trade 24/7 and are exempt from Friday 21:00 UTC weekend flatten
CRYPTO_24_7_SYMBOLS = {
    "BTC/USD",
    "BTCUSD",
    "BTCUSDT",
    "BTC/USDT",
    "ETH/USD",
    "ETHUSD",
    "ETHUSDT",
    "ETH/USDT",
}


def is_crypto_24_7(symbol: str) -> bool:
    """Return True if symbol trades 24/7 and is exempt from weekend flatten."""
    clean = symbol.upper().replace("/", "").replace("_", "")
    return clean in {"BTCUSD", "BTCUSDT", "ETHUSD", "ETHUSDT"}


def is_weekend_flatten_window(now: datetime | None = None) -> bool:
    """Check if the current UTC time falls within the mandatory weekend flatten window.

    Window: Friday 21:00 UTC through Sunday 21:00 UTC (re-opening).
    """
    if now is None:
        now = datetime.now(UTC)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=UTC)

    # weekday(): Monday is 0, Friday is 4, Saturday is 5, Sunday is 6
    weekday = now.weekday()
    current_time = now.time()

    # Friday at or after 21:00 UTC
    if weekday == 4 and current_time >= time(21, 0, 0):
        return True

    # Entire Saturday (all day)
    if weekday == 5:
        return True

    # Sunday before 21:00 UTC
    if weekday == 6 and current_time < time(21, 0, 0):
        return True

    return False


class WeekendFlattenGuard:
    """Protects capital by closing non-crypto open positions ahead of the weekend."""

    def __init__(self, flatten_time: time = time(21, 0, 0)) -> None:
        self.flatten_time = flatten_time

    def should_flatten_symbol(self, symbol: str, now: datetime | None = None) -> bool:
        """Return True if symbol must be flattened right now due to weekend market close."""
        if is_crypto_24_7(symbol):
            return False
        return is_weekend_flatten_window(now)

    def filter_order_intent(self, symbol: str, now: datetime | None = None) -> tuple[bool, str | None]:
        """Check if a new entry order should be blocked because the weekend window is active.

        Returns (is_allowed, block_reason).
        """
        if is_crypto_24_7(symbol):
            return True, None

        if is_weekend_flatten_window(now):
            reason = (
                f"Blocked by Rule 6 Weekend Close Policy: Forex/Commodity entries are prohibited "
                f"between Friday 21:00 UTC and Sunday 21:00 UTC."
            )
            return False, reason

        return True, None


@dataclass
class EquitySnapshot:
    """Institutional daily equity snapshot record."""
    snapshot_id: str
    account_id: str
    timestamp: datetime
    cash_balance: Decimal
    unrealized_pnl: Decimal
    total_equity: Decimal
    open_positions_count: int
    drawdown_pct_from_peak: Decimal
    peak_equity: Decimal


class EquitySnapshotRecorder:
    """Logs and persists daily 00:00 UTC equity snapshots to database."""

    def __init__(self, engine: Any | None = None) -> None:
        self.engine = engine or create_database_engine()
        self._ensure_table()

    def _ensure_table(self) -> None:
        """Create equity snapshots table if it does not exist."""
        create_sql = text("""
            CREATE TABLE IF NOT EXISTS telemetry.equity_snapshots (
                snapshot_id UUID PRIMARY KEY,
                account_id UUID NOT NULL,
                snapshot_time TIMESTAMPTZ NOT NULL,
                cash_balance NUMERIC(28, 8) NOT NULL,
                unrealized_pnl NUMERIC(28, 8) NOT NULL,
                total_equity NUMERIC(28, 8) NOT NULL,
                open_positions_count INT NOT NULL DEFAULT 0,
                peak_equity NUMERIC(28, 8) NOT NULL,
                drawdown_pct NUMERIC(10, 6) NOT NULL DEFAULT 0.0,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            CREATE INDEX IF NOT EXISTS idx_equity_snapshots_acc_time 
            ON telemetry.equity_snapshots(account_id, snapshot_time DESC);
        """)
        with self.engine.begin() as conn:
            conn.execute(create_sql)

    def record_snapshot(
        self,
        account_id: UUID,
        cash_balance: Decimal,
        unrealized_pnl: Decimal,
        open_positions_count: int = 0,
        now: datetime | None = None,
    ) -> EquitySnapshot:
        """Record an equity snapshot and compute institutional drawdown."""
        from uuid import uuid4

        if now is None:
            now = datetime.now(UTC)
        elif now.tzinfo is None:
            now = now.replace(tzinfo=UTC)

        total_equity = cash_balance + unrealized_pnl

        # Query historical peak equity for this account
        peak_query = text("""
            SELECT COALESCE(MAX(total_equity), :eq)
            FROM telemetry.equity_snapshots
            WHERE account_id = :acc;
        """)
        with self.engine.connect() as conn:
            hist_peak = conn.execute(peak_query, {"acc": account_id, "eq": total_equity}).scalar()
            peak_equity = max(Decimal(str(hist_peak)), total_equity)

        # Drawdown = (peak - equity) / peak
        if peak_equity > Decimal("0"):
            dd_pct = (peak_equity - total_equity) / peak_equity
        else:
            dd_pct = Decimal("0.0")

        snapshot_id = uuid4()
        insert_sql = text("""
            INSERT INTO telemetry.equity_snapshots (
                snapshot_id, account_id, snapshot_time, cash_balance,
                unrealized_pnl, total_equity, open_positions_count,
                peak_equity, drawdown_pct
            ) VALUES (
                :sid, :acc, :ts, :cash, :pnl, :eq, :ops, :peak, :dd
            );
        """)
        with self.engine.begin() as conn:
            conn.execute(insert_sql, {
                "sid": snapshot_id,
                "acc": account_id,
                "ts": now,
                "cash": cash_balance,
                "pnl": unrealized_pnl,
                "eq": total_equity,
                "ops": open_positions_count,
                "peak": peak_equity,
                "dd": dd_pct,
            })

        logger.info(
            "Equity snapshot recorded: Account=%s Equity=$%s Drawdown=%.2f%%",
            account_id, total_equity, float(dd_pct * 100)
        )
        return EquitySnapshot(
            snapshot_id=str(snapshot_id),
            account_id=str(account_id),
            timestamp=now,
            cash_balance=cash_balance,
            unrealized_pnl=unrealized_pnl,
            total_equity=total_equity,
            open_positions_count=open_positions_count,
            drawdown_pct_from_peak=dd_pct,
            peak_equity=peak_equity,
        )
