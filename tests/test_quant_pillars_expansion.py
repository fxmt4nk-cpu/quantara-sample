"""Comprehensive Unit Tests for Quantitative Pillars Expansion (Milestone M8).

Validates:
1. Pillar #20: Van Tharp System Quality Number (SQN) and institutional ratings.
2. Pillar #8: GARCH(1,1) Autoregressive Conditional Volatility Forecaster.
3. Pillar #17: Connors RSI(2) Pullback DSL Indicator.
4. Pillar #18: Dual Momentum Multi-Asset Allocator & strict SOL prohibition.
"""

from __future__ import annotations

import math
from decimal import Decimal
import pytest

from quantara.features.indicators import (
    connors_rsi_pullback,
    garch11_volatility,
    Garch11Result,
    ConnorsRsiPullbackResult,
)
from quantara.portfolio.dual_momentum import (
    DualMomentumAllocator,
    DualMomentumAllocationResult,
    DualMomentumAssetScore,
    validate_asset_allowed,
)
from quantara.validation.statistics import (
    calculate_sqn,
    classify_sqn_rating,
    SQNResult,
)


# ==============================================================================
# 1. Van Tharp System Quality Number (SQN) Tests
# ==============================================================================


def test_sqn_calculation_positive_expectancy():
    """Verify SQN calculation for consistent winning trade distribution."""
    # 25 trades with +2R win and -1R loss (70% win rate)
    pnls = [Decimal("2.0")] * 15 + [Decimal("-1.0")] * 5
    result = calculate_sqn(pnls, initial_risk=Decimal("1.0"))

    assert isinstance(result, SQNResult)
    assert result.total_trades == 20
    assert result.mean_r > Decimal("1.0")
    assert result.sqn_value > Decimal("2.0")
    assert result.passes_sqn is True
    assert result.rating in ("GOOD", "EXCELLENT", "SUPERB", "HOLY_GRAIL")


def test_sqn_ratings_classification():
    """Verify SQN rating thresholds conform to Van Tharp institutional scale."""
    assert classify_sqn_rating(Decimal("1.2")) == "POOR"
    assert classify_sqn_rating(Decimal("1.8")) == "BELOW_AVERAGE"
    assert classify_sqn_rating(Decimal("2.2")) == "AVERAGE"
    assert classify_sqn_rating(Decimal("2.8")) == "GOOD"
    assert classify_sqn_rating(Decimal("4.1")) == "EXCELLENT"
    assert classify_sqn_rating(Decimal("6.5")) == "SUPERB"
    assert classify_sqn_rating(Decimal("8.0")) == "HOLY_GRAIL"


def test_sqn_edge_cases():
    """Verify SQN handles empty, single-trade, and zero variance inputs safely."""
    # Empty
    empty_res = calculate_sqn([])
    assert empty_res.sqn_value == Decimal("0.00")
    assert empty_res.passes_sqn is False

    # Single trade
    single_res = calculate_sqn([Decimal("5.0")])
    assert single_res.sqn_value == Decimal("0.00")
    assert single_res.passes_sqn is False

    # Identical trades (zero variance)
    zero_var_res = calculate_sqn([Decimal("2.0")] * 10)
    assert zero_var_res.sqn_value == Decimal("0.00")
    assert zero_var_res.passes_sqn is False


# ==============================================================================
# 2. GARCH(1,1) Conditional Volatility Forecaster Tests
# ==============================================================================


def test_garch11_volatility_forecasting():
    """Verify GARCH(1,1) estimates recursive conditional volatility series."""
    # Synthesize realistic price sequence with volatility clustering
    prices = [Decimal("100.0")]
    for i in range(1, 100):
        # Calm regime for first 50 bars, violent shock for next 50 bars
        ret = Decimal("0.001") if i < 50 else Decimal("0.04") * (-1 if i % 2 == 0 else 1)
        prices.append(prices[-1] * (Decimal("1.0") + ret))

    res = garch11_volatility(prices, period=20, alpha=Decimal("0.08"), beta=Decimal("0.90"))

    assert isinstance(res, Garch11Result)
    assert len(res.conditional_volatility) == 100
    assert len(res.conditional_variance) == 100
    assert res.persistence == Decimal("0.9800")
    assert res.long_run_variance > Decimal("0")

    # High volatility regime should yield significantly higher conditional volatility
    calm_vol = res.conditional_volatility[45]
    shock_vol = res.conditional_volatility[75]
    assert calm_vol is not None and shock_vol is not None
    assert shock_vol > calm_vol


def test_garch11_stationarity_guard():
    """Verify GARCH(1,1) rejects non-stationary or invalid parameter choices."""
    prices = [Decimal("100.0")] * 30
    with pytest.raises(ValueError, match="alpha \\+ beta < 1.0"):
        # alpha + beta >= 1.0 violates covariance stationarity
        garch11_volatility(prices, alpha=Decimal("0.50"), beta=Decimal("0.60"))

    with pytest.raises(ValueError, match="alpha >= 0"):
        garch11_volatility(prices, alpha=Decimal("-0.10"), beta=Decimal("0.80"))


# ==============================================================================
# 3. Connors RSI(2) Pullback Indicator Tests
# ==============================================================================


def test_connors_rsi_pullback_signals():
    """Verify Connors RSI(2) triggers bullish pullback and bearish rally signals."""
    # Strong upward trending series with a 2-bar oversold dip above SMA(10)
    prices = [Decimal(str(100 + i * 5)) for i in range(30)]
    prices[25] = Decimal("210.0")
    prices[26] = Decimal("204.0")

    res = connors_rsi_pullback(
        prices,
        ma_period=10,
        rsi_period=2,
        oversold_threshold=Decimal("20.0"),
    )

    assert isinstance(res, ConnorsRsiPullbackResult)
    assert len(res.signal) == 30
    assert len(res.rsi2) == 30
    assert len(res.sma_trend) == 30

    # At bar 26, RSI(2) is ~18.5 (< 20.0) while price (204.0) > SMA10 (203.4), triggering Buy (+1.0)
    sig_at_dip = res.signal[26]
    assert sig_at_dip == Decimal("1.0")


# ==============================================================================
# 4. Dual Momentum Allocator Tests & SOL Prohibition
# ==============================================================================


def test_dual_momentum_allocation_normal_regime():
    """Verify Dual Momentum correctly ranks multi-asset returns and allocates weights."""
    returns = {
        "XAU/USD": Decimal("0.12"),  # Rank 1: Gold surging
        "BTC/USD": Decimal("0.08"),  # Rank 2: Crypto positive
        "EUR/USD": Decimal("0.02"),  # Rank 3: Forex moderate
        "GBP/USD": Decimal("-0.01"), # Rank 4: Negative absolute return
        "USD/JPY": Decimal("-0.05"), # Rank 5: Negative absolute return
        "ETH/USD": Decimal("-0.08"), # Rank 6: Negative absolute return
    }

    allocator = DualMomentumAllocator(hurdle_rate=Decimal("0.0"), top_k=2)
    alloc_res = allocator.allocate(returns)

    assert isinstance(alloc_res, DualMomentumAllocationResult)
    assert alloc_res.active_assets_count == 2
    # Top 2 positive assets are XAU/USD and BTC/USD
    assert "XAU/USD" in alloc_res.weights
    assert "BTC/USD" in alloc_res.weights
    assert alloc_res.weights["XAU/USD"] == Decimal("0.5000")
    assert alloc_res.weights["BTC/USD"] == Decimal("0.5000")
    # Negative assets received zero active weight
    assert "GBP/USD" not in alloc_res.weights or alloc_res.weights.get("GBP/USD") == Decimal("0")


def test_dual_momentum_complete_risk_off_cash():
    """Verify Dual Momentum shifts 100% of capital to defensive cash when all assets are negative."""
    returns = {
        "XAU/USD": Decimal("-0.05"),
        "BTC/USD": Decimal("-0.15"),
        "EUR/USD": Decimal("-0.02"),
        "GBP/USD": Decimal("-0.04"),
        "USD/JPY": Decimal("-0.01"),
        "ETH/USD": Decimal("-0.10"),
    }

    allocator = DualMomentumAllocator(hurdle_rate=Decimal("0.0"), top_k=3, cash_symbol="USD_CASH")
    alloc_res = allocator.allocate(returns)

    assert alloc_res.active_assets_count == 0
    assert alloc_res.cash_weight == Decimal("1.0000")
    assert alloc_res.weights["USD_CASH"] == Decimal("1.0000")


def test_dual_momentum_strictly_prohibits_sol():
    """Verify hard non-negotiable invariant: SOL/USD and SOLUSDT are strictly blocked."""
    allocator = DualMomentumAllocator()

    prohibited_payloads = [
        {"SOL/USD": Decimal("0.25"), "BTC/USD": Decimal("0.10")},
        {"SOLUSDT": Decimal("0.30"), "ETH/USD": Decimal("0.05")},
        {"SOL_USD": Decimal("0.15")},
    ]

    for payload in prohibited_payloads:
        with pytest.raises(ValueError, match="CRITICAL: Symbol '.*' is strictly prohibited"):
            allocator.allocate(payload)
