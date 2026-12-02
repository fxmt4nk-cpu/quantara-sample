"""Unit tests for Carry Volatility Skew and Multi-Timeframe Trend templates."""

from decimal import Decimal
from uuid import uuid4

from quantara.features.indicators import carry_vol_skew
from quantara.features.registry import default_registry
from quantara.strategies.templates import build_carry_regime_spec, build_mtf_trend_spec


def test_carry_vol_skew_calculation():
    # 70 flat/calm candles
    base_price = Decimal("150.00")
    calm_prices = [
        base_price + (Decimal("0.05") if i % 2 == 0 else Decimal("-0.05")) for i in range(70)
    ]
    calm_skew = carry_vol_skew(calm_prices, short_period=14, long_period=60)
    # At index 65 (warmed up), skew ratio should be near 1.0 (calm regime)
    assert calm_skew[65] is not None
    assert Decimal("0.8") <= calm_skew[65] <= Decimal("1.2")

    # Add volatility shock in last 14 candles (spiking short-term variance)
    shock_prices = list(calm_prices)
    for i in range(56, 70):
        step = Decimal("3.50") if i % 2 == 0 else Decimal("-3.50")
        shock_prices[i] = shock_prices[i - 1] + step

    shock_skew = carry_vol_skew(shock_prices, short_period=14, long_period=60)
    # Volatility spike must produce a skew ratio > 1.5 ("Bad Carry" crash warning)
    assert shock_skew[69] is not None
    assert shock_skew[69] > Decimal("1.5")


def test_carry_vol_skew_registry():
    registry = default_registry()
    spec = registry.get("carry_vol_skew", "1.0.0")
    assert spec.name == "carry_vol_skew"
    assert "short_period" in spec.parameters
    assert "long_period" in spec.parameters


def test_build_mtf_trend_spec_canonical():
    spec = build_mtf_trend_spec(
        strategy_key="mtf_btc_test",
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        instruments=("BTC/USD",),
        timeframes=("M5",),
        fast_period=10,
        slow_period=30,
        multiplier=12,
    )
    assert spec.strategy_key == "mtf_btc_test"
    assert len(spec.inputs) == 3
    assert spec.inputs[0].feature == "mtf_bias@1.0.0"
    assert spec.inputs[1].feature == "liquidity_sweep@1.0.0"
    assert spec.entry.condition.op == "eq"
    assert spec.entry.condition.a == "mtf_bias_val"


def test_build_carry_regime_spec_canonical():
    spec = build_carry_regime_spec(
        strategy_key="carry_usdjpy_test",
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        instruments=("USD/JPY",),
        timeframes=("M15",),
        short_vol_period=14,
        long_vol_period=60,
    )
    assert spec.strategy_key == "carry_usdjpy_test"
    assert len(spec.inputs) == 2
    assert spec.inputs[0].feature == "carry_vol_skew@1.0.0"
    assert spec.entry.condition.op == "lte"
    assert spec.exit.signal is not None
    assert spec.exit.signal.op == "gte"
