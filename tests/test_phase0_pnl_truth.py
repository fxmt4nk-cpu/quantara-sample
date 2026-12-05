"""Phase 0 tests: fill realism, per-instrument cost model, JPY fee conversion, reconciliation, and grading."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from quantara.accounts.reconciliation import AccountReconciler
from quantara.analytics.option_b_statistics import (
    OptionBTradeRecord,
    evaluate_option_b_strategy_trades,
)
from quantara.cerberus.adapters.protocol import BrokerOrderState
from quantara.cerberus.adapters.simulated import (
    SimulatedExecutionConfig,
    SimulatedPaperAdapter,
)
from quantara.fortress.types import (
    ApprovedOrderIntent,
    OrderIntent,
    OrderSide,
    OrderType,
    TimeInForce,
)
from quantara.market_data.currency import compute_instrument_execution_cost
from quantara.trading.cutover import LIVE_FEED_CUTOVER_TIMESTAMP
from quantara.trading.types import compute_evidence_grade


def _make_intent(instrument_id: UUID, side: OrderSide, qty: Decimal) -> ApprovedOrderIntent:
    now = datetime.now(UTC)
    intent = OrderIntent.create(
        intent_id=uuid4(),
        strategy_id=uuid4(),
        strategy_version="1.0.0",
        account_id=uuid4(),
        instrument_id=instrument_id,
        side=side,
        order_type=OrderType.MARKET,
        quantity=qty,
        limit_price=None,
        time_in_force=TimeInForce.IOC,
        signal_timestamp=now,
        market_state_id="ms_test",
        feature_context_version="fc_v1",
        bar_start_ns=int(now.timestamp() * 1e9),
    )
    return ApprovedOrderIntent.stamp(
        intent=intent,
        evaluation_id=uuid4(),
        policy_version="test_v1",
    )


@pytest.mark.asyncio
async def test_fx_full_fill_and_5_decimal_tick_without_volume_truncation() -> None:
    adapter = SimulatedPaperAdapter()
    inst_id = uuid4()
    adapter.set_market_quote(
        "GBP/USD",
        bid_price=Decimal("1.30123"),
        ask_price=Decimal("1.30135"),
        bar_volume=Decimal("1757"),  # MT5 tick count must not truncate FX size
        atr=Decimal("0.0012"),
        instrument_id=inst_id,
        quote_source="live_bridge",
    )
    ack = await adapter.submit_order(_make_intent(inst_id, OrderSide.BUY, Decimal("18952.14")))
    assert ack.state == BrokerOrderState.FILLED

    status = await adapter.query_order(ack.client_order_id)
    assert status.filled_qty == Decimal("18952.14")
    assert status.remaining_qty == Decimal("0")
    assert status.avg_fill_price is not None
    # Must preserve 5-decimal FX precision rather than rounding to 1.3000
    assert status.avg_fill_price != Decimal("1.30")
    assert status.avg_fill_price > Decimal("1.30135")
    assert status.fee_currency == "USD"


@pytest.mark.asyncio
async def test_reject_stale_and_placeholder_quotes_fail_closed() -> None:
    cfg = SimulatedExecutionConfig(enforce_fresh_quotes=True, max_quote_age_seconds=60.0)
    adapter = SimulatedPaperAdapter(config=cfg)
    inst_id = uuid4()

    stale_ts = datetime.now(UTC) - timedelta(seconds=120)
    adapter.set_market_quote(
        "EUR/USD",
        bid_price=Decimal("1.10000"),
        ask_price=Decimal("1.10010"),
        bar_volume=Decimal("1000"),
        instrument_id=inst_id,
        timestamp=stale_ts,
        quote_source="live_bridge",
    )
    stale_ack = await adapter.submit_order(_make_intent(inst_id, OrderSide.BUY, Decimal("1000")))
    assert stale_ack.state == BrokerOrderState.REJECTED
    assert stale_ack.message is not None and "Stale market quote" in stale_ack.message

    adapter.set_market_quote(
        "EUR/USD",
        bid_price=Decimal("1.10000"),
        ask_price=Decimal("1.10010"),
        bar_volume=Decimal("1000"),
        instrument_id=inst_id,
        quote_source="placeholder",
        is_placeholder=True,
    )
    ph_ack = await adapter.submit_order(_make_intent(inst_id, OrderSide.BUY, Decimal("1000")))
    assert ph_ack.state == BrokerOrderState.REJECTED
    assert ph_ack.message is not None and "placeholder" in ph_ack.message.lower()


@pytest.mark.asyncio
async def test_reject_underfill_when_bar_volume_cap_enabled() -> None:
    cfg = SimulatedExecutionConfig(use_bar_volume_cap=True, min_fill_ratio=Decimal("1.0"))
    adapter = SimulatedPaperAdapter(config=cfg)
    inst_id = uuid4()
    adapter.set_market_quote(
        "EUR/USD",
        bid_price=Decimal("1.10000"),
        ask_price=Decimal("1.10010"),
        bar_volume=Decimal("1000"),  # 5% = 50 < 1000 requested
        instrument_id=inst_id,
        quote_source="live_bridge",
    )
    ack = await adapter.submit_order(_make_intent(inst_id, OrderSide.BUY, Decimal("1000")))
    assert ack.state == BrokerOrderState.REJECTED
    assert ack.message is not None and "Fill ratio" in ack.message


@pytest.mark.asyncio
async def test_usdjpy_fee_converted_from_jpy_to_usd() -> None:
    quotes = {"USD/JPY": Decimal("150.00")}
    fee_jpy, fee_usd = compute_instrument_execution_cost(
        symbol="USD/JPY",
        fill_qty=Decimal("10000"),
        fill_price=Decimal("150.00"),
        account_currency="USD",
        market_quotes=quotes,
    )
    # 10,000 * 150 = 1,500,000 JPY notional; 0.35 bps = 52.5 JPY; 52.5 / 150 = 0.35 USD
    assert fee_jpy == Decimal("52.500000")
    assert fee_usd == Decimal("0.35")

    adapter = SimulatedPaperAdapter()
    inst_id = uuid4()
    adapter.set_market_quote(
        "USD/JPY",
        bid_price=Decimal("149.990"),
        ask_price=Decimal("150.010"),
        bar_volume=Decimal("5000"),
        instrument_id=inst_id,
        quote_source="live_bridge",
    )
    ack = await adapter.submit_order(_make_intent(inst_id, OrderSide.BUY, Decimal("10000")))
    assert ack.state == BrokerOrderState.FILLED
    status = await adapter.query_order(ack.client_order_id)
    assert status.fee_currency == "USD"
    # Must be ~$0.35 USD, NOT ~$52.50 JPY treated as USD
    assert status.fees < Decimal("1.00")


def test_ledger_reconciliation_pass_and_fail() -> None:
    reconciler = AccountReconciler(max_allowed_balance_drift=Decimal("0.01"))
    aid = uuid4()

    ok = reconciler.reconcile_ledger(
        account_id=aid,
        opening_balance=Decimal("100000.00"),
        net_realized_pnl=Decimal("250.00"),
        unrealized_pnl=Decimal("50.00"),
        open_fees=Decimal("5.00"),
        reported_cash_balance=Decimal("100245.00"),
        reported_equity=Decimal("100295.00"),
    )
    assert ok.is_reconciled is True
    assert ok.ledger_flag == "CLEAN"

    bad = reconciler.reconcile_ledger(
        account_id=aid,
        opening_balance=Decimal("100000.00"),
        net_realized_pnl=Decimal("-772.98"),
        unrealized_pnl=Decimal("-12.54"),
        open_fees=Decimal("0.00"),
        reported_cash_balance=Decimal("100070.41"),
        reported_equity=Decimal("100057.87"),
    )
    assert bad.is_reconciled is False
    assert bad.ledger_flag == "LEDGER_UNRECONCILED"
    assert bad.cash_drift > Decimal("800")


def test_evidence_grading_and_grade_a_only_option_b() -> None:
    cutover = datetime(2026, 12, 4, 12, 45, tzinfo=UTC)
    assert (
        compute_evidence_grade(
            data_mode="LIVE_FEED",
            filled_at=cutover + timedelta(minutes=1),
            fix_effective_at=cutover,
        )
        == "A"
    )
    assert (
        compute_evidence_grade(
            data_mode="LIVE_FEED",
            has_quality_flag=True,
            filled_at=cutover + timedelta(minutes=1),
            fix_effective_at=cutover,
        )
        == "B"
    )
    assert (
        compute_evidence_grade(
            data_mode="HISTORICAL_REPLAY",
            filled_at=cutover + timedelta(minutes=1),
            fix_effective_at=cutover,
        )
        == "C"
    )
    assert (
        compute_evidence_grade(
            data_mode="LIVE_FEED",
            filled_at=cutover - timedelta(minutes=1),
            fix_effective_at=cutover,
        )
        == "X"
    )

    base_ts = max(LIVE_FEED_CUTOVER_TIMESTAMP, cutover) + timedelta(hours=1)
    trades = []
    for i in range(30):
        # 29 grade A, 1 grade C, 1 grade X -> only 29 live trades counted -> fails N >= 30
        grade = "C" if i == 0 else "A"
        trades.append(
            OptionBTradeRecord(
                strategy_id="s1",
                realized_pnl=Decimal("100.00"),
                net_pnl=Decimal("95.00"),
                filled_at=base_ts + timedelta(days=i),
                data_mode="LIVE_FEED",
                decision_bar_close_at=base_ts + timedelta(days=i) - timedelta(seconds=10),
                broker_tick_at=base_ts + timedelta(days=i),
                evidence_grade=grade,
            )
        )
    res = evaluate_option_b_strategy_trades("s1", trades)
    assert res.live_trades_count == 29
    assert res.passed is False
    assert res.net_realized_pnl == Decimal("29") * Decimal("95.00")
