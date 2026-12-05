"""Verification tests for Phase 6 Milestone M5 (Broker Adapters & Execution Realism)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from quantara.cerberus.adapters import (
    BrokerAdapter,
    BrokerOrderState,
    CoinbaseSandboxAdapter,
    CoinbaseSandboxConfig,
    MockHttpTransport,
    SimulatedPaperAdapter,
)
from quantara.cerberus.adapters.simulated import SimulatedExecutionConfig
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
    bar_start_ns: int = 1_700_000_000_000_000_000,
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
        market_state_id="ms_test_state_123",
        feature_context_version="fc_v1",
        bar_start_ns=bar_start_ns,
    )
    return ApprovedOrderIntent.stamp(
        intent=intent,
        evaluation_id=uuid4(),
        policy_version="fortress.v1.0",
    )


class TestBrokerAdapterProtocolCompliance:
    """Ensure all adapters satisfy runtime Protocol check (ADR-25)."""

    def test_simulated_adapter_satisfies_protocol(self) -> None:
        adapter = SimulatedPaperAdapter(
            config=SimulatedExecutionConfig(
                use_bar_volume_cap=True,
                min_fill_ratio=Decimal("0.01"),
            )
        )
        assert isinstance(adapter, BrokerAdapter)

    def test_coinbase_sandbox_adapter_satisfies_protocol(self) -> None:
        adapter = CoinbaseSandboxAdapter()
        assert isinstance(adapter, BrokerAdapter)


class TestSimulatedPaperAdapterRealism:
    """Verify ADR-21 / ADR-14 execution realism models in SimulatedPaperAdapter."""

    @pytest.mark.anyio
    async def test_market_buy_spread_crossing_and_dimensional_slippage(self) -> None:
        adapter = SimulatedPaperAdapter(
            config=SimulatedExecutionConfig(
                use_bar_volume_cap=True,
                min_fill_ratio=Decimal("0.01"),
            )
        )
        # Set market quote: bid=100.00, ask=100.10, mid=100.05, bar_vol=1000.0, atr=2.00
        adapter.set_market_quote(
            symbol="BTC",
            bid_price=Decimal("100.00"),
            ask_price=Decimal("100.10"),
            bar_volume=Decimal("1000.0"),
            atr=Decimal("2.00"),
        )

        intent = _make_approved_intent(
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("2.0"),
        )
        ack = await adapter.submit_order(intent)

        assert ack.state == BrokerOrderState.FILLED
        client_oid = f"ord_{intent.intent.idempotency_key[:24]}"
        assert ack.client_order_id == client_oid

        status = await adapter.query_order(client_oid)
        assert status.state == BrokerOrderState.FILLED
        assert status.filled_qty == Decimal("2.0")
        assert status.avg_fill_price is not None
        # Must cross ask: fill_price >= ask (100.10)
        assert status.avg_fill_price >= Decimal("100.10")

        # Verify position and balance tracking
        positions = await adapter.fetch_open_positions()
        assert len(positions) == 1
        pos = positions[0]
        assert pos.symbol == "BTC"
        assert pos.quantity == Decimal("2.0")
        assert pos.entry_price == status.avg_fill_price

        balances = await adapter.fetch_account_balances()
        usd_balance = next(b for b in balances if b.currency == "USD")
        # Under institutional CFD margin accounting, total balance reflects equity (cash - fees + unrealized PnL), and margin is locked
        expected_equity = Decimal("100000.00") - status.fees + pos.unrealized_pnl
        assert usd_balance.total == expected_equity
        assert usd_balance.locked > Decimal("0")

    @pytest.mark.anyio
    async def test_market_sell_crosses_bid(self) -> None:
        adapter = SimulatedPaperAdapter(
            config=SimulatedExecutionConfig(
                use_bar_volume_cap=True,
                min_fill_ratio=Decimal("0.01"),
            )
        )
        adapter.set_market_quote(
            symbol="BTC",
            bid_price=Decimal("50000.00"),
            ask_price=Decimal("50010.00"),
            bar_volume=Decimal("500.0"),
            atr=Decimal("100.00"),
        )

        intent = _make_approved_intent(
            side=OrderSide.SELL,
            order_type=OrderType.MARKET,
            quantity=Decimal("1.5"),
            bar_start_ns=1_700_000_000_000_000_001,
        )
        ack = await adapter.submit_order(intent)
        assert ack.state == BrokerOrderState.FILLED

        status = await adapter.query_order(ack.client_order_id)
        assert status.avg_fill_price is not None
        # Sell crosses bid: fill_price <= bid (50000.00)
        assert status.avg_fill_price <= Decimal("50000.00")

    @pytest.mark.anyio
    async def test_volume_participation_cap_clips_order(self) -> None:
        """Volume participation capped at 5% of bar volume (ADR-14 / ADR-21)."""
        adapter = SimulatedPaperAdapter(
            config=SimulatedExecutionConfig(
                use_bar_volume_cap=True,
                min_fill_ratio=Decimal("0.01"),
            )
        )
        # Bar volume = 100.0 -> max allowed is 5.0
        adapter.set_market_quote(
            symbol="BTC",
            bid_price=Decimal("1000.00"),
            ask_price=Decimal("1001.00"),
            bar_volume=Decimal("100.0"),
            atr=Decimal("5.0"),
        )

        intent = _make_approved_intent(
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("20.0"),  # Exceeds 5.0 cap
            bar_start_ns=1_700_000_000_000_000_002,
        )
        ack = await adapter.submit_order(intent)

        # Order fills up to volume cap
        assert ack.state == BrokerOrderState.PARTIALLY_FILLED
        status = await adapter.query_order(ack.client_order_id)
        assert status.filled_qty == Decimal("5.0")
        assert status.remaining_qty == Decimal("15.0")

    @pytest.mark.anyio
    async def test_limit_order_queue_and_resting_fill(self) -> None:
        adapter = SimulatedPaperAdapter(
            config=SimulatedExecutionConfig(
                use_bar_volume_cap=True,
                min_fill_ratio=Decimal("0.01"),
            )
        )
        adapter.set_market_quote(
            symbol="BTC",
            bid_price=Decimal("40000.00"),
            ask_price=Decimal("40010.00"),
            bar_volume=Decimal("50.0"),
        )

        # Place BUY limit order at 39950.00 (below market ask)
        intent = _make_approved_intent(
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal("0.5"),
            limit_price=Decimal("39950.00"),
            bar_start_ns=1_700_000_000_000_000_003,
        )
        ack = await adapter.submit_order(intent)
        assert ack.state == BrokerOrderState.OPEN

        status = await adapter.query_order(ack.client_order_id)
        assert status.state == BrokerOrderState.OPEN
        assert status.filled_qty == Decimal("0")

        # Market moves down: ask drops to 39940.00, triggering fill
        adapter.on_market_event(
            symbol="BTC",
            current_bid=Decimal("39930.00"),
            current_ask=Decimal("39940.00"),
            traded_volume=Decimal("10.0"),
        )

        status_after = await adapter.query_order(ack.client_order_id)
        assert status_after.state == BrokerOrderState.FILLED
        assert status_after.filled_qty == Decimal("0.5")
        assert status_after.avg_fill_price == Decimal("39950.00")

    @pytest.mark.anyio
    async def test_order_cancellation(self) -> None:
        adapter = SimulatedPaperAdapter(
            config=SimulatedExecutionConfig(
                use_bar_volume_cap=True,
                min_fill_ratio=Decimal("0.01"),
            )
        )
        adapter.set_market_quote(
            symbol="BTC",
            bid_price=Decimal("100.00"),
            ask_price=Decimal("101.00"),
            bar_volume=Decimal("10.0"),
        )

        intent = _make_approved_intent(
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal("1.0"),
            limit_price=Decimal("90.00"),
            bar_start_ns=1_700_000_000_000_000_004,
        )
        ack = await adapter.submit_order(intent)
        assert ack.state == BrokerOrderState.OPEN

        cancel_ack = await adapter.cancel_order(ack.client_order_id)
        assert cancel_ack.cancelled is True

        status = await adapter.query_order(ack.client_order_id)
        assert status.state == BrokerOrderState.CANCELLED


class TestCoinbaseSandboxAdapter:
    """Verify Coinbase Sandbox adapter formatting, status mapping and error handling."""

    @pytest.mark.anyio
    async def test_submit_order_formats_payload_and_headers(self) -> None:
        transport = MockHttpTransport()
        adapter = CoinbaseSandboxAdapter(
            config=CoinbaseSandboxConfig(api_key="my_key", api_secret="my_secret"),
            transport=transport,
        )

        intent = _make_approved_intent(
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("0.25"),
            bar_start_ns=1_700_000_000_000_000_005,
        )
        ack = await adapter.submit_order(intent)

        assert ack.state == BrokerOrderState.OPEN
        assert len(transport.calls) == 1
        method, url, headers, body = transport.calls[0]
        assert method == "POST"
        assert "/api/v3/brokerage/orders" in url
        assert headers["CB-ACCESS-KEY"] == "my_key"
        assert "CB-ACCESS-SIGN" in headers
        assert "CB-ACCESS-TIMESTAMP" in headers

    @pytest.mark.anyio
    async def test_network_timeout_returns_unknown_state(self) -> None:
        """Transport timeout triggers fail-closed UNKNOWN state (ADR-20 / ADR-25)."""
        transport = MockHttpTransport()
        transport.raise_timeout_on_paths.add("/orders")
        adapter = CoinbaseSandboxAdapter(transport=transport)

        intent = _make_approved_intent(
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("1.0"),
            bar_start_ns=1_700_000_000_000_000_006,
        )
        ack = await adapter.submit_order(intent)
        # Network ambiguity maps to UNKNOWN to trigger CERBERUS risk freeze
        assert ack.state == BrokerOrderState.UNKNOWN

    @pytest.mark.anyio
    async def test_query_balances_exact_decimals(self) -> None:
        transport = MockHttpTransport()
        adapter = CoinbaseSandboxAdapter(transport=transport)

        balances = await adapter.fetch_account_balances()
        assert len(balances) == 2
        usd = next(b for b in balances if b.currency == "USD")
        assert usd.total == Decimal("50000.00")
        assert isinstance(usd.total, Decimal)
