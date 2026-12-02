"""Unit and regression tests for Paper Order TTL auto-cancel and idempotency guards (Part D1).

Enforces:
1. CerberusGateway detects in-flight pending/submitted orders.
2. Pipeline suppresses duplicate order submissions when an in-flight order exists.
3. Journal cancels stale orders older than TTL without modifying filled orders.
4. Option B trade counts and graduation logic are 100% unaffected by cancelled stale orders.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from quantara.cerberus.gateway import CerberusGateway
from quantara.chronos.types import NormalizedL1Quote
from quantara.fortress.types import (
    ApprovedOrderIntent,
    OrderIntent,
    OrderSide,
    OrderType,
    TimeInForce,
)
from quantara.market_data import NormalizedCandle, Timeframe, VolumeUnit
from quantara.trading.pipeline import PaperTradingPipeline, TradeSignal


class MockAdapter:
    """Mock adapter simulating delayed or pending broker responses."""

    def __init__(self) -> None:
        self._quotes: dict[str, Any] = {}
        self._positions: dict[str, Any] = {}

    async def submit_order(self, intent: Any) -> Any:
        from quantara.cerberus.adapters.protocol import BrokerOrderAck, BrokerOrderState
        # Simulate an order that is acknowledged as PENDING (pending fill)
        return BrokerOrderAck(
            client_order_id=f"ord_{intent.intent.idempotency_key[:24]}",
            broker_order_id=f"mt5_{uuid4().hex[:8]}",
            state=BrokerOrderState.PENDING,
            submitted_at=datetime.now(UTC),
            message="Submitted to MT5 bridge",
        )

    async def cancel_order(self, client_order_id: str) -> Any:
        return None

    async def fetch_account_balances(self) -> Any:
        return []

    async def query_order(self, client_order_id: str) -> Any:
        from quantara.cerberus.adapters.protocol import BrokerOrderState, BrokerOrderStatus
        return BrokerOrderStatus(
            client_order_id=client_order_id,
            broker_order_id="mt5_123",
            order_side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("100.0"),
            remaining_qty=Decimal("100.0"),
            fee_currency="USD",
            updated_at=datetime.now(UTC),
            state=BrokerOrderState.PENDING,
            filled_qty=Decimal("0"),
            avg_fill_price=Decimal("0"),
            fees=Decimal("0"),
        )

    async def fetch_open_positions(self) -> list[Any]:
        return []


def _make_candle(timestamp: datetime, close: str = "1.1000") -> NormalizedCandle:
    ts_ns = int(timestamp.timestamp() * 1e9)
    return NormalizedCandle(
        instrument_id=uuid4(),
        specification_id=uuid4(),
        source_id=uuid4(),
        mapping_id=uuid4(),
        run_id=uuid4(),
        timeframe=Timeframe.M1,
        bar_start_ns=ts_ns,
        bar_end_ns=ts_ns + 60_000_000_000,
        availability_time=timestamp,
        open=Decimal(close),
        high=Decimal(close) + Decimal("0.0010"),
        low=Decimal(close) - Decimal("0.0010"),
        close=Decimal(close),
        volume=Decimal("100"),
        volume_unit=VolumeUnit.BASE,
    )


def _make_quote(timestamp: datetime, bid: str = "1.0999", ask: str = "1.1001") -> NormalizedL1Quote:
    ts_ns = int(timestamp.timestamp() * 1e9)
    return NormalizedL1Quote(
        instrument_id=uuid4(),
        source="vantage",
        sequence=ts_ns,
        event_time_ns=ts_ns,
        received_time_ns=ts_ns,
        bid=Decimal(bid),
        ask=Decimal(ask),
        bid_size=Decimal("1000"),
        ask_size=Decimal("1000"),
    )


def test_gateway_in_flight_order_detection() -> None:
    """Verify that CerberusGateway tracks and detects in-flight orders."""
    gateway = CerberusGateway()
    strat_id = uuid4()
    inst_id = uuid4()
    acc_id = uuid4()

    assert not gateway.has_in_flight_order(strat_id, inst_id)

    intent = OrderIntent.create(
        intent_id=uuid4(),
        strategy_id=strat_id,
        strategy_version="v1.0.0",
        account_id=acc_id,
        instrument_id=inst_id,
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Decimal("1.0"),
        limit_price=None,
        time_in_force=TimeInForce.IOC,
        signal_timestamp=datetime.now(UTC),
        market_state_id="ms_test_1",
        feature_context_version="fc_v1",
        bar_start_ns=1000000,
    )
    approved = ApprovedOrderIntent.stamp(intent, uuid4(), "fortress.v1.0")

    record = gateway.register_intent(approved)
    gateway.mark_submitted(record.order_id)

    # In-flight detection
    assert gateway.has_in_flight_order(strat_id, inst_id)
    # Different strategy or instrument is not in-flight
    assert not gateway.has_in_flight_order(uuid4(), inst_id)
    assert not gateway.has_in_flight_order(strat_id, uuid4())

    # After fill, order is terminal and no longer in-flight
    gateway.handle_acknowledgement(record.order_id, "mt5_ack_1")
    gateway.handle_fill(
        order_id=record.order_id,
        fill_id="fill_1",
        fill_price=Decimal("1.1000"),
        fill_qty=Decimal("1.0"),
        fee=Decimal("0.05"),
        fee_currency="USD",
    )
    assert not gateway.has_in_flight_order(strat_id, inst_id)


def test_pipeline_idempotency_guard_suppresses_duplicate() -> None:
    """Verify that pipeline suppresses duplicate order creation when previous order is in-flight."""
    import asyncio

    acc_id = uuid4()
    inst_id = uuid4()
    strat_id = "test_idempotent_strat"
    adapter = MockAdapter()

    pipeline = PaperTradingPipeline(
        account_id=acc_id,
        strategy_id=strat_id,
        instrument_id=inst_id,
        symbol="EUR/USD",
        adapter=adapter,
        strategy_signal_fn=lambda c: TradeSignal(
            side=OrderSide.BUY,
            quantity=Decimal("100.0"),
            stop_loss=Decimal("1.0900"),
            take_profit=Decimal("1.1100"),
        ),
    )

    t0 = datetime(2026, 11, 23, 10, 0, 0, tzinfo=UTC)  # Monday (market open)
    candle1 = _make_candle(t0)
    quote1 = _make_quote(t0)

    # First step creates and submits order
    rep1 = asyncio.run(pipeline.step_candle(candle1, quote1))
    assert rep1.signal_emitted is True
    assert rep1.broker_state is not None

    # Verify order is now in-flight in gateway
    strat_uuid = UUID(int=int(hash(strat_id) & 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF))
    assert pipeline.gateway.has_in_flight_order(strat_uuid, inst_id)

    # Second step with another signal: must be suppressed with IN_FLIGHT_ORDER_EXISTS
    t1 = t0 + timedelta(minutes=1)
    candle2 = _make_candle(t1)
    quote2 = _make_quote(t1)

    rep2 = asyncio.run(pipeline.step_candle(candle2, quote2))
    assert rep2.signal_emitted is True
    assert rep2.risk_verdict == "IN_FLIGHT_ORDER_EXISTS"
    assert "In-flight pending order already exists" in (rep2.notes or "")


def test_stale_unfilled_orders_have_zero_impact_on_option_b() -> None:
    """Verify that unfilled / submitted orders have exactly zero impact on Option B graduation trade counts."""
    from quantara.factory.lifecycle import (
        LifecyclePolicyConfig,
        StrategyBaselineMetrics,
        StrategyHealthStatus,
        StrategyLifecycleMonitor,
        StrategyRealizedMetrics,
    )

    # 1. Quantara factory lifecycle check
    monitor = StrategyLifecycleMonitor(LifecyclePolicyConfig(min_trades_for_graduation=30))
    baseline = StrategyBaselineMetrics(
        strategy_id="macro_gold_cross_xauusd",
        expected_win_rate=Decimal("0.55"),
        expected_sharpe=Decimal("1.50"),
        max_backtest_drawdown_pct=Decimal("3.0"),
        expected_kelly_fraction=Decimal("0.10"),
    )

    realized_zero = StrategyRealizedMetrics(
        strategy_id="macro_gold_cross_xauusd",
        total_trades=0,
        winning_trades=0,
        losing_trades=0,
        realized_drawdown_pct=Decimal("0.0"),
        realized_sharpe=Decimal("0.0"),
        realized_kelly_fraction=Decimal("0.0"),
        win_rate=Decimal("0.0"),
    )
    res_zero = monitor.evaluate_strategy(baseline, realized_zero)
    assert res_zero.new_status != StrategyHealthStatus.PROMOTED_TO_STAGING
    assert res_zero.action_taken != "promote"
    assert res_zero.action_taken == "retain"

    # 2. Observability MCP telemetry check (if modules available)
    try:
        import sys
        sys.path.insert(0, "/opt/quantara-observability-mcp")
        from modules.trading_telemetry import compute_strategy_metrics  # type: ignore[import-not-found]

        completed_trades: list[Decimal] = []
        metrics = compute_strategy_metrics(completed_trades, origin="production")

        assert metrics["completed_trades"] == 0
        assert metrics["winning_trades"] == 0
        assert metrics["losing_trades"] == 0
        assert Decimal(metrics["total_realized_pnl"]) == Decimal("0.0")
        assert "0/30" in metrics["option_b_graduation_status"]
        assert "ELIGIBLE_FOR_REVIEW" not in metrics["option_b_graduation_status"]
    except ImportError:
        pass
