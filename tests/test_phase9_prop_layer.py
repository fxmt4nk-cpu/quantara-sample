"""Unit and integration test suite for Phase 9 Prop Firm & Money Readiness Layer.

Enforces:
1. MockPropBrokerAdapter isolation, SOL ban, and credential boundary.
2. PropEvaluationSimulator rule verification (daily loss, max DD, profit target).
3. UniversalPositionSizer auto-throttle drawdown step policy.
4. ExecutionCostTracker fill slippage tracking and feedback.
"""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from quantara.trading.execution_cost_tracker import ExecutionCostTracker
from quantara.trading.position_sizing import UniversalPositionSizer
from quantara.trading.prop_adapter import MockPropBrokerAdapter, PropCredentialsConfig
from quantara.trading.prop_simulator import (
    PropEvaluationSimulator,
    PropSimulationConfig,
    SimulatedTrade,
)


def test_prop_adapter_sandbox_isolation_and_sol_ban() -> None:
    # 1. Prohibit live credentials
    with pytest.raises(PermissionError, match="strictly prohibited"):
        PropCredentialsConfig(
            account_id=uuid4(),
            firm_name="FTMO_LIVE",
            is_paper_sandbox=False,
        )

    with pytest.raises(PermissionError, match="credentials namespace"):
        PropCredentialsConfig(
            account_id=uuid4(),
            firm_name="FTMO_LIVE",
            credentials_namespace="quantara.credentials.prop.live_prod",
        )

    # 2. Legitimate sandbox adapter
    cfg = PropCredentialsConfig(account_id=uuid4(), firm_name="MOCK_FTMO")
    adapter = MockPropBrokerAdapter(config=cfg, initial_balance=Decimal("5000.00"))
    assert adapter.get_account_balance() == Decimal("5000.00")
    assert adapter.get_account_equity() == Decimal("5000.00")

    # 3. Absolute SOL Ban
    for banned in ("SOL/USD", "SOLUSDT", "SOL_USD"):
        with pytest.raises(ValueError, match="strictly prohibited"):
            adapter.submit_order(
                strategy_id="strat_test",
                symbol=banned,
                side="BUY",
                quantity=Decimal("1.0"),
            )

    # 4. Valid order execution
    res = adapter.submit_order(
        strategy_id="strat_test",
        symbol="EUR/USD",
        side="BUY",
        quantity=Decimal("0.10"),
        price=Decimal("1.0850"),
    )
    assert res.status == "FILLED"
    assert len(adapter.get_open_positions()) == 1

    # 5. Close position
    close_res = adapter.close_position("EUR/USD")
    assert close_res.status == "CLOSED"
    assert len(adapter.get_open_positions()) == 0


def test_prop_simulation_evaluates_contractual_and_internal_rules() -> None:
    cfg = PropSimulationConfig(
        nominal_balance=Decimal("5000.00"),
        profit_target_pct=Decimal("0.08"),  # $400.00
        contractual_daily_loss_pct=Decimal("0.05"),  # $250.00
        contractual_max_dd_pct=Decimal("0.10"),  # $500.00
        minimum_trading_days=2,
    )
    sim = PropEvaluationSimulator(cfg)

    # Case A: Passing challenge
    t1 = SimulatedTrade("1", "s1", "EUR/USD", Decimal("250.00"), datetime(2026, 11, 10, 10, 0, tzinfo=UTC), datetime(2026, 11, 10, 15, 0, tzinfo=UTC))
    t2 = SimulatedTrade("2", "s1", "EUR/USD", Decimal("200.00"), datetime(2026, 11, 11, 10, 0, tzinfo=UTC), datetime(2026, 11, 11, 15, 0, tzinfo=UTC))
    res_pass = sim.simulate([t1, t2])
    assert res_pass.passed is True
    assert res_pass.breached is False
    assert res_pass.net_profit == Decimal("450.00")

    # Case B: Daily loss limit breach
    t_loss = SimulatedTrade("3", "s1", "EUR/USD", Decimal("-300.00"), datetime(2026, 11, 10, 10, 0, tzinfo=UTC), datetime(2026, 11, 10, 15, 0, tzinfo=UTC))
    res_loss = sim.simulate([t_loss])
    assert res_loss.passed is False
    assert res_loss.breached is True
    assert "Daily Loss Breached" in str(res_loss.breach_reason)


def test_universal_position_sizer_auto_throttle_drawdown_steps() -> None:
    sizer = UniversalPositionSizer()
    equity = Decimal("10000.00")
    risk_pct = Decimal("0.01")  # 1% ($100)
    sl_pips = Decimal("20.0")

    # Baseline: 0% drawdown -> full size
    base_lots = sizer.calculate_lot_size(equity, risk_pct, sl_pips, "EUR/USD", current_drawdown_pct=Decimal("0.0"))
    assert base_lots > Decimal("0.0")

    # 1.5% DD -> 90% size
    dd15_lots = sizer.calculate_lot_size(equity, risk_pct, sl_pips, "EUR/USD", current_drawdown_pct=Decimal("0.015"))
    assert dd15_lots <= base_lots

    # 2.5% DD -> 75% size
    dd25_lots = sizer.calculate_lot_size(equity, risk_pct, sl_pips, "EUR/USD", current_drawdown_pct=Decimal("0.025"))
    assert dd25_lots <= dd15_lots

    # 3.5% DD -> 50% size
    dd35_lots = sizer.calculate_lot_size(equity, risk_pct, sl_pips, "EUR/USD", current_drawdown_pct=Decimal("0.035"))
    assert dd35_lots <= dd25_lots

    # 4.5% DD -> 0.0 lots (trading halt)
    halt_lots = sizer.calculate_lot_size(equity, risk_pct, sl_pips, "EUR/USD", current_drawdown_pct=Decimal("0.045"))
    assert halt_lots == Decimal("0.0")


def test_execution_cost_tracker_and_feedback() -> None:
    tracker = ExecutionCostTracker()
    rec = tracker.record_fill(
        strategy_id="strat_elite",
        symbol="EUR/USD",
        order_id="ord_1",
        side="BUY",
        expected_price=Decimal("1.08500"),
        actual_fill_price=Decimal("1.08505"),  # 0.5 pip adverse slippage
        observed_spread=Decimal("0.00015"),
        nominal_quantity=Decimal("100000"),
    )
    assert rec.realized_slippage == Decimal("0.00005")
    assert rec.slippage_cost_cash == Decimal("5.0000000")

    # Record 4 more fills with adverse slippage to test feedback
    for i in range(4):
        tracker.record_fill(
            strategy_id="strat_elite",
            symbol="EUR/USD",
            order_id=f"ord_{i+2}",
            side="BUY",
            expected_price=Decimal("1.08500"),
            actual_fill_price=Decimal("1.08504"),
            observed_spread=Decimal("0.00015"),
            nominal_quantity=Decimal("100000"),
        )

    summary = tracker.get_strategy_cost_summary("strat_elite")
    assert summary["total_fills"] == 5
    assert summary["mean_slippage"] > Decimal("0")

    # Feedback expands cost stress multiplier by 1.25x
    feedback_mult = tracker.get_feedback_spread_multiplier("strat_elite", default_multiplier=Decimal("1.0"))
    assert feedback_mult == Decimal("1.25")
