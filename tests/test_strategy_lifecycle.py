"""Unit tests for Strategy Lifecycle Management (Quantara v2.1)."""

from decimal import Decimal
import pytest

from quantara.strategies.lifecycle import (
    StrategyLifecycleManager,
    StrategyLifecycleState,
    StrategySuspensionReason,
)


def test_strategy_lifecycle_normal_progression() -> None:
    manager = StrategyLifecycleManager("asian_range_eurusd", initial_state=StrategyLifecycleState.DISCOVERED)
    assert manager.current_state == StrategyLifecycleState.DISCOVERED

    # Advance to VALIDATED
    manager.transition(StrategyLifecycleState.VALIDATED, reason="Passed 5-gate council")
    assert manager.current_state == StrategyLifecycleState.VALIDATED

    # Advance to PAPER
    manager.transition(StrategyLifecycleState.PAPER, reason="Enrolled in $100k forward soak")
    assert manager.current_state == StrategyLifecycleState.PAPER

    # Advance to LIVE
    manager.transition(StrategyLifecycleState.LIVE, reason="Cleared 30-day soak and selected as champion")
    assert manager.current_state == StrategyLifecycleState.LIVE
    assert len(manager._events) == 3


def test_strategy_lifecycle_suspension_on_drawdown() -> None:
    manager = StrategyLifecycleManager("xauusd_breakout", initial_state=StrategyLifecycleState.LIVE)

    # Health check: drawdown 6% exceeds 5% limit -> SUSPENDED
    state = manager.evaluate_live_health(
        rolling_expectancy_pips=Decimal("15.0"),
        realized_drawdown_pct=Decimal("0.06"),
        max_allowed_drawdown_pct=Decimal("0.05"),
    )
    assert state == StrategyLifecycleState.SUSPENDED
    assert manager.current_state == StrategyLifecycleState.SUSPENDED


def test_strategy_lifecycle_suspension_on_expectancy_decay() -> None:
    manager = StrategyLifecycleManager("gbpusd_orb", initial_state=StrategyLifecycleState.LIVE)

    # Health check: expectancy falls to 2.0 pips (< 5.0 minimum) -> SUSPENDED
    state = manager.evaluate_live_health(
        rolling_expectancy_pips=Decimal("2.0"),
        realized_drawdown_pct=Decimal("0.01"),
        min_expectancy_pips=Decimal("5.0"),
    )
    assert state == StrategyLifecycleState.SUSPENDED
