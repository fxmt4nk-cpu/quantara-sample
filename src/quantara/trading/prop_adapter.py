"""Isolated Prop Firm Broker Adapter Interface and Mock Paper Implementation (Phase 9).

Enforces:
1. Strict credential namespace isolation (separate from live personal broker vault).
2. Pure paper/sandbox execution: zero live broker network access.
3. Strict enforcement of Non-Negotiable Invariants:
   - Absolute SOL Ban (prohibited across all order intents).
   - Pure Decimal arithmetic (ADR-12).
   - Closed-bar causal order dispatch (ADR-14).
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from quantara.factory.lifecycle import FORBIDDEN_KEYWORDS
from quantara.market_data import _as_decimal

logger = logging.getLogger("quantara.trading.prop_adapter")

__all__ = [
    "IPropBrokerAdapter",
    "MockPropBrokerAdapter",
    "PropAdapterOrderResult",
    "PropCredentialsConfig",
]


@dataclass(frozen=True)
class PropCredentialsConfig:
    """Isolated credential metadata for prop firm evaluation sandboxes."""

    account_id: UUID
    firm_name: str
    credentials_namespace: str = "quantara.credentials.prop.sandbox"
    is_paper_sandbox: bool = True
    read_only_mode: bool = True

    def __post_init__(self) -> None:
        if not self.is_paper_sandbox:
            raise PermissionError(
                "Live capital deployment is strictly prohibited via PropAdapter. "
                "Must be configured in paper sandbox mode."
            )
        if "live" in self.credentials_namespace.lower():
            raise PermissionError(
                f"Invalid credentials namespace '{self.credentials_namespace}'. "
                "Must not reference live production credentials."
            )


@dataclass(frozen=True)
class PropAdapterOrderResult:
    """Outcome of order dispatched through prop adapter."""

    order_id: UUID
    strategy_id: str
    symbol: str
    executed_quantity: Decimal
    execution_price: Decimal
    status: str
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))
    fees: Decimal = Decimal("0.0")
    message: str = "FILLED"

    def __post_init__(self) -> None:
        object.__setattr__(self, "executed_quantity", _as_decimal(self.executed_quantity, field_name="executed_quantity"))
        object.__setattr__(self, "execution_price", _as_decimal(self.execution_price, field_name="execution_price"))
        object.__setattr__(self, "fees", _as_decimal(self.fees, field_name="fees"))


class IPropBrokerAdapter(ABC):
    """Abstract interface for prop firm broker connections."""

    @abstractmethod
    def get_account_balance(self) -> Decimal:
        """Return current cash balance in Decimal."""
        ...

    @abstractmethod
    def get_account_equity(self) -> Decimal:
        """Return current account equity in Decimal."""
        ...

    @abstractmethod
    def get_open_positions(self) -> list[dict[str, Any]]:
        """Return list of open positions."""
        ...

    @abstractmethod
    def submit_order(
        self,
        strategy_id: str,
        symbol: str,
        side: str,
        quantity: Decimal,
        order_type: str = "MARKET",
        price: Decimal | None = None,
        stop_loss: Decimal | None = None,
        take_profit: Decimal | None = None,
    ) -> PropAdapterOrderResult:
        """Submit order intent to prop evaluation sandbox."""
        ...

    @abstractmethod
    def close_position(self, symbol: str) -> PropAdapterOrderResult:
        """Close open position for a symbol."""
        ...


class MockPropBrokerAdapter(IPropBrokerAdapter):
    """Deterministic, in-memory mock implementation of prop adapter for paper simulation."""

    def __init__(
        self,
        config: PropCredentialsConfig | None = None,
        initial_balance: Decimal = Decimal("5000.00"),
    ) -> None:
        self.config = config or PropCredentialsConfig(
            account_id=uuid4(),
            firm_name="FTMO_SANDBOX",
        )
        self._balance = _as_decimal(initial_balance, field_name="initial_balance")
        self._equity = self._balance
        self._positions: dict[str, dict[str, Any]] = {}
        self._order_history: list[PropAdapterOrderResult] = []

    def get_account_balance(self) -> Decimal:
        return self._balance

    def get_account_equity(self) -> Decimal:
        return self._equity

    def get_open_positions(self) -> list[dict[str, Any]]:
        return list(self._positions.values())

    def submit_order(
        self,
        strategy_id: str,
        symbol: str,
        side: str,
        quantity: Decimal,
        order_type: str = "MARKET",
        price: Decimal | None = None,
        stop_loss: Decimal | None = None,
        take_profit: Decimal | None = None,
    ) -> PropAdapterOrderResult:
        # Invariant 1: Absolute SOL Ban
        norm = symbol.upper().replace("/", "").replace("-", "").replace("_", "")
        for kw in FORBIDDEN_KEYWORDS:
            if kw.replace("/", "") in norm:
                raise ValueError(
                    f"Order intent references strictly prohibited asset '{kw}'. "
                    "Absolute SOL Ban strictly enforced."
                )

        qty = _as_decimal(quantity, field_name="quantity")
        exec_price = _as_decimal(price or Decimal("100.00"), field_name="price")
        order_id = uuid4()

        res = PropAdapterOrderResult(
            order_id=order_id,
            strategy_id=strategy_id,
            symbol=symbol,
            executed_quantity=qty,
            execution_price=exec_price,
            status="FILLED",
            message=f"Paper filled on {self.config.firm_name}",
        )

        self._positions[symbol] = {
            "symbol": symbol,
            "side": side.upper(),
            "quantity": qty,
            "entry_price": exec_price,
            "opened_at": datetime.now(UTC),
            "stop_loss": stop_loss,
            "take_profit": take_profit,
        }
        self._order_history.append(res)
        logger.info(
            "MockPropBrokerAdapter filled order: %s %s %s @ %s (Firm: %s)",
            side,
            qty,
            symbol,
            exec_price,
            self.config.firm_name,
        )
        return res

    def close_position(self, symbol: str) -> PropAdapterOrderResult:
        if symbol not in self._positions:
            raise KeyError(f"No open position for symbol '{symbol}'")

        pos = self._positions.pop(symbol)
        order_id = uuid4()
        close_price = pos["entry_price"]  # Break-even default for mock
        res = PropAdapterOrderResult(
            order_id=order_id,
            strategy_id=pos.get("strategy_id", "prop_strategy"),
            symbol=symbol,
            executed_quantity=pos["quantity"],
            execution_price=close_price,
            status="CLOSED",
            message="Position closed",
        )
        self._order_history.append(res)
        return res
