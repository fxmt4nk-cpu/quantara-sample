"""Tests for CERBERUS Execution Gateway, State Machine & Idempotency (Phase 6 M4)."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from quantara.cerberus.gateway import CerberusGateway
from quantara.cerberus.types import (
    IdempotencyDuplicateError,
    InvalidStateTransitionError,
    OrderExecutionState,
    UnknownStateRiskFreezeError,
)
from quantara.fortress.types import (
    ApprovedOrderIntent,
    OrderIntent,
    OrderSide,
    OrderType,
    TimeInForce,
)


def _make_approved_intent(
    *,
    quantity: Decimal = Decimal("1.0"),
    limit_price: Decimal = Decimal("50000.00"),
    bar_start_ns: int = 1_000_000_000,
) -> ApprovedOrderIntent:
    intent = OrderIntent.create(
        intent_id=uuid4(),
        strategy_id=uuid4(),
        strategy_version="test@1.0",
        account_id=uuid4(),
        instrument_id=UUID("11111111-1111-4111-8111-111111111111"),
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=quantity,
        limit_price=limit_price,
        time_in_force=TimeInForce.GTC,
        signal_timestamp=datetime.now(UTC),
        market_state_id="state_hash_123",
        feature_context_version="feat.v1",
        bar_start_ns=bar_start_ns,
    )
    return ApprovedOrderIntent.stamp(
        intent=intent,
        evaluation_id=uuid4(),
        policy_version="fortress.v1.0",
    )


def test_cerberus_order_lifecycle_fill() -> None:
    gateway = CerberusGateway()
    approved = _make_approved_intent(quantity=Decimal("2.0"))

    # Register
    record = gateway.register_intent(approved)
    assert record.current_state == OrderExecutionState.RISK_VALIDATED
    assert record.remaining_quantity == Decimal("2.0")

    # Submit
    gateway.mark_submitted(record.order_id)
    assert record.current_state == OrderExecutionState.SUBMITTED

    # Acknowledge
    gateway.handle_acknowledgement(record.order_id, broker_order_id="broker_ord_99")
    assert record.current_state == OrderExecutionState.ACKNOWLEDGED
    assert record.broker_order_id == "broker_ord_99"

    # Partial Fill
    gateway.handle_fill(
        record.order_id,
        fill_id="fill_1",
        fill_price=Decimal("50000.00"),
        fill_qty=Decimal("1.0"),
        fee=Decimal("5.0"),
        fee_currency="USD",
    )
    assert record.current_state == OrderExecutionState.PARTIALLY_FILLED
    assert record.filled_quantity == Decimal("1.0")
    assert record.remaining_quantity == Decimal("1.0")

    # Complete Fill
    gateway.handle_fill(
        record.order_id,
        fill_id="fill_2",
        fill_price=Decimal("50000.00"),
        fill_qty=Decimal("1.0"),
        fee=Decimal("5.0"),
        fee_currency="USD",
    )
    assert record.current_state == OrderExecutionState.FILLED
    assert record.filled_quantity == Decimal("2.0")
    assert record.remaining_quantity == Decimal("0")


def test_cerberus_blocks_idempotent_duplicate() -> None:
    gateway = CerberusGateway()
    approved = _make_approved_intent()

    # First registration passes
    gateway.register_intent(approved)

    # Second submission with same idempotency key fails closed
    with pytest.raises(IdempotencyDuplicateError, match="Duplicate order intent"):
        gateway.register_intent(approved)


def test_cerberus_unknown_state_freezes_subsequent_risk_and_reconciles() -> None:
    gateway = CerberusGateway()
    app1 = _make_approved_intent(bar_start_ns=1_000_000_000)
    app2 = _make_approved_intent(bar_start_ns=2_000_000_000)

    rec1 = gateway.register_intent(app1)
    gateway.mark_submitted(rec1.order_id)

    # Transport timeout -> flag UNKNOWN
    gateway.flag_unknown_state(rec1.order_id, reason="Gateway socket drop")
    assert rec1.current_state == OrderExecutionState.UNKNOWN
    assert gateway.has_unknown_risk_freeze is True

    # Subsequent intent blocked by risk freeze
    with pytest.raises(UnknownStateRiskFreezeError, match="risk freeze"):
        gateway.register_intent(app2)

    # Reconcile via out-of-band probe (Order found at broker as FILLED)
    recon_event = gateway.reconcile_unknown_order(
        rec1.order_id,
        broker_found=True,
        resolved_broker_state=OrderExecutionState.FILLED,
        broker_order_id="broker_recon_101",
    )
    assert recon_event.broker_found is True
    assert rec1.current_state == OrderExecutionState.FILLED
    assert gateway.has_unknown_risk_freeze is False

    # Now second intent is allowed
    rec2 = gateway.register_intent(app2)
    assert rec2.current_state == OrderExecutionState.RISK_VALIDATED


def test_invalid_state_transition_fails_closed() -> None:
    gateway = CerberusGateway()
    approved = _make_approved_intent()
    record = gateway.register_intent(approved)

    # Cannot jump directly from RISK_VALIDATED to FILLED without SUBMITTED
    with pytest.raises(InvalidStateTransitionError, match="Invalid transition"):
        record.transition_to(OrderExecutionState.FILLED)
