"""Verification tests for Phase 7 Milestone M2 (cTrader Live Adapter)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

from pydantic import SecretStr

from quantara.cerberus.adapters import (
    BrokerAdapter,
    BrokerOrderState,
    CTraderAdapter,
    CTraderAdapterConfig,
)
from quantara.cerberus.adapters.ctrader import (
    PROTO_OA_NEW_ORDER_REQ,
    MockCTraderTransport,
)
from quantara.fortress.types import (
    ApprovedOrderIntent,
    OrderIntent,
    OrderSide,
    OrderType,
    TimeInForce,
)


def _make_approved_intent(
    side: OrderSide = OrderSide.BUY,
    order_type: OrderType = OrderType.MARKET,
    quantity: Decimal = Decimal("1.0"),
    limit_price: Decimal | None = None,
) -> ApprovedOrderIntent:
    intent = OrderIntent.create(
        intent_id=uuid4(),
        strategy_id=uuid4(),
        strategy_version="v1.0.0",
        account_id=uuid4(),
        instrument_id=uuid4(),
        side=side,
        order_type=order_type,
        quantity=quantity,
        limit_price=limit_price,
        time_in_force=TimeInForce.GTC if order_type == OrderType.LIMIT else TimeInForce.IOC,
        signal_timestamp=datetime.now(UTC),
        market_state_id="ms_test_ctrader_m2",
        feature_context_version="fc_v1",
        bar_start_ns=1_700_000_000_000_000_000,
    )
    return ApprovedOrderIntent.stamp(
        intent=intent,
        evaluation_id=uuid4(),
        policy_version="fortress.v1.0",
    )


def test_ctrader_adapter_satisfies_protocol() -> None:
    adapter = CTraderAdapter()
    assert isinstance(adapter, BrokerAdapter)


def test_ctrader_authentication_and_heartbeat() -> None:
    async def _test() -> None:
        transport = MockCTraderTransport()
        config = CTraderAdapterConfig(
            client_id=SecretStr("test_client_id"),
            client_secret=SecretStr("test_secret"),
            access_token=SecretStr("test_token"),
            account_id=9876543,
        )
        adapter = CTraderAdapter(config=config, transport=transport)

        # Before connect
        assert not transport.is_connected()
        assert not transport.is_app_authenticated
        assert not transport.is_account_authenticated

        # Ensure authenticated establishes connection and authenticates
        await adapter.ensure_authenticated()
        assert transport.is_connected()
        assert transport.is_app_authenticated
        assert transport.is_account_authenticated

        # Verify heartbeat keeps connection alive
        heartbeat_ok = await adapter.send_heartbeat()
        assert heartbeat_ok is True

    asyncio.run(_test())


def test_ctrader_market_order_submission() -> None:
    async def _test() -> None:
        transport = MockCTraderTransport()
        adapter = CTraderAdapter(transport=transport)

        intent = _make_approved_intent(
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("2.5"),
        )
        ack = await adapter.submit_order(intent)

        assert ack.state == BrokerOrderState.FILLED
        assert ack.client_order_id.startswith("ct_")
        assert "ct_ord_" in ack.broker_order_id

        # Query order status
        status = await adapter.query_order(ack.client_order_id)
        assert status.state == BrokerOrderState.FILLED
        assert status.quantity == Decimal("2.5")
        assert status.filled_qty == Decimal("2.5")
        assert status.remaining_qty == Decimal("0")
        assert status.avg_fill_price is not None

    asyncio.run(_test())


def test_ctrader_limit_order_submission_and_cancellation() -> None:
    async def _test() -> None:
        transport = MockCTraderTransport()
        adapter = CTraderAdapter(transport=transport)

        intent = _make_approved_intent(
            side=OrderSide.SELL,
            order_type=OrderType.LIMIT,
            quantity=Decimal("1.0"),
            limit_price=Decimal("67500.50"),
        )
        ack = await adapter.submit_order(intent)

        assert ack.state == BrokerOrderState.OPEN

        status = await adapter.query_order(ack.client_order_id)
        assert status.state == BrokerOrderState.OPEN
        assert status.quantity == Decimal("1.0")
        assert status.avg_fill_price == Decimal("67500.50")

        # Cancel the open limit order
        cancel_ack = await adapter.cancel_order(ack.client_order_id)
        assert cancel_ack.cancelled is True

        # Query updated status
        status_after = await adapter.query_order(ack.client_order_id)
        assert status_after.state == BrokerOrderState.CANCELLED

    asyncio.run(_test())


def test_ctrader_fail_closed_unknown_on_network_timeout() -> None:
    async def _test() -> None:
        transport = MockCTraderTransport()
        # Inject simulated timeout on order dispatch
        transport.raise_timeout_on_types.add(PROTO_OA_NEW_ORDER_REQ)
        adapter = CTraderAdapter(transport=transport)

        intent = _make_approved_intent(
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("0.5"),
        )
        ack = await adapter.submit_order(intent)

        # Indeterminate state strictly maps to UNKNOWN fail-closed
        assert ack.state == BrokerOrderState.UNKNOWN
        assert ack.broker_order_id == "unknown_network_pending"
        assert "Network error" in (ack.message or "")

    asyncio.run(_test())


def test_ctrader_fail_closed_unknown_on_connection_reset() -> None:
    async def _test() -> None:
        transport = MockCTraderTransport()
        # Inject simulated connection reset on order dispatch
        transport.raise_connection_error_on_types.add(PROTO_OA_NEW_ORDER_REQ)
        adapter = CTraderAdapter(transport=transport)

        intent = _make_approved_intent(
            side=OrderSide.SELL,
            order_type=OrderType.MARKET,
            quantity=Decimal("0.5"),
        )
        ack = await adapter.submit_order(intent)

        assert ack.state == BrokerOrderState.UNKNOWN
        assert ack.broker_order_id == "unknown_network_pending"

    asyncio.run(_test())


def test_ctrader_balances_and_positions() -> None:
    async def _test() -> None:
        transport = MockCTraderTransport(
            balance_usd=Decimal("25000.00"),
            positions=[
                {
                    "symbolName": "BTCUSD",
                    "volume": 200000,  # 2.0 lots
                    "price": "64000.00",
                    "currentPrice": "64500.00",
                    "unrealizedPnl": "1000.00",
                }
            ],
        )
        adapter = CTraderAdapter(transport=transport)

        balances = await adapter.fetch_account_balances()
        assert len(balances) == 1
        assert balances[0].currency == "USD"
        assert balances[0].total == Decimal("25000.00")
        assert balances[0].available == Decimal("25000.00")

        positions = await adapter.fetch_open_positions()
        assert len(positions) == 1
        assert positions[0].symbol == "BTCUSD"
        assert positions[0].quantity == Decimal("2.0")
        assert positions[0].entry_price == Decimal("64000.00")
        assert positions[0].current_price == Decimal("64500.00")
        assert positions[0].unrealized_pnl == Decimal("1000.00")

    asyncio.run(_test())
