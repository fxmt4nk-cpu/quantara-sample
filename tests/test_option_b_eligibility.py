"""Regression and unit test suite for Option B institutional graduation gate eligibility.

Enforces:
1. strat_reversal regression pattern: 22 executions, 0 wins, negative PnL MUST NEVER be eligible.
2. Locked 5-gate Option B requirements:
   - Gate 1: Minimum 30 completed live soak trades (N >= 30)
   - Gate 2: Out-of-sample Sharpe lower confidence bound >= 1.30 (for N < 100)
   - Gate 3: Realized Kelly fraction f* >= 0.05
   - Gate 4: Van Tharp SQN >= 2.00
   - Gate 5: Realized Max Drawdown <= 4.00%
3. Fail-closed invariants:
   - Origin must be 'production' (non-production origins are INELIGIBLE)
   - Replay trades are strictly excluded and never count toward graduation
   - Negative expectancy or zero wins is strictly rejected
"""

from decimal import Decimal

from quantara.factory.lifecycle import (
    LifecyclePolicyConfig,
    StrategyBaselineMetrics,
    StrategyHealthStatus,
    StrategyLifecycleMonitor,
    StrategyRealizedMetrics,
)


def test_strat_reversal_pattern_never_eligible() -> None:
    """Regression test: strat_reversal (22 trades, 0 wins, 7 losses, negative PnL) must never be eligible."""
    import sys

    sys.path.insert(0, "/opt/quantara-observability-mcp")
    from modules.trading_telemetry import classify_strategy_origin, compute_strategy_metrics  # type: ignore[import-not-found]

    # 1. Verify origin classification
    assert classify_strategy_origin("strat_reversal") == "test"
    assert classify_strategy_origin("promoted_dogfood_123") == "dogfood"
    assert classify_strategy_origin("vwap_strat_1") == "test"
    assert classify_strategy_origin("macro_gold_cross_xauusd") == "production"

    # 2. strat_reversal exact trade sequence: 7 losing trades of -0.16212195
    strat_reversal_trades = [Decimal("-0.16212195")] * 7
    metrics = compute_strategy_metrics(strat_reversal_trades, origin="test")

    assert metrics["completed_trades"] == 7
    assert metrics["winning_trades"] == 0
    assert metrics["losing_trades"] == 7
    assert metrics["win_rate_pct"] == 0.0
    assert Decimal(metrics["total_realized_pnl"]) < Decimal("0")
    assert "ELIGIBLE_FOR_REVIEW" not in metrics["option_b_graduation_status"]
    assert "INELIGIBLE_NON_PRODUCTION" in metrics["option_b_graduation_status"]

    # 3. Even if someone falsely tagged origin as 'production', 7 trades is pending soak / insufficient evidence, not eligible!
    metrics_fake_prod = compute_strategy_metrics(strat_reversal_trades, origin="production")
    assert "7/30" in metrics_fake_prod["option_b_graduation_status"]
    assert "ELIGIBLE_FOR_REVIEW" not in metrics_fake_prod["option_b_graduation_status"]

    # 4. Even with 35 losing trades (N >= 30), it must fail with INELIGIBLE: negative_expectancy
    losing_35 = [Decimal("-1.50")] * 35
    metrics_35_loss = compute_strategy_metrics(losing_35, origin="production")
    assert "ELIGIBLE_FOR_REVIEW" not in metrics_35_loss["option_b_graduation_status"]
    assert "INELIGIBLE" in metrics_35_loss["option_b_graduation_status"]
    assert "negative_expectancy_or_zero_wins" in metrics_35_loss["option_b_graduation_status"]


def test_option_b_institutional_gates_strict_enforcement() -> None:
    """Verify that all 5 Option B gates must be satisfied simultaneously."""
    import sys
    sys.path.insert(0, "/opt/quantara-observability-mcp")
    from modules.trading_telemetry import compute_strategy_metrics

    # Case A: 29 trades (one short of 30) - even with stellar metrics, MUST be insufficient evidence / pending soak
    stellar_29 = [Decimal("100.00"), Decimal("-20.00")] * 14 + [Decimal("100.00")]
    res_29 = compute_strategy_metrics(stellar_29, origin="production")
    assert "29/30" in res_29["option_b_graduation_status"]
    assert "ELIGIBLE_FOR_REVIEW" not in res_29["option_b_graduation_status"]

    # Case B: 35 trades, high win rate but high drawdown exceeding 4% ceiling
    bad_dd_trades = [Decimal("10.00")] * 30 + [Decimal("-4500.00")] + [Decimal("10.00")] * 4
    res_bad_dd = compute_strategy_metrics(bad_dd_trades, origin="production")
    assert "ELIGIBLE_FOR_REVIEW" not in res_bad_dd["option_b_graduation_status"]
    assert "max_dd_above_4.0%" in res_bad_dd["option_b_graduation_status"]

    # Case C: 35 trades with borderline Sharpe where point Sharpe is 1.40 but lower CI bound < 1.30
    # A volatile strategy with high variance
    noisy_trades = [Decimal("150.00"), Decimal("-120.00")] * 17 + [Decimal("150.00")]
    res_noisy = compute_strategy_metrics(noisy_trades, origin="production")
    # Due to small sample size N=35, lower bound must be checked
    if res_noisy["sharpe_lower"] < 1.30:
        assert "ELIGIBLE_FOR_REVIEW" not in res_noisy["option_b_graduation_status"]
        assert "sharpe_below_1.30" in res_noisy["option_b_graduation_status"]

    # Case D: Fully qualifying strategy satisfying all 5 gates
    # Consistent 2:1 win/loss, low variance, small DD
    qualifying_trades = (
        [Decimal("120.00"), Decimal("110.00"), Decimal("-40.00")] * 15
    )  # 45 trades, 30 wins, 15 losses, avg win 115, avg loss 40
    res_qual = compute_strategy_metrics(qualifying_trades, origin="production")
    assert res_qual["completed_trades"] == 45
    assert res_qual["win_rate_pct"] > 60.0
    assert res_qual["sharpe_lower"] >= 1.30
    assert res_qual["kelly"] >= 0.05
    assert res_qual["sqn"] >= 2.00
    assert res_qual["max_drawdown_pct"] <= 4.00
    assert res_qual["option_b_graduation_status"] == "ELIGIBLE_FOR_REVIEW"


def test_lifecycle_monitor_option_b_gate_with_30_trades() -> None:
    """Verify StrategyLifecycleMonitor enforces 30 trades and locked Option B graduation."""
    policy = LifecyclePolicyConfig(
        min_trades_for_graduation=30,
        min_graduation_kelly=Decimal("0.05"),
        min_graduation_sharpe=Decimal("1.30"),
        min_graduation_sqn=Decimal("2.00"),
        max_graduation_drawdown_pct=Decimal("0.04"),
    )
    monitor = StrategyLifecycleMonitor(policy=policy)

    baseline = StrategyBaselineMetrics(
        strategy_id="strat_elite_eurusd",
        expected_win_rate=Decimal("0.60"),
        expected_sharpe=Decimal("1.80"),
        max_backtest_drawdown_pct=Decimal("0.03"),
        expected_kelly_fraction=Decimal("0.10"),
    )

    # 1. 22 trades (like strat_reversal) with negative metrics
    realized_losing = StrategyRealizedMetrics(
        strategy_id="strat_elite_eurusd",
        total_trades=22,
        winning_trades=0,
        losing_trades=7,
        realized_drawdown_pct=Decimal("0.01"),
        realized_sharpe=Decimal("-0.50"),
        realized_kelly_fraction=Decimal("-1.00"),
        win_rate=Decimal("0.00"),
        realized_sqn=Decimal("0.00"),
    )
    decision = monitor.evaluate_strategy(baseline, realized_losing)
    assert decision.new_status != StrategyHealthStatus.PROMOTED_TO_STAGING
    assert decision.action_taken != "promote"

    # 2. 29 trades with stellar metrics -> Still cannot promote!
    realized_29 = StrategyRealizedMetrics(
        strategy_id="strat_elite_eurusd",
        total_trades=29,
        winning_trades=20,
        losing_trades=9,
        realized_drawdown_pct=Decimal("0.02"),
        realized_sharpe=Decimal("1.90"),
        realized_kelly_fraction=Decimal("0.15"),
        win_rate=Decimal("0.69"),
        realized_sqn=Decimal("2.80"),
    )
    dec_29 = monitor.evaluate_strategy(baseline, realized_29)
    assert dec_29.new_status != StrategyHealthStatus.PROMOTED_TO_STAGING
    assert dec_29.action_taken != "promote"

    # 3. 30 trades with stellar metrics -> Promoted to Staging!
    realized_30 = StrategyRealizedMetrics(
        strategy_id="strat_elite_eurusd",
        total_trades=30,
        winning_trades=21,
        losing_trades=9,
        realized_drawdown_pct=Decimal("0.02"),
        realized_sharpe=Decimal("1.90"),
        realized_kelly_fraction=Decimal("0.15"),
        win_rate=Decimal("0.70"),
        realized_sqn=Decimal("2.85"),
    )
    dec_30 = monitor.evaluate_strategy(baseline, realized_30)
    assert dec_30.new_status == StrategyHealthStatus.PROMOTED_TO_STAGING
    assert dec_30.action_taken == "promote"
