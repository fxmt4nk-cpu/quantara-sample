"""CERBERUS domain models, state machine enums, and exceptions (Phase 6 M4 / ADR-19, ADR-20)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from quantara.fortress.types import ApprovedOrderIntent

__all__ = [
    "OrderExecutionState",
    "CerberusOrderRecord",
    "ExecutionFillEvent",
    "ReconciliationEvent",
    "IdempotencyDuplicateError",
    "InvalidStateTransitionError",
    "UnknownStateRiskFreezeError",
]


class OrderExecutionState(StrEnum):
    """Authoritative state machine states for CERBERUS orders."""

    CREATED = "created"
    RISK_VALIDATED = "risk_validated"
    SUBMITTED = "submitted"
    ACKNOWLEDGED = "acknowledged"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    RECONCILED = "reconciled"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    TIMEOUT = "timeout"
    UNKNOWN = "unknown"
    CANCELLED_UNKNOWN = "cancelled_unknown"


class IdempotencyDuplicateError(RuntimeError):
    """Raised when an OrderIntent with an active idempotency key is resubmitted."""


class InvalidStateTransitionError(RuntimeError):
    """Raised when an invalid state transition is attempted on an order."""


class UnknownStateRiskFreezeError(RuntimeError):
    """Raised when submission is blocked due to an in-flight UNKNOWN order."""


@dataclass(frozen=True)
class ExecutionFillEvent:
    """Individual execution fill record reported by broker."""

    fill_id: str
    order_id: UUID
    client_order_id: str
    timestamp: datetime
    price: Decimal
    quantity: Decimal
    fee: Decimal
    fee_currency: str


@dataclass
class CerberusOrderRecord:
    """Authoritative tracking record for an active order within CERBERUS."""

    order_id: UUID
    approved_intent: ApprovedOrderIntent
    client_order_id: str
    current_state: OrderExecutionState
    broker_order_id: str | None = None
    filled_quantity: Decimal = Decimal("0")
    cumulative_quote_volume: Decimal = Decimal("0")
    cumulative_fees: Decimal = Decimal("0")
    fills: list[ExecutionFillEvent] = field(default_factory=list)
    state_history: list[tuple[OrderExecutionState, datetime, str]] = field(default_factory=list)

    @property
    def idempotency_key(self) -> str:
        return self.approved_intent.intent.idempotency_key

    @property
    def remaining_quantity(self) -> Decimal:
        return self.approved_intent.intent.quantity - self.filled_quantity

    def transition_to(self, new_state: OrderExecutionState, reason: str = "") -> None:
        """Execute valid state transition or fail closed."""
        self._validate_transition(self.current_state, new_state)
        self.current_state = new_state
        self.state_history.append((new_state, datetime.now(UTC), reason))

    @staticmethod
    def _validate_transition(current: OrderExecutionState, target: OrderExecutionState) -> None:
        # Terminal states cannot transition further
        if current in (
            OrderExecutionState.FILLED,
            OrderExecutionState.RECONCILED,
            OrderExecutionState.REJECTED,
            OrderExecutionState.CANCELLED,
            OrderExecutionState.CANCELLED_UNKNOWN,
            OrderExecutionState.EXPIRED,
        ):
            raise InvalidStateTransitionError(
                f"Cannot transition from terminal state {current} to {target}"
            )

        valid_transitions: dict[OrderExecutionState, set[OrderExecutionState]] = {
            OrderExecutionState.CREATED: {
                OrderExecutionState.RISK_VALIDATED,
                OrderExecutionState.REJECTED,
            },
            OrderExecutionState.RISK_VALIDATED: {
                OrderExecutionState.SUBMITTED,
                OrderExecutionState.TIMEOUT,
                OrderExecutionState.UNKNOWN,
                OrderExecutionState.REJECTED,
            },
            OrderExecutionState.SUBMITTED: {
                OrderExecutionState.ACKNOWLEDGED,
                OrderExecutionState.PARTIALLY_FILLED,
                OrderExecutionState.FILLED,
                OrderExecutionState.REJECTED,
                OrderExecutionState.TIMEOUT,
                OrderExecutionState.UNKNOWN,
            },
            OrderExecutionState.ACKNOWLEDGED: {
                OrderExecutionState.PARTIALLY_FILLED,
                OrderExecutionState.FILLED,
                OrderExecutionState.CANCELLED,
                OrderExecutionState.EXPIRED,
                OrderExecutionState.UNKNOWN,
            },
            OrderExecutionState.PARTIALLY_FILLED: {
                OrderExecutionState.PARTIALLY_FILLED,
                OrderExecutionState.FILLED,
                OrderExecutionState.CANCELLED,
                OrderExecutionState.EXPIRED,
                OrderExecutionState.UNKNOWN,
            },
            OrderExecutionState.UNKNOWN: {
                OrderExecutionState.ACKNOWLEDGED,
                OrderExecutionState.PARTIALLY_FILLED,
                OrderExecutionState.FILLED,
                OrderExecutionState.CANCELLED,
                OrderExecutionState.CANCELLED_UNKNOWN,
                OrderExecutionState.RECONCILED,
                OrderExecutionState.REJECTED,
            },
            OrderExecutionState.TIMEOUT: {
                OrderExecutionState.UNKNOWN,
                OrderExecutionState.REJECTED,
                OrderExecutionState.CANCELLED,
            },
        }

        allowed = valid_transitions.get(current, set())
        if target not in allowed:
            raise InvalidStateTransitionError(
                f"Invalid transition from {current.value} to {target.value}"
            )


@dataclass(frozen=True)
class ReconciliationEvent:
    """Out-of-band reconciliation audit probe event (ADR-20)."""

    reconciliation_id: UUID
    order_id: UUID
    client_order_id: str
    prior_state: OrderExecutionState
    resolved_state: OrderExecutionState
    broker_found: bool
    reconciled_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    details: str = ""
