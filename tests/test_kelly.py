"""Comprehensive unit tests for Quantara Kelly Criterion Engine (ADR-12, ADR-18)."""

from decimal import Decimal
import pytest

from quantara.risk.kelly import (
    KellyCalculationRequest,
    KellyConfidenceStatus,
    KellyEngine,
    PositionSizingRequest,
    calculate_binary_kelly,
    calculate_laplace_smoothed_probability,
    calculate_position_size,
    calculate_wilson_lower_bound,
    optimize_log_utility,
)


def test_binary_kelly_positive_edge():
    # 60% win rate, 2:1 payoff => f* = 0.6 - (0.4 / 2.0) = 0.40 (40%)
    f_star = calculate_binary_kelly(
        win_probability=Decimal("0.60"),
        net_reward_risk=Decimal("2.00"),
    )
    assert f_star == Decimal("0.40")


def test_binary_kelly_negative_edge():
    # 40% win rate, 1:1 payoff => f* = 0.4 - (0.6 / 1.0) = -0.20
    f_star = calculate_binary_kelly(
        win_probability=Decimal("0.40"),
        net_reward_risk=Decimal("1.00"),
    )
    assert f_star == Decimal("-0.20")


def test_binary_kelly_zero_edge():
    # 50% win rate, 1:1 payoff => f* = 0.5 - (0.5 / 1.0) = 0.0
    f_star = calculate_binary_kelly(
        win_probability=Decimal("0.50"),
        net_reward_risk=Decimal("1.00"),
    )
    assert f_star == Decimal("0.0")


def test_binary_kelly_boundary_conditions():
    assert calculate_binary_kelly(Decimal("0.0"), Decimal("2.0")) == Decimal("0.0")
    assert calculate_binary_kelly(Decimal("1.0"), Decimal("2.0")) == Decimal("1.0")
    assert calculate_binary_kelly(Decimal("0.6"), Decimal("0.0")) == Decimal("0.0")
    assert calculate_binary_kelly(Decimal("0.6"), Decimal("-1.0")) == Decimal("0.0")


def test_wilson_lower_bound_discount():
    # Large sample (1000) should have very tight discount
    lower_1000 = calculate_wilson_lower_bound(
        win_probability=Decimal("0.60"),
        sample_size=1000,
        confidence_z=Decimal("1.96"),
    )
    # Small sample (50) should have significant discount
    lower_50 = calculate_wilson_lower_bound(
        win_probability=Decimal("0.60"),
        sample_size=50,
        confidence_z=Decimal("1.96"),
    )
    assert lower_1000 > lower_50
    assert lower_50 < Decimal("0.60")
    assert lower_50 > Decimal("0.40")


def test_laplace_smoothed_probability():
    # 0 wins in 0 trades => 1 / 2 = 50% prior
    assert calculate_laplace_smoothed_probability(0, 0) == Decimal("0.5")
    # 5 wins in 10 trades => 6 / 12 = 50%
    assert calculate_laplace_smoothed_probability(5, 10) == Decimal("0.5")
    # 8 wins in 10 trades => 9 / 12 = 75% (pulled down from 80%)
    assert calculate_laplace_smoothed_probability(8, 10) == Decimal("0.75")


def test_kelly_engine_qualified_proposal():
    engine = KellyEngine()
    req = KellyCalculationRequest(
        strategy_id="test_mtf_trend",
        win_probability=Decimal("0.60"),
        net_reward_risk=Decimal("2.00"),
        sample_size=100,
        fractional_multiplier=Decimal("0.25"),  # Quarter Kelly
    )
    res = engine.evaluate(req)
    assert res.has_edge is True
    assert res.confidence_status == KellyConfidenceStatus.QUALIFIED
    assert res.raw_kelly_fraction == Decimal("0.400000")
    assert res.applied_fractional_multiplier == Decimal("0.25")
    # Conservative Kelly will be slightly lower than raw 0.40, e.g. ~0.26 => Quarter Kelly ~0.065
    assert Decimal("0.04") < res.proposed_risk_fraction < Decimal("0.10")


def test_kelly_engine_rejects_insufficient_sample():
    engine = KellyEngine()
    req = KellyCalculationRequest(
        strategy_id="new_strategy",
        win_probability=Decimal("0.70"),
        net_reward_risk=Decimal("2.00"),
        sample_size=15,  # below minimum 30
    )
    res = engine.evaluate(req)
    assert res.has_edge is False
    assert res.confidence_status == KellyConfidenceStatus.INSUFFICIENT_SAMPLE
    assert res.proposed_risk_fraction == Decimal("0.0")
    assert "below minimum threshold" in (res.rejection_reason or "")


def test_kelly_engine_rejects_negative_edge():
    engine = KellyEngine()
    req = KellyCalculationRequest(
        strategy_id="losing_strategy",
        win_probability=Decimal("0.35"),
        net_reward_risk=Decimal("1.20"),
        sample_size=100,
    )
    res = engine.evaluate(req)
    assert res.has_edge is False
    assert res.confidence_status == KellyConfidenceStatus.NEGATIVE_EDGE
    assert res.proposed_risk_fraction == Decimal("0.0")


def test_optimize_log_utility_synthetic_series():
    # Sequence of returns with positive expectation
    # 6 wins (+2.0R) and 4 losses (-1.0R)
    trade_returns = [
        Decimal("2.0"), Decimal("-1.0"), Decimal("2.0"), Decimal("2.0"),
        Decimal("-1.0"), Decimal("2.0"), Decimal("-1.0"), Decimal("2.0"),
        Decimal("-1.0"), Decimal("2.0")
    ]
    opt_f = optimize_log_utility(trade_returns, max_risk_bound=Decimal("0.25"))
    assert opt_f > Decimal("0.0")
    assert opt_f <= Decimal("0.25")


def test_optimize_log_utility_losing_series():
    # Sequence of returns with negative expectation
    trade_returns = [
        Decimal("-1.0"), Decimal("-1.0"), Decimal("-1.0"), Decimal("0.5")
    ]
    opt_f = optimize_log_utility(trade_returns, max_risk_bound=Decimal("0.25"))
    assert opt_f == Decimal("0.0")


def test_position_sizing_conservative_rounding_down():
    # Account: $10,000, 1% risk ($100 budget)
    # EUR/USD Long: Entry 1.0850, SL 1.0830 (20 pips)
    # Tick size 0.0001 (1 pip), Tick value $10 per lot
    # Risk per lot = 20 pips * $10 = $200
    # Raw quantity = $100 / $200 = 0.50 lots
    req = PositionSizingRequest(
        account_equity=Decimal("10000.00"),
        risk_fraction=Decimal("0.01"),
        entry_price=Decimal("1.0850"),
        stop_loss_price=Decimal("1.0830"),
        tick_size=Decimal("0.0001"),
        tick_value=Decimal("10.00"),
        lot_step=Decimal("0.01"),
        min_lot=Decimal("0.01"),
        max_lot=Decimal("100.00"),
    )
    res = calculate_position_size(req)
    assert res.proposed_risk_amount == Decimal("100.00")
    assert res.rounded_quantity == Decimal("0.50")
    assert res.effective_risk_amount == Decimal("100.00")
    assert res.clamped_by_max_lot is False
    assert res.rejected_by_min_lot is False


def test_position_sizing_never_exceeds_budget():
    # Test fractional lot step rounding
    # Suppose raw quantity = 0.1287 lots, step = 0.01
    # ROUND_DOWN must yield 0.12 (NOT 0.13, which would exceed risk budget)
    req = PositionSizingRequest(
        account_equity=Decimal("5000.00"),
        risk_fraction=Decimal("0.005"),  # $25 risk
        entry_price=Decimal("1.0850"),
        stop_loss_price=Decimal("1.0833"),  # 17 pips
        tick_size=Decimal("0.0001"),
        tick_value=Decimal("10.00"),  # $170 risk per lot
        lot_step=Decimal("0.01"),     # raw = 25 / 170 = 0.147058... lots
        min_lot=Decimal("0.01"),
        max_lot=Decimal("10.00"),
    )
    res = calculate_position_size(req)
    assert res.rounded_quantity == Decimal("0.14")
    # Effective risk must be strictly <= proposed risk ($25)
    assert res.effective_risk_amount <= res.proposed_risk_amount
    assert res.effective_risk_amount == Decimal("0.14") * Decimal("170.00")  # $23.80


def test_position_sizing_min_lot_rejection():
    # Very small risk ($2) where required size < min_lot (0.10)
    req = PositionSizingRequest(
        account_equity=Decimal("1000.00"),
        risk_fraction=Decimal("0.002"),  # $2
        entry_price=Decimal("1.0850"),
        stop_loss_price=Decimal("1.0800"),  # 50 pips = $500/lot
        tick_size=Decimal("0.0001"),
        tick_value=Decimal("10.00"),
        lot_step=Decimal("0.01"),
        min_lot=Decimal("0.10"),  # min lot is 0.10 ($50 risk)
        max_lot=Decimal("10.00"),
    )
    res = calculate_position_size(req)
    assert res.rejected_by_min_lot is True
    assert res.rounded_quantity == Decimal("0.0")
