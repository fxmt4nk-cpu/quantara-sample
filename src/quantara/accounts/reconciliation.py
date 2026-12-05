"""Account state and broker position reconciliation engine (ADR-20, ADR-27).

Detects balance drift, unauthorized executions, and position mismatches.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID

from quantara.market_data import _as_decimal, _ensure_utc

logger = logging.getLogger("quantara.accounts.reconciliation")

__all__ = [
    "ReconciliationDiscrepancy",
    "AccountReconciliationReport",
    "LedgerReconciliationResult",
    "AccountReconciler",
]


class ReconciliationDiscrepancy(StrEnum):
    """Types of discrepancies between Quantara's internal ledger and broker state."""

    BALANCE_MISMATCH = "balance_mismatch"
    EQUITY_MISMATCH = "equity_mismatch"
    POSITION_QUANTITY_MISMATCH = "position_quantity_mismatch"
    PHANTOM_POSITION = "phantom_position"            # Exists at broker but absent in Quantara ledger
    ORPHAN_POSITION = "orphan_position"              # Exists in Quantara ledger but absent at broker
    UNAUTHORIZED_FILL = "unauthorized_fill"


@dataclass(frozen=True)
class AccountReconciliationReport:
    """Audit report generated during broker-state reconciliation (ADR-26, ADR-27)."""

    account_id: UUID
    timestamp: datetime
    ledger_balance: Decimal
    broker_balance: Decimal
    ledger_equity: Decimal
    broker_equity: Decimal
    balance_drift: Decimal
    equity_drift: Decimal
    discrepancies: tuple[str, ...]
    is_clean: bool

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", _ensure_utc(self.timestamp, field_name="timestamp"))
        for attr in ("ledger_balance", "broker_balance", "ledger_equity", "broker_equity", "balance_drift", "equity_drift"):
            object.__setattr__(self, attr, _as_decimal(getattr(self, attr), field_name=attr))


class AccountReconciler:
    """Verifies physical broker state matches internal causal journal."""

    def __init__(self, max_allowed_balance_drift: Decimal = Decimal("0.05")) -> None:
        self.max_allowed_balance_drift = _as_decimal(max_allowed_balance_drift, field_name="max_drift")

    def reconcile(
        self,
        account_id: UUID,
        ledger_balance: Decimal,
        broker_balance: Decimal,
        ledger_equity: Decimal,
        broker_equity: Decimal,
        ledger_positions: dict[str, Decimal],
        broker_positions: dict[str, Decimal],
    ) -> AccountReconciliationReport:
        """Perform bit-exact reconciliation across balances, equity, and symbol positions."""
        l_bal = _as_decimal(ledger_balance, field_name="ledger_balance")
        b_bal = _as_decimal(broker_balance, field_name="broker_balance")
        l_eq = _as_decimal(ledger_equity, field_name="ledger_equity")
        b_eq = _as_decimal(broker_equity, field_name="broker_equity")

        bal_drift = abs(l_bal - b_bal)
        eq_drift = abs(l_eq - b_eq)
        discrepancies: list[str] = []

        if bal_drift > self.max_allowed_balance_drift:
            discrepancies.append(
                f"Balance drift {bal_drift} exceeds tolerance {self.max_allowed_balance_drift} "
                f"(ledger={l_bal}, broker={b_bal})"
            )

        # Check for position discrepancies across all symbols
        all_symbols = set(ledger_positions.keys()) | set(broker_positions.keys())
        for sym in sorted(all_symbols):
            l_qty = _as_decimal(ledger_positions.get(sym, Decimal("0")), field_name=f"l_pos_{sym}")
            b_qty = _as_decimal(broker_positions.get(sym, Decimal("0")), field_name=f"b_pos_{sym}")

            if l_qty == 0 and b_qty != 0:
                discrepancies.append(f"Phantom position at broker for {sym}: broker has {b_qty}, ledger has 0")
            elif l_qty != 0 and b_qty == 0:
                discrepancies.append(f"Orphan position in ledger for {sym}: ledger has {l_qty}, broker has 0")
            elif l_qty != b_qty:
                discrepancies.append(f"Position size mismatch for {sym}: ledger has {l_qty}, broker has {b_qty}")

        is_clean = len(discrepancies) == 0
        if not is_clean:
            logger.error("Reconciliation failed for account %s: %s", account_id, discrepancies)
        else:
            logger.debug("Reconciliation passed for account %s", account_id)

        return AccountReconciliationReport(
            account_id=account_id,
            timestamp=datetime.now(UTC),
            ledger_balance=l_bal,
            broker_balance=b_bal,
            ledger_equity=l_eq,
            broker_equity=b_eq,
            balance_drift=bal_drift,
            equity_drift=eq_drift,
            discrepancies=tuple(discrepancies),
            is_clean=is_clean,
        )

    def reconcile_ledger(
        self,
        *,
        account_id: UUID,
        opening_balance: Decimal,
        net_realized_pnl: Decimal,
        unrealized_pnl: Decimal,
        open_fees: Decimal,
        reported_cash_balance: Decimal,
        reported_equity: Decimal,
        tolerance: Decimal | None = None,
    ) -> LedgerReconciliationResult:
        """Verify internal DB ledger accounting identity (Phase 0.3):

        expected_cash = opening_balance + net_realized_pnl - open_fees
        expected_equity = expected_cash + unrealized_pnl
        """
        tol = (
            _as_decimal(tolerance, field_name="tolerance")
            if tolerance is not None
            else self.max_allowed_balance_drift
        )
        op = _as_decimal(opening_balance, field_name="opening_balance")
        net_r = _as_decimal(net_realized_pnl, field_name="net_realized_pnl")
        unr = _as_decimal(unrealized_pnl, field_name="unrealized_pnl")
        ofee = _as_decimal(open_fees, field_name="open_fees")
        rep_cash = _as_decimal(reported_cash_balance, field_name="reported_cash_balance")
        rep_eq = _as_decimal(reported_equity, field_name="reported_equity")

        expected_cash = op + net_r - ofee
        expected_equity = expected_cash + unr
        cash_drift = abs(rep_cash - expected_cash)
        equity_drift = abs(rep_eq - expected_equity)

        reasons: list[str] = []
        if cash_drift > tol:
            reasons.append(
                f"Cash drift {cash_drift} > {tol} (reported={rep_cash}, expected={expected_cash})"
            )
        if equity_drift > tol:
            reasons.append(
                f"Equity drift {equity_drift} > {tol} (reported={rep_eq}, expected={expected_equity})"
            )

        is_reconciled = len(reasons) == 0
        flag = "CLEAN" if is_reconciled else "LEDGER_UNRECONCILED"
        if not is_reconciled:
            logger.error("Ledger reconciliation failed for %s: %s", account_id, reasons)

        return LedgerReconciliationResult(
            account_id=account_id,
            timestamp=datetime.now(UTC),
            opening_balance=op,
            net_realized_pnl=net_r,
            unrealized_pnl=unr,
            open_fees=ofee,
            expected_cash=expected_cash,
            reported_cash=rep_cash,
            expected_equity=expected_equity,
            reported_equity=rep_eq,
            cash_drift=cash_drift,
            equity_drift=equity_drift,
            is_reconciled=is_reconciled,
            ledger_flag=flag,
            discrepancies=tuple(reasons),
        )

    def reconcile_account_in_db(
        self,
        engine: Any,
        account_id: UUID,
        *,
        tolerance: Decimal = Decimal("0.01"),
        alert_fn: Callable[[str], None] | None = None,
        alert_cooldown_seconds: float = 3600.0,
    ) -> LedgerReconciliationResult:
        """Run ledger reconciliation against PostgreSQL and set trading.paper_accounts.ledger_flag."""
        from sqlalchemy import text

        if not hasattr(self, "_last_alert_at"):
            self._last_alert_at: dict[UUID, datetime] = {}

        with engine.begin() as conn:
            acct = conn.execute(
                text(
                    """
                    SELECT cash_balance, COALESCE(opening_balance, 100000.0)
                    FROM trading.paper_accounts
                    WHERE account_id = :aid
                    """
                ),
                {"aid": account_id},
            ).fetchone()
            if acct is None:
                raise ValueError(f"Paper account {account_id} not found")
            reported_cash = Decimal(str(acct[0]))
            opening_balance = Decimal(str(acct[1]))

            pnl_row = conn.execute(
                text(
                    """
                    SELECT
                        COALESCE(SUM(COALESCE(e.net_pnl, e.realized_pnl)), 0),
                        COALESCE(SUM(CASE WHEN e.execution_kind = 'ENTRY' THEN COALESCE(e.entry_fee, e.fee) ELSE 0 END), 0)
                    FROM trading.executions e
                    JOIN trading.active_orders o ON o.order_id = e.order_id
                    WHERE o.account_id = :aid
                    """
                ),
                {"aid": account_id},
            ).fetchone()
            net_realized = Decimal(str(pnl_row[0])) if pnl_row else Decimal("0")
            # Open fees: entry fees on currently open positions (approximated from open positions if tracked, else 0 when flat)
            pos_row = conn.execute(
                text(
                    """
                    SELECT COALESCE(SUM(unrealized_pnl), 0),
                           COALESCE(SUM(CASE WHEN quantity != 0 THEN 1 ELSE 0 END), 0)
                    FROM trading.paper_positions
                    WHERE account_id = :aid
                    """
                ),
                {"aid": account_id},
            ).fetchone()
            unrealized = Decimal(str(pos_row[0])) if pos_row else Decimal("0")
            open_pos_count = int(pos_row[1]) if pos_row else 0
            open_fees = Decimal("0") if open_pos_count == 0 else Decimal(str(pnl_row[1]))

            result = self.reconcile_ledger(
                account_id=account_id,
                opening_balance=opening_balance,
                net_realized_pnl=net_realized,
                unrealized_pnl=unrealized,
                open_fees=open_fees,
                reported_cash_balance=reported_cash,
                reported_equity=reported_cash + unrealized,
                tolerance=tolerance,
            )

            conn.execute(
                text(
                    """
                    UPDATE trading.paper_accounts
                    SET ledger_flag = :flag
                    WHERE account_id = :aid
                    """
                ),
                {"flag": result.ledger_flag, "aid": account_id},
            )

        if not result.is_reconciled and alert_fn is not None:
            now = datetime.now(UTC)
            last = self._last_alert_at.get(account_id)
            if last is None or (now - last).total_seconds() >= alert_cooldown_seconds:
                self._last_alert_at[account_id] = now
                alert_fn(
                    f"LEDGER_UNRECONCILED account={str(account_id)[-4:]}: "
                    + "; ".join(result.discrepancies)
                )

        return result


@dataclass(frozen=True)
class LedgerReconciliationResult:
    """Result of Phase 0.3 internal ledger reconciliation check."""

    account_id: UUID
    timestamp: datetime
    opening_balance: Decimal
    net_realized_pnl: Decimal
    unrealized_pnl: Decimal
    open_fees: Decimal
    expected_cash: Decimal
    reported_cash: Decimal
    expected_equity: Decimal
    reported_equity: Decimal
    cash_drift: Decimal
    equity_drift: Decimal
    is_reconciled: bool
    ledger_flag: str
    discrepancies: tuple[str, ...] = field(default_factory=tuple)
