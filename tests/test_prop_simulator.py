"""Unit tests for Prop Firm Evaluation Simulator (Quantara v2.1)."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
import pytest

from quantara.accounts.models import DrawdownType
from quantara.trading.prop_simulator import (
    PropEvaluationSimulator,
    PropSimulationConfig,
    SimulatedTrade,
)


def _generate_trades(outcomes: list[tuple[float, int]]) -> list[SimulatedTrade]:
    """Generate trade series from (pnl_amount, day_offset)."""
    base_time = datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
    trades = []
    for i, (pnl, day_offset) in enumerate(outcomes):
        t_time = base_time + timedelta(days=day_offset, hours=i)
        trades.append(
            SimulatedTrade(
                trade_id=f"trade_{i:03d}",
                strategy_id="champion_01",
                symbol="EURUSD",
                pnl=Decimal(str(pnl)),
                entry_time=t_time - timedelta(minutes=45),
                exit_time=t_time,
            )
        )
    return trades


def test_prop_simulator_passes_challenge_successfully() -> None:
    # 6 trading days, consistent wins netting +$420 (target is $400)
    # Day 0: +$80, Day 1: +$70, Day 2: -$20, +$90 (+$70), Day 3: +$80, Day 4: +$60, Day 5: +$60 -> +$420
    outcomes = [
        (80.0, 0),
        (70.0, 1),
        (-20.0, 2),
        (90.0, 2),
        (80.0, 3),
        (60.0, 4),
        (60.0, 5),
    ]
    trades = _generate_trades(outcomes)
    config = PropSimulationConfig(nominal_balance=Decimal("5000.00"), profit_target_pct=Decimal("0.08"), minimum_trading_days=5)
    sim = PropEvaluationSimulator(config)

    res = sim.simulate(trades)
    assert res.passed is True
    assert res.breached is False
    assert res.net_profit >= Decimal("400.00")
    assert res.days_taken >= 5
    assert res.max_daily_loss_observed <= Decimal("250.00")
    assert res.max_drawdown_observed <= Decimal("500.00")


def test_prop_simulator_detects_daily_loss_breach() -> None:
    # Day 0: -$260 loss in one day -> contractual daily loss limit ($250) breached
    outcomes = [
        (-100.0, 0),
        (-160.0, 0),
    ]
    trades = _generate_trades(outcomes)
    config = PropSimulationConfig(nominal_balance=Decimal("5000.00"), contractual_daily_loss_pct=Decimal("0.05"))
    sim = PropEvaluationSimulator(config)

    res = sim.simulate(trades)
    assert res.passed is False
    assert res.breached is True
    assert "Daily Loss Breached" in (res.breach_reason or "")


def test_prop_simulator_detects_max_drawdown_breach() -> None:
    # Multiple days losing $120 each -> Day 0 (-$120), Day 1 (-$120), Day 2 (-$120), Day 3 (-$120), Day 4 (-$100) = -$580 DD
    outcomes = [
        (-120.0, 0),
        (-120.0, 1),
        (-120.0, 2),
        (-120.0, 3),
        (-100.0, 4),
    ]
    trades = _generate_trades(outcomes)
    config = PropSimulationConfig(nominal_balance=Decimal("5000.00"), contractual_max_dd_pct=Decimal("0.10"))
    sim = PropEvaluationSimulator(config)

    res = sim.simulate(trades)
    assert res.passed is False
    assert res.breached is True
    assert "Drawdown Breached" in (res.breach_reason or "")


def test_prop_simulator_enforces_minimum_trading_days() -> None:
    # Massive single trade +$500 in 1 day (exceeds target, but minimum trading days is 5)
    outcomes = [
        (500.0, 0),
    ]
    trades = _generate_trades(outcomes)
    config = PropSimulationConfig(nominal_balance=Decimal("5000.00"), minimum_trading_days=5)
    sim = PropEvaluationSimulator(config)

    res = sim.simulate(trades)
    # Target reached, but only 1 day traded -> MUST NOT PASS
    assert res.passed is False
    assert res.breached is False
    assert res.days_taken == 1
