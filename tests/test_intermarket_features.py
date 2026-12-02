"""Unit tests for institutional cross-asset mathematical features (TASK-INTERMARKET)."""

from __future__ import annotations

import math
from decimal import Decimal

import pytest

from quantara.features.indicators import (
    intermarket_spread_zscore,
    lead_lag_cross_correlation,
    ornstein_uhlenbeck_half_life,
)
from quantara.features.regime_detector import MacroRegime, classify_macro_regime
from quantara.features.registry import default_registry


def test_intermarket_spread_zscore_basic():
    # Synthetic prices for asset A (Gold) and asset B (Treasury Yield)
    p_a = [Decimal(str(2000 + i * 2)) for i in range(100)]
    p_b = [Decimal(str(100 + i * 0.5)) for i in range(100)]

    res = intermarket_spread_zscore(p_a, p_b, period=20)
    assert len(res.spread) == 100
    assert len(res.zscore) == 100

    # First 19 outputs must be None (warmup)
    for i in range(19):
        assert res.zscore[i] is None

    # Valid outputs starting at period - 1
    assert res.zscore[19] is not None
    assert isinstance(res.zscore[19], Decimal)
    assert res.mean[19] is not None
    assert res.std[19] is not None


def test_lead_lag_cross_correlation_synthetic():
    # Asset Y leads Asset X by exactly 2 bars: X[t] = Y[t-2]
    import random
    random.seed(42)
    base_returns = [Decimal(str(round(random.gauss(0, 0.01), 6))) for _ in range(120)]
    
    # Construct synthetic price series
    prices_y = [Decimal("100.0")]
    for r in base_returns:
        prices_y.append(prices_y[-1] * (Decimal("1.0") + r))

    prices_x = [Decimal("100.0")] * 3
    for r in base_returns[:-2]:
        prices_x.append(prices_x[-1] * (Decimal("1.0") + r))

    res = lead_lag_cross_correlation(prices_x, prices_y, lookback=40, max_lag=4)
    assert len(res.optimal_lag) == len(prices_x)

    # In the mature period, Y should lead X (tau > 0)
    valid_lags = [int(v) for v in res.optimal_lag if v is not None]
    assert len(valid_lags) > 0
    # Average optimal lag should be positive (indicating Y leads X)
    assert any(lag > 0 for lag in valid_lags)


def test_ornstein_uhlenbeck_half_life():
    # Synthetic mean-reverting spread: y_t = 0.8 * y_{t-1} + noise
    # Expected theta = -(0.8 - 1.0) = 0.20
    # Expected half-life = ln(2) / 0.20 ~= 3.46 bars
    import random
    random.seed(42)
    spread = [Decimal("0.0")]
    for _ in range(100):
        prev = spread[-1]
        noise = Decimal(str(round(random.gauss(0, 0.05), 6)))
        next_val = Decimal("0.8") * prev + noise
        spread.append(next_val)

    res = ornstein_uhlenbeck_half_life(spread, period=30)
    assert len(res.theta) == len(spread)
    valid_hl = [float(v) for v in res.half_life if v is not None]
    assert len(valid_hl) > 0
    # Half-life should be positive and finite
    assert all(hl > 0 for hl in valid_hl)
    # Average half life should be reasonably close to ~3.5
    avg_hl = sum(valid_hl) / len(valid_hl)
    assert 1.0 < avg_hl < 15.0


def test_classify_macro_regime():
    # 1. Liquidity Shock (Margin Call Cash Dash)
    snap = classify_macro_regime(
        equity_ret=Decimal("-0.045"),
        dollar_ret=Decimal("0.020"),
        gold_ret=Decimal("-0.025"),
    )
    assert snap.regime == MacroRegime.LIQUIDITY_SHOCK

    # 2. Risk Off (Safe haven flight to Gold)
    snap = classify_macro_regime(
        equity_ret=Decimal("-0.025"),
        dollar_ret=Decimal("0.002"),
        gold_ret=Decimal("0.015"),
    )
    assert snap.regime == MacroRegime.RISK_OFF

    # 3. Debasement (Gold surging, USD falling)
    snap = classify_macro_regime(
        equity_ret=Decimal("0.002"),
        dollar_ret=Decimal("-0.012"),
        gold_ret=Decimal("0.025"),
    )
    assert snap.regime == MacroRegime.DEBASEMENT

    # 4. Risk On (Equities expanding)
    snap = classify_macro_regime(
        equity_ret=Decimal("0.018"),
        dollar_ret=Decimal("-0.002"),
        gold_ret=Decimal("0.001"),
    )
    assert snap.regime == MacroRegime.RISK_ON


def test_registry_registration():
    reg = default_registry()
    names = reg.names()
    assert "intermarket_spread_zscore" in names
    assert "lead_lag_cross_correlation" in names
    assert "ornstein_uhlenbeck_half_life" in names
