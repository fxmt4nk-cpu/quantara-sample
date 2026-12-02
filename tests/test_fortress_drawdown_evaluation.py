"""Unit tests for FORTRESS drawdown and daily loss evaluation with persistent balance recovery (D3)."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

from quantara.cerberus.adapters.simulated import SimulatedPaperAdapter
from quantara.chronos.types import DataQualityStatus, NormalizedL1Quote
from quantara.fortress.engine import FortressRiskEngine
from quantara.fortress.types import (
    AccountRiskSnapshot,
    FortressPolicyConfig,
    KillSwitchState,
    OrderIntent,
    OrderSide,
    OrderType,
    RiskDecisionVerdict,
    RiskRejectionReason,
    TimeInForce,
)
from quantara.market_data import NormalizedCandle, Timeframe, VolumeUnit
from quantara.trading.pipeline import PaperTradingPipeline, TradeSignal
from quantara.trading.types import PaperAccount


def test_fortress_trips_emergency_stop_on_drawdown_breach():
    """Verify that an account down 15.8% (e.g. $84,160.83 on $100k) trips EMERGENCY_STOP."""
    config = FortressPolicyConfig(
        max_drawdown_pct=Decimal("0.10"),  # 10%
        max_daily_loss_pct=Decimal("0.03"),  # 3%
    )
    engine = FortressRiskEngine(config)

    # Initial peak equity $100,000, current balance & equity $84,160.833657
    snapshot = AccountRiskSnapshot(
        equity=Decimal("84160.833657"),
        balance=Decimal("84160.833657"),
        available_margin=Decimal("84160.833657"),
        peak_equity=Decimal("100000.00"),
        daily_starting_equity=Decimal("100000.00"),
        gross_exposure=Decimal("0.0"),
        net_exposure=Decimal("0.0"),
    )

    # Drawdown is (100000 - 84160.833657) / 100000 = 15.839% > 10%
    assert snapshot.current_drawdown_pct > Decimal("0.15")

    intent = OrderIntent(
        intent_id=uuid4(),
        strategy_id=uuid4(),
        strategy_version="v1.0.0",
        account_id=uuid4(),
        instrument_id=uuid4(),
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Decimal("1.0"),
        limit_price=None,
        time_in_force=TimeInForce.IOC,
        signal_timestamp=datetime.now(UTC),
        market_state_id="ms_test",
        feature_context_version="fc_v1",
        idempotency_key=f"idem_{uuid4().hex[:8]}",
    )
    object.__setattr__(intent, "symbol", "EUR/USD")

    market_state = MagicMock()
    market_state.data_quality = DataQualityStatus.PRISTINE
    market_state.freshness_ns = 0
    market_state.best_bid = Decimal("1.1000")
    market_state.best_ask = Decimal("1.1002")
    market_state.mid_price = Decimal("1.1001")
    market_state.spread_pct = Decimal("0.0001")
    market_state.is_stale.return_value = False

    result = engine.evaluate_intent(intent, snapshot, market_state)

    assert result.verdict == RiskDecisionVerdict.REJECT
    assert result.reason == RiskRejectionReason.MAX_DRAWDOWN_EXCEEDED
    assert engine.kill_switch.current_state == KillSwitchState.EMERGENCY_STOP


def test_pipeline_restores_paper_cash_and_rejects_on_drawdown():
    """Verify that PaperTradingPipeline restores persistent cash from PostgreSQL journal and halts on breach."""
    account_id = uuid4()
    mock_journal = MagicMock()
    # Mock journal returns account with $84,160.83 balance
    mock_journal.get_paper_account.return_value = PaperAccount(
        account_id=account_id,
        account_name="QUANTARA_PAPER_PRIMARY",
        cash_balance=Decimal("84160.833657"),
        currency="USD",
        account_type="PAPER",
        created_at=datetime.now(UTC),
    )
    mock_journal.get_paper_position.return_value = None
    mock_journal.has_in_flight_orders.return_value = False

    adapter = SimulatedPaperAdapter()
    adapter.set_market_quote("EUR/USD", Decimal("1.1000"), Decimal("1.1002"), Decimal("100.0"))

    pipeline = PaperTradingPipeline(
        account_id=account_id,
        strategy_id="test_drawdown_strat",
        instrument_id=uuid4(),
        symbol="EUR/USD",
        adapter=adapter,
        journal=mock_journal,
        policy_config=FortressPolicyConfig(
            max_drawdown_pct=Decimal("0.10"),
            max_daily_loss_pct=Decimal("0.03"),
        ),
        strategy_signal_fn=lambda c: TradeSignal(side=OrderSide.BUY, quantity=Decimal("0.10")),
        initial_cash=Decimal("100000.00"),
    )

    # Cash must be restored from journal on init
    assert pipeline.current_cash == Decimal("84160.833657")

    # Snapshot must reflect restored cash and >15% drawdown
    snap = pipeline.get_account_risk_snapshot(Decimal("1.1000"))
    assert snap.balance == Decimal("84160.833657")
    assert snap.peak_equity == Decimal("100000.00")
    assert snap.current_drawdown_pct > Decimal("0.15")

    # Feed a candle emitting a BUY signal
    now = datetime(2026, 11, 20, 14, 0, 0, tzinfo=UTC)
    candle = NormalizedCandle(
        instrument_id=pipeline.instrument_id,
        specification_id=uuid4(),
        source_id=uuid4(),
        mapping_id=uuid4(),
        run_id=uuid4(),
        timeframe=Timeframe.M15,
        bar_start_ns=int(now.timestamp() * 1_000_000_000),
        bar_end_ns=int((now.timestamp() + 900) * 1_000_000_000),
        open=Decimal("1.1000"),
        high=Decimal("1.1010"),
        low=Decimal("1.0990"),
        close=Decimal("1.1005"),
        volume=Decimal("100.0"),
        volume_unit=VolumeUnit.BASE,
        availability_time=now,
        ingestion_time=now,
    )
    ts_ns = int(now.timestamp() * 1e9)
    quote = NormalizedL1Quote(
        instrument_id=pipeline.instrument_id,
        source="vantage",
        sequence=ts_ns,
        event_time_ns=ts_ns,
        received_time_ns=ts_ns,
        bid=Decimal("1.1000"),
        ask=Decimal("1.1002"),
        bid_size=Decimal("100.0"),
        ask_size=Decimal("100.0"),
    )

    step_report = asyncio.run(pipeline.step_candle(candle, quote))

    # Must be REJECTED by FORTRESS and EMERGENCY_STOP tripped
    assert step_report.risk_verdict == "REJECT_max_drawdown_exceeded"
    assert "FORTRESS rejected: max_drawdown_exceeded" in step_report.notes
    assert pipeline.risk_engine.kill_switch.current_state == KillSwitchState.EMERGENCY_STOP
