"""Unit tests for Autonomous Strategy Lifecycle Monitor and Alpha Decay Pruner (Track 3)."""

from decimal import Decimal

import pytest

from quantara.factory.lifecycle import (
    StrategyBaselineMetrics,
    StrategyHealthStatus,
    StrategyLifecycleMonitor,
    StrategyRealizedMetrics,
    validate_strategy_allowed,
)


def test_strategy_lifecycle_healthy_retention() -> None:
    monitor = StrategyLifecycleMonitor()
    baseline = StrategyBaselineMetrics(
        strategy_id="mtf_consensus_eurusd",
        expected_win_rate=Decimal("0.55"),
        expected_sharpe=Decimal("1.50"),
        max_backtest_drawdown_pct=Decimal("0.05"),
        expected_kelly_fraction=Decimal("0.10"),
    )
    realized = StrategyRealizedMetrics(
        strategy_id="mtf_consensus_eurusd",
        total_trades=15,
        winning_trades=9,
        losing_trades=6,
        realized_drawdown_pct=Decimal("0.03"),
        realized_sharpe=Decimal("1.60"),
        realized_kelly_fraction=Decimal("0.08"),
        win_rate=Decimal("0.60"),
        profit_factor=Decimal("1.40"),
    )

    decision = monitor.evaluate_strategy(baseline, realized)
    assert decision.action_taken == "retain"
    assert decision.new_status == StrategyHealthStatus.ACTIVE
    assert monitor.get_status("mtf_consensus_eurusd") == StrategyHealthStatus.ACTIVE
    assert len(monitor.decisions_log) == 1


def test_strategy_lifecycle_warning_drawdown() -> None:
    monitor = StrategyLifecycleMonitor()
    baseline = StrategyBaselineMetrics(
        strategy_id="mtf_consensus_gbpusd",
        expected_win_rate=Decimal("0.55"),
        expected_sharpe=Decimal("1.50"),
        max_backtest_drawdown_pct=Decimal("0.05"),
        expected_kelly_fraction=Decimal("0.10"),
    )
    # Drawdown 5.5% is > 1.0x (5.0%) but < 1.5x (7.5%)
    realized = StrategyRealizedMetrics(
        strategy_id="mtf_consensus_gbpusd",
        total_trades=15,
        winning_trades=8,
        losing_trades=7,
        realized_drawdown_pct=Decimal("0.055"),
        realized_sharpe=Decimal("1.10"),
        realized_kelly_fraction=Decimal("0.04"),
        win_rate=Decimal("0.5333"),
        profit_factor=Decimal("1.10"),
    )

    decision = monitor.evaluate_strategy(baseline, realized)
    assert decision.action_taken == "warn"
    assert decision.new_status == StrategyHealthStatus.WARNING
    assert monitor.get_status("mtf_consensus_gbpusd") == StrategyHealthStatus.WARNING


def test_strategy_lifecycle_quarantine_excessive_drawdown() -> None:
    monitor = StrategyLifecycleMonitor()
    baseline = StrategyBaselineMetrics(
        strategy_id="mtf_consensus_xauusd",
        expected_win_rate=Decimal("0.55"),
        expected_sharpe=Decimal("1.50"),
        max_backtest_drawdown_pct=Decimal("0.05"),
        expected_kelly_fraction=Decimal("0.10"),
    )
    # Drawdown 8.0% > 1.5x (7.5%) triggers immediate quarantine
    realized = StrategyRealizedMetrics(
        strategy_id="mtf_consensus_xauusd",
        total_trades=8,
        winning_trades=4,
        losing_trades=4,
        realized_drawdown_pct=Decimal("0.08"),
        realized_sharpe=Decimal("0.40"),
        realized_kelly_fraction=Decimal("0.01"),
        win_rate=Decimal("0.50"),
        profit_factor=Decimal("0.90"),
    )

    decision = monitor.evaluate_strategy(baseline, realized)
    assert decision.action_taken == "quarantine"
    assert decision.new_status == StrategyHealthStatus.QUARANTINED
    assert "exceeded quarantine limit" in decision.reason
    assert monitor.get_status("mtf_consensus_xauusd") == StrategyHealthStatus.QUARANTINED


def test_strategy_lifecycle_quarantine_negative_kelly() -> None:
    monitor = StrategyLifecycleMonitor()
    baseline = StrategyBaselineMetrics(
        strategy_id="mtf_consensus_btcusd",
        expected_win_rate=Decimal("0.55"),
        expected_sharpe=Decimal("1.50"),
        max_backtest_drawdown_pct=Decimal("0.05"),
        expected_kelly_fraction=Decimal("0.10"),
    )
    # Realized Kelly is 0 or negative after 15 trades
    realized = StrategyRealizedMetrics(
        strategy_id="mtf_consensus_btcusd",
        total_trades=15,
        winning_trades=6,
        losing_trades=9,
        realized_drawdown_pct=Decimal("0.04"),
        realized_sharpe=Decimal("0.10"),
        realized_kelly_fraction=Decimal("0.00"),
        win_rate=Decimal("0.40"),
        profit_factor=Decimal("0.95"),
    )

    decision = monitor.evaluate_strategy(baseline, realized)
    assert decision.action_taken == "quarantine"
    assert decision.new_status == StrategyHealthStatus.QUARANTINED
    assert "non-positive" in decision.reason


def test_strategy_lifecycle_quarantine_win_rate_collapse() -> None:
    monitor = StrategyLifecycleMonitor()
    baseline = StrategyBaselineMetrics(
        strategy_id="mtf_consensus_ethusd",
        expected_win_rate=Decimal("0.60"),
        expected_sharpe=Decimal("1.50"),
        max_backtest_drawdown_pct=Decimal("0.05"),
        expected_kelly_fraction=Decimal("0.10"),
    )
    # Realized win rate 25% < 0.5 * 60% = 30%
    realized = StrategyRealizedMetrics(
        strategy_id="mtf_consensus_ethusd",
        total_trades=16,
        winning_trades=4,
        losing_trades=12,
        realized_drawdown_pct=Decimal("0.04"),
        realized_sharpe=Decimal("-0.50"),
        realized_kelly_fraction=Decimal("-0.20"),
        win_rate=Decimal("0.25"),
        profit_factor=Decimal("0.50"),
    )

    decision = monitor.evaluate_strategy(baseline, realized)
    assert decision.action_taken == "quarantine"
    assert decision.new_status == StrategyHealthStatus.QUARANTINED


def test_strategy_lifecycle_graduation_to_staging() -> None:
    monitor = StrategyLifecycleMonitor()
    baseline = StrategyBaselineMetrics(
        strategy_id="mtf_consensus_usdjpy",
        expected_win_rate=Decimal("0.55"),
        expected_sharpe=Decimal("1.50"),
        max_backtest_drawdown_pct=Decimal("0.05"),
        expected_kelly_fraction=Decimal("0.10"),
    )
    # 32 trades (>= 30), Kelly 0.08 (>= 0.05), Sharpe 1.75 (>= 1.50), SQN 2.10 (>= 2.00), Drawdown 3.5% (<= 0.8 * 5% = 4.0%)
    realized = StrategyRealizedMetrics(
        strategy_id="mtf_consensus_usdjpy",
        total_trades=32,
        winning_trades=20,
        losing_trades=12,
        realized_drawdown_pct=Decimal("0.035"),
        realized_sharpe=Decimal("1.75"),
        realized_kelly_fraction=Decimal("0.08"),
        win_rate=Decimal("0.625"),
        profit_factor=Decimal("1.65"),
        realized_sqn=Decimal("2.10"),
    )

    decision = monitor.evaluate_strategy(baseline, realized)
    assert decision.action_taken == "promote"
    assert decision.new_status == StrategyHealthStatus.PROMOTED_TO_STAGING
    assert monitor.get_status("mtf_consensus_usdjpy") == StrategyHealthStatus.PROMOTED_TO_STAGING
    assert "graduation" in decision.reason

    # Zero or non-positive SQN must NEVER bypass the Option B SQN >= 2.00 gate
    for bad_sqn in (Decimal("0.00"), Decimal("-1.50")):
        realized_bad_sqn = StrategyRealizedMetrics(
            strategy_id="mtf_consensus_usdjpy",
            total_trades=32,
            winning_trades=20,
            losing_trades=12,
            realized_drawdown_pct=Decimal("0.035"),
            realized_sharpe=Decimal("1.75"),
            realized_kelly_fraction=Decimal("0.08"),
            win_rate=Decimal("0.625"),
            profit_factor=Decimal("1.65"),
            realized_sqn=bad_sqn,
        )
        blocked_decision = monitor.evaluate_strategy(baseline, realized_bad_sqn)
        assert blocked_decision.action_taken != "promote"
        assert blocked_decision.new_status != StrategyHealthStatus.PROMOTED_TO_STAGING


def test_strategy_lifecycle_manual_controls() -> None:
    monitor = StrategyLifecycleMonitor()
    strat_id = "test_strat_alpha"

    q_dec = monitor.quarantine_strategy(strat_id, reason="Manual emergency pause")
    assert q_dec.new_status == StrategyHealthStatus.QUARANTINED
    assert monitor.get_status(strat_id) == StrategyHealthStatus.QUARANTINED

    p_dec = monitor.promote_strategy(strat_id, reason="Executive council override to staging")
    assert p_dec.new_status == StrategyHealthStatus.PROMOTED_TO_STAGING
    assert monitor.get_status(strat_id) == StrategyHealthStatus.PROMOTED_TO_STAGING
    assert len(monitor.decisions_log) == 2


def test_compute_realized_metrics() -> None:
    monitor = StrategyLifecycleMonitor()
    # 6 wins (+0.02 each), 4 losses (-0.01 each) -> win rate 60%, total gain 0.12, loss 0.04 -> profit factor 3.0
    returns = [
        Decimal("0.02"),
        Decimal("-0.01"),
        Decimal("0.02"),
        Decimal("0.02"),
        Decimal("-0.01"),
        Decimal("0.02"),
        Decimal("-0.01"),
        Decimal("0.02"),
        Decimal("-0.01"),
        Decimal("0.02"),
    ]
    metrics = monitor.compute_realized_metrics(
        strategy_id="sample_audit_strategy",
        trade_returns=returns,
        peak_equity=Decimal("100000"),
        current_equity=Decimal("98000"),
    )

    assert metrics.total_trades == 10
    assert metrics.winning_trades == 6
    assert metrics.losing_trades == 4
    assert metrics.win_rate == Decimal("0.6000")
    assert metrics.profit_factor == Decimal("3.00")
    assert metrics.realized_drawdown_pct == Decimal("0.0200")
    assert metrics.realized_kelly_fraction > Decimal("0")
    assert metrics.realized_sharpe > Decimal("0")


def test_sol_usd_strict_exclusion_enforced() -> None:
    monitor = StrategyLifecycleMonitor()

    # Banned symbol in baseline
    with pytest.raises(ValueError, match="Strictly excluded"):
        StrategyBaselineMetrics(
            strategy_id="mtf_consensus_solusd",
            expected_win_rate=Decimal("0.55"),
            expected_sharpe=Decimal("1.50"),
            max_backtest_drawdown_pct=Decimal("0.05"),
            expected_kelly_fraction=Decimal("0.10"),
        )

    with pytest.raises(ValueError, match="Strictly excluded"):
        StrategyBaselineMetrics(
            strategy_id="strat_sol_usd",
            expected_win_rate=Decimal("0.55"),
            expected_sharpe=Decimal("1.50"),
            max_backtest_drawdown_pct=Decimal("0.05"),
            expected_kelly_fraction=Decimal("0.10"),
        )

    # Banned symbol in compute_realized_metrics
    with pytest.raises(ValueError, match="Strictly excluded"):
        monitor.compute_realized_metrics(
            strategy_id="sol_momentum",
            trade_returns=[Decimal("0.01")],
            peak_equity=Decimal("1000"),
            current_equity=Decimal("1000"),
        )

    # Banned symbol in validate_strategy_allowed
    with pytest.raises(ValueError, match="Strictly excluded"):
        validate_strategy_allowed("SOLUSDT_grid")


def test_option_b_institutional_graduation_gate() -> None:
    """Validate Option B: 30 soak trades, Sharpe >= 1.3, Kelly >= 0.05, SQN >= 2.0, DD <= 4%."""
    monitor = StrategyLifecycleMonitor()
    baseline = StrategyBaselineMetrics(
        strategy_id="opt_b_silverbullet_eurusd",
        expected_win_rate=Decimal("0.55"),
        expected_sharpe=Decimal("1.40"),
        max_backtest_drawdown_pct=Decimal("0.05"),
        expected_kelly_fraction=Decimal("0.08"),
    )

    # 1. Exact pass: 30 trades, Sharpe 1.45, Kelly 0.07, SQN 2.10, Drawdown 3.2%
    realized_pass = StrategyRealizedMetrics(
        strategy_id="opt_b_silverbullet_eurusd",
        total_trades=30,
        winning_trades=20,
        losing_trades=10,
        realized_drawdown_pct=Decimal("0.032"),
        realized_sharpe=Decimal("1.45"),
        realized_kelly_fraction=Decimal("0.07"),
        win_rate=Decimal("0.6667"),
        profit_factor=Decimal("1.80"),
        realized_sqn=Decimal("2.10"),
    )
    decision = monitor.evaluate_strategy(baseline, realized_pass)
    assert decision.action_taken == "promote"
    assert decision.new_status == StrategyHealthStatus.PROMOTED_TO_STAGING
    assert "Option B" in decision.reason

    # 2. Reject: only 29 trades (< 30)
    realized_few_trades = StrategyRealizedMetrics(
        strategy_id="opt_b_silverbullet_eurusd",
        total_trades=29,
        winning_trades=19,
        losing_trades=10,
        realized_drawdown_pct=Decimal("0.030"),
        realized_sharpe=Decimal("1.50"),
        realized_kelly_fraction=Decimal("0.08"),
        win_rate=Decimal("0.655"),
        profit_factor=Decimal("1.90"),
        realized_sqn=Decimal("2.20"),
    )
    assert monitor.evaluate_strategy(baseline, realized_few_trades).action_taken == "retain"

    # 3. Reject: SQN 1.85 (< 2.00)
    realized_low_sqn = StrategyRealizedMetrics(
        strategy_id="opt_b_silverbullet_eurusd",
        total_trades=22,
        winning_trades=14,
        losing_trades=8,
        realized_drawdown_pct=Decimal("0.035"),
        realized_sharpe=Decimal("1.35"),
        realized_kelly_fraction=Decimal("0.06"),
        win_rate=Decimal("0.636"),
        profit_factor=Decimal("1.60"),
        realized_sqn=Decimal("1.85"),
    )
    assert monitor.evaluate_strategy(baseline, realized_low_sqn).action_taken == "retain"

    # 4. Reject: Drawdown 4.2% (> 4.0% cap)
    realized_high_dd = StrategyRealizedMetrics(
        strategy_id="opt_b_silverbullet_eurusd",
        total_trades=25,
        winning_trades=16,
        losing_trades=9,
        realized_drawdown_pct=Decimal("0.042"),
        realized_sharpe=Decimal("1.40"),
        realized_kelly_fraction=Decimal("0.07"),
        win_rate=Decimal("0.64"),
        profit_factor=Decimal("1.70"),
        realized_sqn=Decimal("2.15"),
    )
    assert monitor.evaluate_strategy(baseline, realized_high_dd).action_taken == "retain"


def test_missing_baseline_flags_and_blocks_promotion() -> None:
    """Missing baseline must flag strategy with WARNING, take flag_missing_baseline action, and block promotion."""
    monitor = StrategyLifecycleMonitor()
    realized = StrategyRealizedMetrics(
        strategy_id="unbaselined_strat_eurusd",
        total_trades=40,
        winning_trades=28,
        losing_trades=12,
        realized_drawdown_pct=Decimal("0.02"),
        realized_sharpe=Decimal("2.10"),
        realized_kelly_fraction=Decimal("0.15"),
        win_rate=Decimal("0.70"),
        profit_factor=Decimal("2.50"),
        realized_sqn=Decimal("3.00"),
    )

    decision = monitor.evaluate_strategy(None, realized)
    assert decision.action_taken == "flag_missing_baseline"
    assert decision.new_status == StrategyHealthStatus.WARNING
    assert "lacks empirical WFO/holdout baseline metrics" in decision.reason

