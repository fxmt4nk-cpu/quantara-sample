"""CERBERUS Router and Idempotency Gateway (Phase 6 M4 / ADR-19, ADR-20)."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID, uuid4

from quantara.cerberus.types import (
    CerberusOrderRecord,
    ExecutionFillEvent,
    IdempotencyDuplicateError,
    OrderExecutionState,
    ReconciliationEvent,
    UnknownStateRiskFreezeError,
)
from quantara.fortress.types import ApprovedOrderIntent

__all__ = ["CerberusGateway"]


class CerberusGateway:
    """Central execution gateway managing idempotent routing and order lifecycle state machines."""

    def __init__(self) -> None:
        self._orders_by_id: dict[UUID, CerberusOrderRecord] = {}
        self._orders_by_client_id: dict[str, CerberusOrderRecord] = {}
        self._active_idempotency_keys: dict[str, UUID] = {}
        self._in_flight_unknown_count: int = 0
        self._reconciliation_log: list[ReconciliationEvent] = []

    @property
    def has_unknown_risk_freeze(self) -> bool:
        """True if any order is currently in UNKNOWN state, freezing subsequent risk."""
        return self._in_flight_unknown_count > 0

    def has_in_flight_order(
        self, strategy_id: UUID | None = None, instrument_id: UUID | None = None
    ) -> bool:
        """Check if any order is currently in-flight (submitted or acknowledged, not terminal)."""
        in_flight_states = {
            OrderExecutionState.RISK_VALIDATED,
            OrderExecutionState.SUBMITTED,
            OrderExecutionState.ACKNOWLEDGED,
        }
        for ord_rec in self._orders_by_id.values():
            if ord_rec.current_state in in_flight_states:
                if strategy_id and ord_rec.approved_intent.intent.strategy_id != strategy_id:
                    continue
                if instrument_id and ord_rec.approved_intent.intent.instrument_id != instrument_id:
                    continue
                return True
        return False

    def register_intent(self, approved_intent: ApprovedOrderIntent) -> CerberusOrderRecord:
        """Register pre-trade approved intent into CERBERUS with strict deduplication."""
        if self.has_unknown_risk_freeze:
            raise UnknownStateRiskFreezeError(
                "Order registration blocked: system is under UNKNOWN state risk freeze"
            )

        key = approved_intent.intent.idempotency_key
        if key in self._active_idempotency_keys:
            existing_id = self._active_idempotency_keys[key]
            existing_order = self._orders_by_id[existing_id]
            raise IdempotencyDuplicateError(
                f"Duplicate order intent with key {key} already exists in state "
                f"{existing_order.current_state.value}"
            )

        order_id = uuid4()
        client_order_id = f"ord_{key[:24]}"

        record = CerberusOrderRecord(
            order_id=order_id,
            approved_intent=approved_intent,
            client_order_id=client_order_id,
            current_state=OrderExecutionState.CREATED,
        )
        record.transition_to(
            OrderExecutionState.RISK_VALIDATED, reason="Fortress signature validated"
        )

        self._orders_by_id[order_id] = record
        self._orders_by_client_id[client_order_id] = record
        self._active_idempotency_keys[key] = order_id

        return record

    def mark_submitted(self, order_id: UUID) -> CerberusOrderRecord:
        """Mark order dispatched to broker transport."""
        record = self._orders_by_id[order_id]
        record.transition_to(OrderExecutionState.SUBMITTED, reason="Dispatched to broker")
        return record

    def handle_acknowledgement(self, order_id: UUID, broker_order_id: str) -> CerberusOrderRecord:
        """Record broker acknowledgement."""
        record = self._orders_by_id[order_id]
        record.broker_order_id = broker_order_id
        record.transition_to(
            OrderExecutionState.ACKNOWLEDGED, reason=f"Acknowledged by broker ID {broker_order_id}"
        )
        return record

    def handle_fill(
        self,
        order_id: UUID,
        fill_id: str,
        fill_price: Decimal,
        fill_qty: Decimal,
        fee: Decimal,
        fee_currency: str,
    ) -> CerberusOrderRecord:
        """Process execution fill event from broker."""
        record = self._orders_by_id[order_id]
        fill = ExecutionFillEvent(
            fill_id=fill_id,
            order_id=order_id,
            client_order_id=record.client_order_id,
            timestamp=record.approved_intent.evaluation_timestamp,
            price=fill_price,
            quantity=fill_qty,
            fee=fee,
            fee_currency=fee_currency,
        )
        record.fills.append(fill)
        record.filled_quantity += fill_qty
        record.cumulative_quote_volume += fill_price * fill_qty
        record.cumulative_fees += fee

        if record.filled_quantity >= record.approved_intent.intent.quantity:
            record.transition_to(OrderExecutionState.FILLED, reason="Total quantity filled")
            # Clear active idempotency lock on terminal completion
            self._active_idempotency_keys.pop(record.idempotency_key, None)
        else:
            record.transition_to(
                OrderExecutionState.PARTIALLY_FILLED, reason="Partial fill processed"
            )

        return record

    def flag_unknown_state(
        self, order_id: UUID, reason: str = "Network timeout"
    ) -> CerberusOrderRecord:
        """Flag order as UNKNOWN upon transport or socket drop and freeze risk."""
        record = self._orders_by_id[order_id]
        prior_state = record.current_state
        record.transition_to(OrderExecutionState.UNKNOWN, reason=reason)
        if prior_state != OrderExecutionState.UNKNOWN:
            self._in_flight_unknown_count += 1
        return record

    def reconcile_unknown_order(
        self,
        order_id: UUID,
        broker_found: bool,
        resolved_broker_state: OrderExecutionState | None = None,
        broker_order_id: str | None = None,
    ) -> ReconciliationEvent:
        """Execute out-of-band active reconciliation probe to unfreeze UNKNOWN state."""
        record = self._orders_by_id[order_id]
        prior = record.current_state

        if prior != OrderExecutionState.UNKNOWN:
            raise RuntimeError(f"Order {order_id} is not in UNKNOWN state")

        if broker_found and resolved_broker_state is not None:
            if broker_order_id:
                record.broker_order_id = broker_order_id
            record.transition_to(
                resolved_broker_state, reason="Reconciled from out-of-band broker query"
            )
            final_state = resolved_broker_state
            if resolved_broker_state in (OrderExecutionState.FILLED, OrderExecutionState.REJECTED):
                self._active_idempotency_keys.pop(record.idempotency_key, None)
        else:
            record.transition_to(
                OrderExecutionState.CANCELLED_UNKNOWN, reason="Order definitely not found at broker"
            )
            final_state = OrderExecutionState.CANCELLED_UNKNOWN
            self._active_idempotency_keys.pop(record.idempotency_key, None)

        self._in_flight_unknown_count = max(0, self._in_flight_unknown_count - 1)

        recon_event = ReconciliationEvent(
            reconciliation_id=uuid4(),
            order_id=order_id,
            client_order_id=record.client_order_id,
            prior_state=prior,
            resolved_state=final_state,
            broker_found=broker_found,
            details="Active REST out-of-band reconciliation successful",
        )
        self._reconciliation_log.append(recon_event)
        return recon_event
