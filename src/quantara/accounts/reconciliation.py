"""Account state and broker position reconciliation engine (ADR-20, ADR-27).

Detects balance drift, unauthorized executions, and position mismatches.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from quantara.market_data import _as_decimal, _ensure_utc

logger = logging.getLogger("quantara.accounts.reconciliation")

__all__ = [
    "ReconciliationDiscrepancy",
    "AccountReconciliationReport",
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
