"""Broker adapter protocol and domain models (Phase 6 M5 / ADR-25)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol, runtime_checkable

from quantara.fortress.types import ApprovedOrderIntent
from quantara.market_data import _as_decimal, _ensure_utc

__all__ = [
    "BrokerOrderState",
    "BrokerOrderAck",
    "BrokerCancelAck",
    "BrokerOrderStatus",
    "BrokerPosition",
    "BrokerBalance",
    "BrokerAdapter",
]


class BrokerOrderState(StrEnum):
    """External/normalized order execution states reported by broker adapter."""

    PENDING = "pending"
    OPEN = "open"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    EXPIRED = "expired"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class BrokerOrderAck:
    """Immediate acknowledgement returned after order submission."""

    client_order_id: str
    broker_order_id: str
    state: BrokerOrderState
    submitted_at: datetime
    message: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "state", BrokerOrderState(self.state))
        object.__setattr__(
            self, "submitted_at", _ensure_utc(self.submitted_at, field_name="submitted_at")
        )


@dataclass(frozen=True)
class BrokerCancelAck:
    """Acknowledgement of order cancellation request."""

    client_order_id: str
    broker_order_id: str | None
    cancelled: bool
    timestamp: datetime
    message: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", _ensure_utc(self.timestamp, field_name="timestamp"))


@dataclass(frozen=True)
class BrokerOrderStatus:
    """Authoritative snapshot of an order's status as reported by broker."""

    client_order_id: str
    broker_order_id: str
    state: BrokerOrderState
    order_side: str
    order_type: str
    quantity: Decimal
    filled_qty: Decimal
    remaining_qty: Decimal
    avg_fill_price: Decimal | None
    fees: Decimal
    fee_currency: str
    updated_at: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "state", BrokerOrderState(self.state))
        object.__setattr__(self, "quantity", _as_decimal(self.quantity, field_name="quantity"))
        object.__setattr__(
            self, "filled_qty", _as_decimal(self.filled_qty, field_name="filled_qty")
        )
        object.__setattr__(
            self, "remaining_qty", _as_decimal(self.remaining_qty, field_name="remaining_qty")
        )
        if self.avg_fill_price is not None:
            object.__setattr__(
                self,
                "avg_fill_price",
                _as_decimal(self.avg_fill_price, field_name="avg_fill_price"),
            )
        object.__setattr__(self, "fees", _as_decimal(self.fees, field_name="fees"))
        object.__setattr__(
            self, "updated_at", _ensure_utc(self.updated_at, field_name="updated_at")
        )


@dataclass(frozen=True)
class BrokerPosition:
    """Current open position reported by broker."""

    symbol: str
    quantity: Decimal
    entry_price: Decimal
    current_price: Decimal
    unrealized_pnl: Decimal
    updated_at: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "quantity", _as_decimal(self.quantity, field_name="quantity"))
        object.__setattr__(
            self, "entry_price", _as_decimal(self.entry_price, field_name="entry_price")
        )
        object.__setattr__(
            self, "current_price", _as_decimal(self.current_price, field_name="current_price")
        )
        object.__setattr__(
            self,
            "unrealized_pnl",
            _as_decimal(self.unrealized_pnl, field_name="unrealized_pnl"),
        )
        object.__setattr__(
            self, "updated_at", _ensure_utc(self.updated_at, field_name="updated_at")
        )


@dataclass(frozen=True)
class BrokerBalance:
    """Account currency balance reported by broker."""

    currency: str
    total: Decimal
    available: Decimal
    locked: Decimal
    updated_at: datetime = datetime.now(UTC)

    def __post_init__(self) -> None:
        object.__setattr__(self, "total", _as_decimal(self.total, field_name="total"))
        object.__setattr__(self, "available", _as_decimal(self.available, field_name="available"))
        object.__setattr__(self, "locked", _as_decimal(self.locked, field_name="locked"))
        object.__setattr__(
            self, "updated_at", _ensure_utc(self.updated_at, field_name="updated_at")
        )


@runtime_checkable
class BrokerAdapter(Protocol):
    """Provider-neutral broker execution adapter protocol (ADR-25)."""

    async def submit_order(self, intent: ApprovedOrderIntent) -> BrokerOrderAck:
        """Submit an approved order intent to the execution venue."""
        ...

    async def cancel_order(self, client_order_id: str) -> BrokerCancelAck:
        """Request cancellation of an active order."""
        ...

    async def query_order(self, client_order_id: str) -> BrokerOrderStatus:
        """Query latest authoritative status of an order."""
        ...

    async def fetch_open_positions(self) -> Sequence[BrokerPosition]:
        """Fetch all current open positions from the venue."""
        ...

    async def fetch_account_balances(self) -> Sequence[BrokerBalance]:
        """Fetch account balances from the venue."""
        ...
