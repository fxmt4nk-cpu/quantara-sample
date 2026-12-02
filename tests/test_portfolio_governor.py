"""Unit tests for Portfolio Capital Governor (Quantara v2.1)."""

from decimal import Decimal
import pytest

from quantara.portfolio.governor import (
    AllocationDecision,
    PortfolioCapitalGovernor,
    StrategyAllocationRequest,
)


def test_portfolio_governor_approves_safe_request() -> None:
    # $5,000 equity, max agg risk 2% = $100.00. Max instrument risk 1% = $50.00
    governor = PortfolioCapitalGovernor(account_equity=Decimal("5000.00"))

    req = StrategyAllocationRequest(
        strategy_id="strat_01",
        symbol="EURUSD",
        direction="long",
        requested_risk_amount=Decimal("25.00"),
        stop_loss_pips=Decimal("20.0"),
    )
    decision = governor.evaluate_allocation(req)
    assert decision.approved is True
    assert decision.allocated_risk_amount == Decimal("25.00")
    assert decision.scale_factor == Decimal("1.0")


def test_portfolio_governor_correlation_trimming() -> None:
    governor = PortfolioCapitalGovernor(account_equity=Decimal("5000.00"))

    # Register first USD long trade
    req1 = StrategyAllocationRequest(
        strategy_id="strat_01",
        symbol="EURUSD",
        direction="long",
        requested_risk_amount=Decimal("25.00"),
        stop_loss_pips=Decimal("20.0"),
    )
    governor.register_position("trade_01", req1)

    # Second USD long trade arrives (GBPUSD long) -> should be scaled to 75% ($18.75)
    req2 = StrategyAllocationRequest(
        strategy_id="strat_02",
        symbol="GBPUSD",
        direction="long",
        requested_risk_amount=Decimal("25.00"),
        stop_loss_pips=Decimal("25.0"),
    )
    decision = governor.evaluate_allocation(req2)
    assert decision.approved is True
    assert decision.scale_factor == Decimal("0.75")
    assert decision.allocated_risk_amount == Decimal("18.75")


def test_portfolio_governor_rejects_on_instrument_concentration() -> None:
    governor = PortfolioCapitalGovernor(account_equity=Decimal("5000.00"))
    # Max instrument risk is 1% of $5k = $50.00

    # Register $40.00 risk on XAUUSD
    req1 = StrategyAllocationRequest(
        strategy_id="gold_01",
        symbol="XAUUSD",
        direction="long",
        requested_risk_amount=Decimal("40.00"),
        stop_loss_pips=Decimal("15.0"),
    )
    governor.register_position("trade_gold_01", req1)

    # Attempt to add another $20.00 on XAUUSD -> $60.00 > $50.00 limit -> REJECT
    req2 = StrategyAllocationRequest(
        strategy_id="gold_02",
        symbol="XAUUSD",
        direction="long",
        requested_risk_amount=Decimal("20.00"),
        stop_loss_pips=Decimal("15.0"),
    )
    decision = governor.evaluate_allocation(req2)
    assert decision.approved is False
    assert "concentration limit reached" in (decision.rejection_reason or "")


def test_portfolio_governor_rejects_on_aggregate_risk_ceiling() -> None:
    governor = PortfolioCapitalGovernor(account_equity=Decimal("5000.00"))
    # Max aggregate risk is $100.00

    # Fill $90.00 across 3 trades
    for i in range(3):
        governor.register_position(
            f"trade_{i}",
            StrategyAllocationRequest(
                strategy_id=f"strat_{i}",
                symbol=f"SYM_{i}",
                direction="long",
                requested_risk_amount=Decimal("30.00"),
                stop_loss_pips=Decimal("20.0"),
            ),
        )

    # Attempt to request $25.00 -> total $115 > $100 -> only $10 headroom (< 50% of request) -> REJECT
    req = StrategyAllocationRequest(
        strategy_id="strat_overflow",
        symbol="NEW_SYM",
        direction="long",
        requested_risk_amount=Decimal("25.00"),
        stop_loss_pips=Decimal("20.0"),
    )
    decision = governor.evaluate_allocation(req)
    assert decision.approved is False
    assert "ceiling breached" in (decision.rejection_reason or "")


def test_portfolio_governor_kelly_qualifies_and_calibrates_risk() -> None:
    governor = PortfolioCapitalGovernor(account_equity=Decimal("5000.00"))
    # Request $50 risk, but specify strong edge metrics (60% win, 2.0 payoff, 100 sample)
    req = StrategyAllocationRequest(
        strategy_id="strat_kelly_valid",
        symbol="EURUSD",
        direction="long",
        requested_risk_amount=Decimal("50.00"),
        stop_loss_pips=Decimal("20.0"),
        win_probability=Decimal("0.60"),
        net_reward_risk=Decimal("2.00"),
        sample_size=100,
        fractional_multiplier=Decimal("0.25"),
    )
    decision = governor.evaluate_allocation(req)
    assert decision.approved is True
    # Quarter Kelly on ~0.26 conservative f* = ~0.065 => ~$325, clamped by max single instrument $50
    assert decision.allocated_risk_amount == Decimal("50.00")
    assert decision.scale_factor == Decimal("1.0")


def test_portfolio_governor_kelly_rejects_negative_edge() -> None:
    governor = PortfolioCapitalGovernor(account_equity=Decimal("5000.00"))
    # Negative expectation: 35% win rate, 1.0 payoff
    req = StrategyAllocationRequest(
        strategy_id="strat_kelly_losing",
        symbol="EURUSD",
        direction="long",
        requested_risk_amount=Decimal("25.00"),
        stop_loss_pips=Decimal("20.0"),
        win_probability=Decimal("0.35"),
        net_reward_risk=Decimal("1.00"),
        sample_size=100,
    )
    decision = governor.evaluate_allocation(req)
    assert decision.approved is False
    assert "Kelly negative edge" in (decision.rejection_reason or "")


def test_portfolio_governor_kelly_insufficient_sample_falls_back() -> None:
    governor = PortfolioCapitalGovernor(account_equity=Decimal("5000.00"))
    # Small sample (15 < 30 min): Kelly falls back to standard requested risk seamlessly
    req = StrategyAllocationRequest(
        strategy_id="strat_kelly_small_sample",
        symbol="EURUSD",
        direction="long",
        requested_risk_amount=Decimal("25.00"),
        stop_loss_pips=Decimal("20.0"),
        win_probability=Decimal("0.70"),
        net_reward_risk=Decimal("2.00"),
        sample_size=15,
    )
    decision = governor.evaluate_allocation(req)
    assert decision.approved is True
    assert decision.allocated_risk_amount == Decimal("25.00")


def test_portfolio_governor_rejects_directional_conflict() -> None:
    governor = PortfolioCapitalGovernor(account_equity=Decimal("5000.00"))
    # Register existing active Long trade on EURUSD
    active_long = StrategyAllocationRequest(
        strategy_id="strat_trend_long",
        symbol="EURUSD",
        direction="long",
        requested_risk_amount=Decimal("20.00"),
        stop_loss_pips=Decimal("15.0"),
    )
    governor.register_position("trade_eur_long", active_long)

    # Candidate Short trade arrives on EURUSD -> Must be rejected to prevent self-hedging cannibalization
    conflicting_short = StrategyAllocationRequest(
        strategy_id="strat_meanrev_short",
        symbol="EURUSD",
        direction="short",
        requested_risk_amount=Decimal("20.00"),
        stop_loss_pips=Decimal("15.0"),
    )
    decision = governor.evaluate_allocation(conflicting_short)
    assert decision.approved is False
    assert "Directional conflict" in (decision.rejection_reason or "")


def test_portfolio_governor_rejects_duplicate_strategy_position() -> None:
    governor = PortfolioCapitalGovernor(account_equity=Decimal("5000.00"))
    # Register existing trade from strat_alpha on XAUUSD
    active_gold = StrategyAllocationRequest(
        strategy_id="strat_alpha",
        symbol="XAUUSD",
        direction="long",
        requested_risk_amount=Decimal("25.00"),
        stop_loss_pips=Decimal("20.0"),
    )
    governor.register_position("trade_gold_alpha", active_gold)

    # strat_alpha attempts to open a duplicate long position on XAUUSD -> Must be blocked
    duplicate_gold = StrategyAllocationRequest(
        strategy_id="strat_alpha",
        symbol="XAUUSD",
        direction="long",
        requested_risk_amount=Decimal("25.00"),
        stop_loss_pips=Decimal("20.0"),
    )
    decision = governor.evaluate_allocation(duplicate_gold)
    assert decision.approved is False
    assert "Duplicate position conflict" in (decision.rejection_reason or "")

