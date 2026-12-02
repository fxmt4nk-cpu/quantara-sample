"""Verification tests for MetaTrader 5 broker adapter (Vantage MT5 Integration)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import SecretStr

from quantara.cerberus.adapters import (
    BrokerAdapter,
    BrokerOrderState,
    MetaTrader5Adapter,
    MetaTrader5AdapterConfig,
    MockMT5Transport,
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
    quantity: Decimal = Decimal("0.10"),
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
        market_state_id="ms_test_mt5",
        feature_context_version="fc_v1",
        bar_start_ns=1_700_000_000_000_000_000,
    )
    return ApprovedOrderIntent.stamp(
        intent=intent,
        evaluation_id=uuid4(),
        policy_version="fortress.v1.0",
    )


def test_mt5_adapter_satisfies_protocol() -> None:
    adapter = MetaTrader5Adapter()
    assert isinstance(adapter, BrokerAdapter)


@pytest.mark.anyio
async def test_mt5_authentication() -> None:
    transport = MockMT5Transport()
    config = MetaTrader5AdapterConfig(
        account_id=987654,
        password=SecretStr("vantage_secret"),
        server="VantageInternational-Live",
    )
    adapter = MetaTrader5Adapter(config=config, transport=transport)

    assert not transport.is_authenticated
    await adapter.ensure_authenticated()
    assert transport.is_authenticated


@pytest.mark.anyio
async def test_mt5_market_order_submission() -> None:
    transport = MockMT5Transport()
    adapter = MetaTrader5Adapter(transport=transport)

    intent = _make_approved_intent(
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Decimal("0.50"),
    )
    ack = await adapter.submit_order(intent)

    assert ack.state == BrokerOrderState.FILLED
    assert ack.client_order_id.startswith("mt5_")
    assert "mt5_ticket_" in ack.broker_order_id


@pytest.mark.anyio
async def test_mt5_limit_order_submission_and_cancel() -> None:
    transport = MockMT5Transport()
    adapter = MetaTrader5Adapter(transport=transport)

    intent = _make_approved_intent(
        side=OrderSide.SELL,
        order_type=OrderType.LIMIT,
        quantity=Decimal("0.25"),
        limit_price=Decimal("67500.00"),
    )
    ack = await adapter.submit_order(intent)

    assert ack.state == BrokerOrderState.OPEN
    assert "mt5_ticket_" in ack.broker_order_id

    # Cancel open limit order
    cancel_ack = await adapter.cancel_order(ack.broker_order_id)
    assert cancel_ack.cancelled is True


@pytest.mark.anyio
async def test_mt5_fail_closed_unknown_on_network_timeout() -> None:
    transport = MockMT5Transport(raise_timeout=True)
    adapter = MetaTrader5Adapter(transport=transport)

    intent = _make_approved_intent(side=OrderSide.BUY, order_type=OrderType.MARKET)
    ack = await adapter.submit_order(intent)

    # Indeterminate state strictly maps to UNKNOWN fail-closed
    assert ack.state == BrokerOrderState.UNKNOWN
    assert ack.broker_order_id == "unknown_network_pending"


@pytest.mark.anyio
async def test_mt5_fail_closed_unknown_on_connection_reset() -> None:
    transport = MockMT5Transport(raise_connection_error=True)
    adapter = MetaTrader5Adapter(transport=transport)

    intent = _make_approved_intent(side=OrderSide.SELL, order_type=OrderType.MARKET)
    ack = await adapter.submit_order(intent)

    assert ack.state == BrokerOrderState.UNKNOWN
    assert ack.broker_order_id == "unknown_network_pending"


@pytest.mark.anyio
async def test_mt5_balances_and_positions() -> None:
    transport = MockMT5Transport(
        balance_usd=Decimal("50000.00"),
        positions=[
            {
                "ticket": 1234567,
                "symbol": "BTCUSD",
                "volume": 0.5,
                "price_open": 64000.00,
                "price_current": 65000.00,
                "profit": 500.00,
                "type": 0,  # BUY
                "comment": "mt5_pos_001",
            }
        ],
    )
    adapter = MetaTrader5Adapter(transport=transport)

    balances = await adapter.fetch_account_balances()
    assert len(balances) == 1
    assert balances[0].currency == "USD"
    assert balances[0].total == Decimal("50000.00")
    assert balances[0].available == Decimal("50000.00")

    positions = await adapter.fetch_open_positions()
    assert len(positions) == 1
    assert positions[0].symbol == "BTCUSD"
    assert positions[0].quantity == Decimal("0.5")
    assert positions[0].entry_price == Decimal("64000.0")
    assert positions[0].unrealized_pnl == Decimal("500.0")
