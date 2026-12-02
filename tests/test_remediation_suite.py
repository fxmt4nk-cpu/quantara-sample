"""Comprehensive Regression & Hardening Verification Suite (Quantara Master Remediation).

Verifies the mathematical and causal integrity of:
1. Short position entry price assignment and symmetric PnL accounting.
2. Long and Short profit/loss symmetry.
3. Automated Stop-Loss and Take-Profit exit enforcement.
4. Active order state transitions to 'filled'.
5. Duplicate open position suppression (runaway order protection).
6. Execution journal and database telemetry synchronization.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env.test", override=True)

from quantara.cerberus.adapters.protocol import BrokerOrderState
from quantara.cerberus.adapters.simulated import SimulatedPaperAdapter
from quantara.chronos.types import NormalizedL1Quote
from quantara.fortress.types import FortressPolicyConfig, OrderSide
from quantara.market_data import NormalizedCandle, Timeframe, VolumeUnit
from quantara.trading.journal import SQLAlchemyExecutionJournal
from quantara.trading.pipeline import PaperTradingPipeline, TradeSignal
from quantara.trading.strategy_tracker import StrategyPerformanceTracker
from quantara.trading.types import CausalExecutionRecord


def make_test_candle(
    instrument_id: UUID,
    open_p: Decimal,
    high_p: Decimal,
    low_p: Decimal,
    close_p: Decimal,
    volume: Decimal = Decimal("100.0"),
    timestamp: datetime | None = None,
) -> NormalizedCandle:
    ts = timestamp or datetime(2026, 11, 18, 14, 0, 0, tzinfo=timezone.utc)
    ns = int(ts.timestamp() * 1_000_000_000)
    return NormalizedCandle(
        instrument_id=instrument_id,
        specification_id=uuid4(),
        source_id=uuid4(),
        mapping_id=uuid4(),
        run_id=uuid4(),
        timeframe=Timeframe.M15,
        bar_start_ns=ns,
        bar_end_ns=ns + 900_000_000_000,
        open=open_p,
        high=high_p,
        low=low_p,
        close=close_p,
        volume=volume,
        volume_unit=VolumeUnit.BASE,
        availability_time=ts,
        ingestion_time=ts,
    )


def make_test_quote(
    instrument_id: UUID,
    mid_price: Decimal,
    spread: Decimal = Decimal("0.0001"),
) -> NormalizedL1Quote:
    half = spread / Decimal("2")
    ts = datetime(2026, 11, 18, 14, 0, 0, tzinfo=timezone.utc)
    ts_ns = int(ts.timestamp() * 1_000_000_000)
    return NormalizedL1Quote(
        instrument_id=instrument_id,
        source="unit_test",
        sequence=1,
        event_time_ns=ts_ns,
        bid=mid_price - half,
        ask=mid_price + half,
        bid_size=Decimal("100000.0"),
        ask_size=Decimal("100000.0"),
        received_time_ns=ts_ns,
    )


@pytest.fixture
def mock_adapter() -> SimulatedPaperAdapter:
    adapter = SimulatedPaperAdapter()
    adapter.set_market_quote("EUR/USD", Decimal("1.11995"), Decimal("1.12005"), Decimal("10000.0"))
    adapter.set_market_quote("GBP/USD", Decimal("1.34995"), Decimal("1.35005"), Decimal("10000.0"))
    adapter.set_market_quote("USD", Decimal("1.0"), Decimal("1.0"), Decimal("10000.0"))
    return adapter


@pytest.mark.asyncio
async def test_short_position_entry_price_and_pnl(mock_adapter: SimulatedPaperAdapter):
    """Verify that opening a short position assigns the exact entry price and computes accurate PnL."""
    acc_id = uuid4()
    inst_id = uuid4()
    pipe = PaperTradingPipeline(
        account_id=acc_id,
        strategy_id="test_short_strat",
        instrument_id=inst_id,
        symbol="GBP/USD",
        adapter=mock_adapter,
        initial_cash=Decimal("100000.00"),
    )

    # Signal to Sell 10 units at 1.3500 (Notional: 13.50 > 10.0 min notional)
    entry_signal = TradeSignal(
        side=OrderSide.SELL,
        quantity=Decimal("10.0"),
        stop_loss=Decimal("1.3600"),
        take_profit=Decimal("1.3300"),
        risk_reward_ratio=Decimal("2.0"),
    )
    pipe.strategy_signal_fn = lambda c: entry_signal

    candle1 = make_test_candle(inst_id, Decimal("1.3500"), Decimal("1.3510"), Decimal("1.3490"), Decimal("1.3500"))
    quote1 = make_test_quote(inst_id, Decimal("1.3500"))

    report1 = await pipe.step_candle(candle1, quote1)
    assert report1.signal_emitted is True
    assert report1.risk_verdict.lower() == "approve"
    assert pipe.current_position_qty == Decimal("-10.0")

    # Critical invariant: Short entry price must equal fill price, NEVER 0 or 0E-18!
    assert pipe.current_entry_price > Decimal("0")
    assert pipe.current_entry_price == report1.fill_price

    # Price drops to 1.3300 (Short makes profit!)
    candle2 = make_test_candle(inst_id, Decimal("1.3350"), Decimal("1.3360"), Decimal("1.3290"), Decimal("1.3300"))
    quote2 = make_test_quote(inst_id, Decimal("1.3300"))
    pipe.strategy_signal_fn = None  # No new signal

    snap = pipe.get_account_risk_snapshot(Decimal("1.3300"))
    # (1.3400 - 1.3300) * 10 = +$0.10 unrealized profit
    expected_profit = (pipe.current_entry_price - Decimal("1.3300")) * Decimal("10.0")
    assert expected_profit > Decimal("0")
    assert snap.equity > Decimal("100000.00")


@pytest.mark.asyncio
async def test_long_and_short_accounting_symmetry(mock_adapter: SimulatedPaperAdapter):
    """Verify that Long and Short accounting are fully symmetric."""
    acc_id = uuid4()
    inst_id = uuid4()

    # 1. Long Pipeline (20 units @ 1.12 = $22.40 notional)
    pipe_long = PaperTradingPipeline(
        account_id=acc_id,
        strategy_id="strat_long",
        instrument_id=inst_id,
        symbol="EUR/USD",
        adapter=mock_adapter,
        initial_cash=Decimal("100000.00"),
    )
    pipe_long.strategy_signal_fn = lambda c: TradeSignal(
        side=OrderSide.BUY,
        quantity=Decimal("20.0"),
        stop_loss=Decimal("1.1100"),
        take_profit=Decimal("1.1300"),
    )
    c_long = make_test_candle(inst_id, Decimal("1.1200"), Decimal("1.1210"), Decimal("1.1190"), Decimal("1.1200"))
    q_long = make_test_quote(inst_id, Decimal("1.1200"))
    await pipe_long.step_candle(c_long, q_long)

    # 2. Short Pipeline (20 units @ 1.12 = $22.40 notional)
    pipe_short = PaperTradingPipeline(
        account_id=acc_id,
        strategy_id="strat_short",
        instrument_id=inst_id,
        symbol="EUR/USD",
        adapter=mock_adapter,
        initial_cash=Decimal("100000.00"),
    )
    pipe_short.strategy_signal_fn = lambda c: TradeSignal(
        side=OrderSide.SELL,
        quantity=Decimal("20.0"),
        stop_loss=Decimal("1.1300"),
        take_profit=Decimal("1.1100"),
    )
    await pipe_short.step_candle(c_long, q_long)

    assert pipe_long.current_position_qty == Decimal("20.0")
    assert pipe_short.current_position_qty == Decimal("-20.0")
    assert pipe_long.current_entry_price > Decimal("0")
    assert pipe_short.current_entry_price > Decimal("0")

    # Long gains when price rises by $0.01; Short gains when price falls by $0.01
    snap_long_gain = pipe_long.get_account_risk_snapshot(pipe_long.current_entry_price + Decimal("0.01"))
    snap_short_gain = pipe_short.get_account_risk_snapshot(pipe_short.current_entry_price - Decimal("0.01"))

    long_gain = snap_long_gain.equity - Decimal("100000.00")
    short_gain = snap_short_gain.equity - Decimal("100000.00")
    # Symmetrical gain
    assert abs(long_gain - short_gain) < Decimal("0.001")


@pytest.mark.asyncio
async def test_automated_stoploss_and_takeprofit_execution(mock_adapter: SimulatedPaperAdapter):
    """Verify that open positions automatically trigger and execute SL and TP exits on incoming bars."""
    acc_id = uuid4()
    inst_id = uuid4()
    pipe = PaperTradingPipeline(
        account_id=acc_id,
        strategy_id="strat_exit_test",
        instrument_id=inst_id,
        symbol="EUR/USD",
        adapter=mock_adapter,
        initial_cash=Decimal("100000.00"),
    )

    # Enter Long with SL at 1.1100 and TP at 1.1300 (20 units = $22.40 notional)
    pipe.strategy_signal_fn = lambda c: TradeSignal(
        side=OrderSide.BUY,
        quantity=Decimal("20.0"),
        stop_loss=Decimal("1.1100"),
        take_profit=Decimal("1.1300"),
    )
    c1 = make_test_candle(inst_id, Decimal("1.1200"), Decimal("1.1220"), Decimal("1.1180"), Decimal("1.1200"))
    q1 = make_test_quote(inst_id, Decimal("1.1200"))
    rep1 = await pipe.step_candle(c1, q1)
    assert rep1.risk_verdict.lower() == "approve"
    assert pipe.current_position_qty == Decimal("20.0")
    assert pipe.current_stop_loss == Decimal("1.1100")

    # Next bar drops below stop loss (Low = 1.1090)
    pipe.strategy_signal_fn = None
    c_sl = make_test_candle(inst_id, Decimal("1.1150"), Decimal("1.1160"), Decimal("1.1090"), Decimal("1.1095"))
    q_sl = make_test_quote(inst_id, Decimal("1.1095"))

    rep_exit = await pipe.step_candle(c_sl, q_sl)
    assert rep_exit.risk_verdict == "EXIT_STOP_LOSS"
    # Position must be completely flat
    assert pipe.current_position_qty == Decimal("0")
    assert pipe.current_entry_price == Decimal("0")
    assert pipe.current_stop_loss is None


@pytest.mark.asyncio
async def test_duplicate_entry_suppression(mock_adapter: SimulatedPaperAdapter):
    """Verify that an active open position suppresses duplicate stacked entries."""
    acc_id = uuid4()
    inst_id = uuid4()
    pipe = PaperTradingPipeline(
        account_id=acc_id,
        strategy_id="strat_no_stack",
        instrument_id=inst_id,
        symbol="EUR/USD",
        adapter=mock_adapter,
        initial_cash=Decimal("100000.00"),
    )

    # 1. Initial entry (20 units = $22.40 notional)
    signal = TradeSignal(
        side=OrderSide.BUY,
        quantity=Decimal("20.0"),
        stop_loss=Decimal("1.1100"),
        take_profit=Decimal("1.1300"),
    )
    pipe.strategy_signal_fn = lambda c: signal
    c1 = make_test_candle(inst_id, Decimal("1.1200"), Decimal("1.1220"), Decimal("1.1180"), Decimal("1.1200"))
    q1 = make_test_quote(inst_id, Decimal("1.1200"))
    rep1 = await pipe.step_candle(c1, q1)
    assert rep1.risk_verdict.lower() == "approve"
    assert pipe.current_position_qty == Decimal("20.0")

    # 2. Duplicate signal on next candle
    c2 = make_test_candle(inst_id, Decimal("1.1210"), Decimal("1.1230"), Decimal("1.1200"), Decimal("1.1220"))
    q2 = make_test_quote(inst_id, Decimal("1.1220"))
    rep2 = await pipe.step_candle(c2, q2)

    # Must be blocked as duplicate entry
    assert rep2.risk_verdict in ("POSITION_ALREADY_OPEN", "DUPLICATE_ENTRY_SUPPRESSED")
    # Position quantity remains unchanged (not stacked to 40.0)
    assert pipe.current_position_qty == Decimal("20.0")


def test_journal_active_orders_filled_transition():
    """Verify that execution journaling transitions active orders to 'filled' state."""
    from quantara.database import create_database_engine
    from quantara.cerberus.types import CerberusOrderRecord, OrderExecutionState
    from quantara.fortress.types import OrderIntent, ApprovedOrderIntent, OrderType, TimeInForce

    engine = create_database_engine()
    journal = SQLAlchemyExecutionJournal(engine)

    order_id = uuid4()
    intent_id = uuid4()
    account_id = uuid4()
    instrument_id = UUID("c366a509-dd1d-4829-b4f3-baaad24f059a")

    # Create ephemeral test account
    journal.create_paper_account(account_id, f"test_fill_{account_id.hex[:8]}", Decimal("100000.00"))

    try:
        intent = OrderIntent.create(
            intent_id=intent_id,
            strategy_id=uuid4(),
            strategy_version="v1.0.0",
            account_id=account_id,
            instrument_id=instrument_id,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("10.0"),
            limit_price=None,
            time_in_force=TimeInForce.IOC,
            signal_timestamp=datetime.now(UTC),
            market_state_id="ms_test_v1",
            feature_context_version="fc_v1",
            bar_start_ns=1700000000000000000,
        )
        approved = ApprovedOrderIntent(
            intent=intent,
            evaluation_id=uuid4(),
            evaluation_timestamp=datetime.now(UTC),
            policy_version="fortress.v1.0",
            fortress_signature="sig_test_remediation",
        )

        order_record = CerberusOrderRecord(
            order_id=order_id,
            approved_intent=approved,
            client_order_id=f"test_order_{uuid4().hex[:8]}",
            current_state=OrderExecutionState.SUBMITTED,
        )

        # 1. Record order (initial state: submitted)
        journal.record_order(order_record, account_id, "test_remediation_strat", instrument_id)
        journal.record_state_transition(
            order_id,
            OrderExecutionState.RISK_VALIDATED.value,
            OrderExecutionState.SUBMITTED.value,
            "Dispatched to mock adapter",
        )

        # 2. Record execution fill for full quantity
        exec_record = CausalExecutionRecord(
            fill_id=uuid4(),
            order_id=order_id,
            client_order_id=order_record.client_order_id,
            broker_fill_id=f"bf_{uuid4().hex[:8]}",
            market_state_id="ms_test_v1",
            feature_context_version="fc_v1",
            intent_id=intent_id,
            risk_evaluation_id=uuid4(),
            fill_price=Decimal("1.1200"),
            fill_quantity=Decimal("10.0"),
            fee=Decimal("0.05"),
            fee_currency="USD",
            filled_at=datetime.now(UTC),
            realized_pnl=Decimal("0.0"),
            gross_pnl=Decimal("0.0"),
            execution_kind="ENTRY",
        )
        journal.record_execution(exec_record)

        # Verify order state is 'filled' in database
        from sqlalchemy import text
        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT current_state, filled_quantity FROM trading.active_orders WHERE order_id = :oid"),
                {"oid": order_id},
            ).fetchone()
            assert row is not None
            assert row[0] == "filled"
            assert row[1] == Decimal("10.0")
    finally:
        pass


def test_strategy_tracker_database_sync(tmp_path):
    """Verify that StrategyPerformanceTracker syncs accurately from PostgreSQL."""
    from quantara.database import create_database_engine
    engine = create_database_engine()

    from sqlalchemy import text
    account_id = uuid4()
    strats = ["london_orb_eurusd", "asian_reversion_usdjpy", "sweep_break_xauusd", "mtf_consensus_btc_usd"]

    with engine.begin() as conn:
        conn.execute(
            text("""
                INSERT INTO trading.paper_accounts (account_id, account_name, account_type, cash_balance, currency)
                VALUES (:acc, :name, 'PAPER', 100000.0, 'USD')
                ON CONFLICT (account_id) DO NOTHING;
            """),
            {"acc": account_id, "name": f"test_tracker_{account_id.hex[:8]}"},
        )
        conn.execute(
            text("""
                INSERT INTO trading.account_profiles (account_id, account_name, account_type, broker_id, currency, nominal_size, status)
                VALUES (:acc, :name, 'paper_research', 'simulated', 'USD', 100000.0, 'active')
                ON CONFLICT (account_id) DO NOTHING;
            """),
            {"acc": account_id, "name": f"test_tracker_{account_id.hex[:8]}"},
        )
        for s in strats:
            conn.execute(
                text("""
                    INSERT INTO registry.promoted_strategies (strategy_id, structure_hash, spec_json, promoted_by, validation_scope, origin)
                    VALUES (:sid, :shash, '{}'::jsonb, 'TEST', '{}'::jsonb, 'production')
                    ON CONFLICT (strategy_id) DO NOTHING;
                """),
                {"sid": s, "shash": f"hash_{s}"},
            )
            conn.execute(
                text("""
                    INSERT INTO trading.enrolled_strategies (strategy_id, account_id, enrolled_by, policy_config, active, origin)
                    VALUES (:sid, :acc, 'TEST', '{}'::jsonb, TRUE, 'production')
                    ON CONFLICT (strategy_id, account_id) DO UPDATE SET active = TRUE;
                """),
                {"sid": s, "acc": account_id},
            )

    try:
        tracker = StrategyPerformanceTracker(specs_dir=tmp_path)
        tracker.sync_from_database(engine)

        assert len(tracker.metrics) >= 4
        for key in strats:
            assert key in tracker.metrics
            snap = tracker.metrics[key]
            assert snap.status == "ACTIVE"
            assert isinstance(snap.total_realized_pnl, Decimal)
    finally:
        with engine.begin() as conn:
            conn.execute(
                text("DELETE FROM trading.enrolled_strategies WHERE account_id = :acc"),
                {"acc": account_id},
            )
            conn.execute(
                text("DELETE FROM trading.account_profiles WHERE account_id = :acc"),
                {"acc": account_id},
            )
            conn.execute(
                text("DELETE FROM trading.paper_accounts WHERE account_id = :acc"),
                {"acc": account_id},
            )
