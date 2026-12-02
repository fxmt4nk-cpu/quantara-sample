"""Unit tests for Alpha Factory Phase 8: Forward soak quality, live-feed gating, and track matching."""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

_repo_root = Path(__file__).resolve().parent.parent
if str(_repo_root) not in sys.path:
    sys.path.insert(0, str(_repo_root))

from quantara.factory.lifecycle import (  # noqa: E402
    LifecyclePolicyConfig,
    StrategyBaselineMetrics,
    StrategyHealthStatus,
    StrategyLifecycleMonitor,
    StrategyRealizedMetrics,
)
from scripts.check_option_b_readiness import calculate_metrics_for_trades  # noqa: E402


class TestPhase8ForwardSoakQuality:
    """Test suite for Phase 8 forward soak quality and graduation requirements."""

    def test_graduation_blocks_replay_mode(self) -> None:
        """Verify LifecycleSupervisor strictly rejects graduation when forward soak is in replay mode."""
        policy = LifecyclePolicyConfig(
            min_trades_for_graduation=30,
            min_graduation_sharpe=Decimal("1.30"),
            min_graduation_kelly=Decimal("0.05"),
            max_graduation_drawdown_pct=Decimal("0.04"),
        )
        supervisor = StrategyLifecycleMonitor(policy=policy)

        baseline = StrategyBaselineMetrics(
            strategy_id="strat_elite",
            expected_win_rate=Decimal("0.55"),
            expected_sharpe=Decimal("1.60"),
            max_backtest_drawdown_pct=Decimal("0.035"),
            expected_kelly_fraction=Decimal("0.08"),
        )

        # Case 1: Replay mode trade series (even with 50 trades and Sharpe 2.0) -> MUST NOT GRADUATE
        replay_realized = StrategyRealizedMetrics(
            strategy_id="strat_elite",
            total_trades=50,
            winning_trades=30,
            losing_trades=20,
            realized_drawdown_pct=Decimal("0.02"),
            realized_sharpe=Decimal("2.10"),
            realized_kelly_fraction=Decimal("0.10"),
            win_rate=Decimal("0.60"),
            realized_sqn=Decimal("2.50"),
            is_replay=True,  # Replay mode!
            live_trades_count=0,
            replay_trades_count=50,
        )

        decision_replay = supervisor.evaluate_strategy(baseline=baseline, realized=replay_realized)
        assert decision_replay.new_status != StrategyHealthStatus.PROMOTED_TO_STAGING
        assert decision_replay.action_taken != "promote"

        # Case 2: Live-feed soak with sufficient trades (35 live trades) -> GRADUATION AUTHORIZED
        live_realized = StrategyRealizedMetrics(
            strategy_id="strat_elite",
            total_trades=35,
            winning_trades=22,
            losing_trades=13,
            realized_drawdown_pct=Decimal("0.02"),
            realized_sharpe=Decimal("1.95"),
            realized_kelly_fraction=Decimal("0.08"),
            win_rate=Decimal("0.62"),
            realized_sqn=Decimal("2.40"),
            is_replay=False,  # Authoritative Live-Feed!
            live_trades_count=35,
            replay_trades_count=0,
        )

        decision_live = supervisor.evaluate_strategy(baseline=baseline, realized=live_realized)
        assert decision_live.new_status == StrategyHealthStatus.PROMOTED_TO_STAGING
        assert decision_live.action_taken == "promote"
        assert "Option B forward soak graduation" in decision_live.reason

    def test_graduation_requires_minimum_30_live_trades(self) -> None:
        """Verify graduation is pending if live trades < 30 even if other metrics are exceptional."""
        policy = LifecyclePolicyConfig(min_trades_for_graduation=30)
        supervisor = StrategyLifecycleMonitor(policy=policy)

        baseline = StrategyBaselineMetrics(
            strategy_id="strat_promising",
            expected_win_rate=Decimal("0.55"),
            expected_sharpe=Decimal("1.50"),
            max_backtest_drawdown_pct=Decimal("0.03"),
            expected_kelly_fraction=Decimal("0.07"),
        )

        # 22 live trades (below 30 threshold)
        realized_under_threshold = StrategyRealizedMetrics(
            strategy_id="strat_promising",
            total_trades=22,
            winning_trades=15,
            losing_trades=7,
            realized_drawdown_pct=Decimal("0.015"),
            realized_sharpe=Decimal("2.40"),
            realized_kelly_fraction=Decimal("0.12"),
            win_rate=Decimal("0.68"),
            realized_sqn=Decimal("2.80"),
            is_replay=False,
            live_trades_count=22,
        )

        decision = supervisor.evaluate_strategy(baseline=baseline, realized=realized_under_threshold)
        assert decision.new_status == StrategyHealthStatus.ACTIVE
        assert decision.action_taken == "retain"

    def test_calculate_metrics_for_trades(self) -> None:
        """Verify calculate_metrics_for_trades institutional math."""
        # 20 trades with positive net expectancy
        trades = [
            Decimal("150.00"),
            Decimal("-50.00"),
            Decimal("200.00"),
            Decimal("-100.00"),
            Decimal("120.00"),
            Decimal("80.00"),
            Decimal("-40.00"),
            Decimal("160.00"),
            Decimal("-60.00"),
            Decimal("110.00"),
        ] * 2

        metrics = calculate_metrics_for_trades(trades)

        assert metrics["n"] == 20
        assert metrics["win_rate"] == Decimal("0.6")
        assert metrics["sharpe"] > Decimal("1.30")
        assert metrics["kelly"] > Decimal("0.05")
        assert metrics["sqn"] > Decimal("2.00")
        assert metrics["max_dd_pct"] < Decimal("4.00")
