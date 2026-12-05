"""Phase 5 end-to-end verification of the accountability, attribution, and learning chain."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from quantara.accounts.reconciliation import AccountReconciler
from quantara.analytics.pnl_attribution import attribute_execution
from quantara.cerberus.adapters.protocol import BrokerOrderState
from quantara.cerberus.adapters.simulated import SimulatedPaperAdapter
from quantara.factory.hermes_context import (
    HARD_LIMITS,
    LIVE_SUPPORTED_UNIVERSE,
    HermesLiveStateSnapshot,
    format_hermes_prompt_context,
)
from quantara.factory.live_learning import summarize_live_lessons
from quantara.fortress.types import (
    ApprovedOrderIntent,
    OrderIntent,
    OrderSide,
    OrderType,
    TimeInForce,
)
from quantara.trading.accountability import (
    TradeDecisionRecord,
    build_trade_decision_payload,
    compute_decision_sha256,
    normalize_exit_reason_code,
)


@pytest.mark.asyncio
async def test_end_to_end_accountability_attribution_learning_chain() -> None:
    adapter = SimulatedPaperAdapter()
    inst_id = uuid4()
    account_id = uuid4()
    now = datetime.now(UTC)

    adapter.set_market_quote(
        "USD/JPY",
        bid_price=Decimal("150.000"),
        ask_price=Decimal("150.010"),
        bar_volume=Decimal("1000"),
        instrument_id=inst_id,
        quote_source="live_bridge",
    )

    intent = OrderIntent.create(
        intent_id=uuid4(),
        strategy_id=uuid4(),
        strategy_version="1.0.0",
        account_id=account_id,
        instrument_id=inst_id,
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Decimal("10000"),
        limit_price=None,
        time_in_force=TimeInForce.IOC,
        signal_timestamp=now,
        market_state_id="ms_e2e",
        feature_context_version="fc_v1",
        bar_start_ns=int(now.timestamp() * 1e9),
    )
    approved = ApprovedOrderIntent.stamp(
        intent=intent,
        evaluation_id=uuid4(),
        policy_version="fortress.v1",
    )

    payload = build_trade_decision_payload(
        client_order_id=f"ord_{intent.idempotency_key[:24]}",
        order_id=uuid4(),
        strategy_id="e2e_usdjpy_strat",
        account_id=account_id,
        symbol="USD/JPY",
        side="buy",
        decision_bar_close_at=now,
        data_mode="LIVE_FEED",
        decision_reason="E2E test signal",
    )
    decision = TradeDecisionRecord.from_payload(payload)
    assert decision.decision_sha256 == compute_decision_sha256(payload)

    ack = await adapter.submit_order(approved)
    assert ack.state == BrokerOrderState.FILLED
    status = await adapter.query_order(ack.client_order_id)
    assert status.fee_currency == "USD"
    entry_fee = status.fees

    exit_code = normalize_exit_reason_code("TAKE_PROFIT")
    assert exit_code == "TAKE_PROFIT"
    attr = attribute_execution(
        fill_id="e2e_exit",
        strategy_id="e2e_usdjpy_strat",
        symbol="USD/JPY",
        side="sell",
        filled_at=now,
        data_mode="LIVE_FEED",
        evidence_grade="A",
        exit_reason_code=exit_code,
        gross_pnl=Decimal("25.00"),
        entry_fee=entry_fee,
        exit_fee=entry_fee,
    )
    assert attr.net_pnl == Decimal("25.00") - (entry_fee * Decimal("2"))

    reconciler = AccountReconciler()
    rec = reconciler.reconcile_ledger(
        account_id=account_id,
        opening_balance=Decimal("100000.00"),
        net_realized_pnl=attr.net_pnl,
        unrealized_pnl=Decimal("0"),
        open_fees=Decimal("0"),
        reported_cash_balance=Decimal("100000.00") + attr.net_pnl,
        reported_equity=Decimal("100000.00") + attr.net_pnl,
    )
    assert rec.is_reconciled is True

    lessons = summarize_live_lessons(
        [
            {
                "strategy_id": attr.strategy_id,
                "symbol": attr.symbol,
                "evidence_grade": "A",
                "data_mode": "LIVE_FEED",
                "net_pnl": attr.net_pnl,
                "entry_fee": attr.entry_fee,
                "exit_fee": attr.exit_fee,
                "slippage": attr.slippage_cost,
            }
        ]
    )
    assert len(lessons) == 1
    snap = HermesLiveStateSnapshot(
        generated_at=now,
        supported_universe=LIVE_SUPPORTED_UNIVERSE,
        grade_a_trade_count=1,
        grade_a_net_pnl=attr.net_pnl,
        total_fees=attr.commission_fees,
        total_slippage=Decimal("0"),
        unreconciled_accounts=0,
        degraded_feed_events_24h=0,
        rejected_orders_24h=0,
        lessons=tuple(lessons),
        hard_limits=dict(HARD_LIMITS),
    )
    prompt_ctx = format_hermes_prompt_context(snap)
    assert "e2e_usdjpy_strat" in prompt_ctx
    assert "Grade-A Live Trades: 1" in prompt_ctx
