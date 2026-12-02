"""Unit tests for Phase 8 Multi-Asset Risk Parity and Volatility Targeting Engine."""

from decimal import Decimal

from quantara.portfolio.risk_parity import MultiAssetRiskParityEngine


def test_inverse_vol_weights_sum_to_one():
    engine = MultiAssetRiskParityEngine()
    vols = {
        "BTCUSD": Decimal("60.0"),
        "ETHUSD": Decimal("70.0"),
        "EURUSD": Decimal("8.0"),
    }
    weights = engine.calculate_inverse_vol_weights(vols)
    assert len(weights) == 3
    # EURUSD has lowest volatility, must have highest weight
    assert weights["EURUSD"] > weights["BTCUSD"] > weights["ETHUSD"]
    total = sum(weights.values())
    assert Decimal("0.999") <= total <= Decimal("1.001")


def test_hierarchical_risk_parity_budgeting():
    engine = MultiAssetRiskParityEngine(target_annual_vol_pct=Decimal("15.0"))
    vols = {
        "BTCUSD": Decimal("65.0"),
        "SOLUSD": Decimal("85.0"),
        "EURUSD": Decimal("7.5"),
        "GBPUSD": Decimal("8.5"),
        "USDJPY": Decimal("10.0"),
        "XAUUSD": Decimal("16.0"),
    }
    alloc = engine.allocate_hierarchical_risk_parity(vols, account_balance=Decimal("1000.00"))
    assert len(alloc.weights) == 6

    # Verify total weights sum to 1.0000
    total_w = sum(alloc.weights.values())
    assert Decimal("0.999") <= total_w <= Decimal("1.001")

    # Crypto cluster total weight should respect ~30% budget
    crypto_w = alloc.weights["BTCUSD"] + alloc.weights["SOLUSD"]
    assert Decimal("0.25") <= crypto_w <= Decimal("0.35")

    # Forex cluster should have higher weight due to lower volatility and higher budget
    forex_w = alloc.weights["EURUSD"] + alloc.weights["GBPUSD"] + alloc.weights["USDJPY"]
    assert forex_w > crypto_w

    # Realized vol scaling: target is 15%, realized ~20-30%, scale must be < 1.0
    assert Decimal("0.3") <= alloc.volatility_scale <= Decimal("1.0")


def test_asset_class_and_budget_mapping():
    engine = MultiAssetRiskParityEngine()
    assert engine.get_asset_class("BTCUSD") == "CRYPTO"
    assert engine.get_asset_class("EUR/USD") == "FOREX"
    assert engine.get_asset_class("XAUUSD") == "METALS"

    assert engine.get_asset_class_budget("BTCUSD") == Decimal("0.30")
    assert engine.get_asset_class_budget("EURUSD") == Decimal("0.45")
    assert engine.get_asset_class_budget("XAUUSD") == Decimal("0.25")


def test_annualized_volatility_estimation():
    engine = MultiAssetRiskParityEngine()
    # 20 flat closes -> near zero volatility (floored at 1.0)
    flat_closes = [Decimal("100.00") for _ in range(20)]
    assert engine.estimate_annualized_vol(flat_closes) == Decimal("1.00")

    # Alternating prices -> positive volatility
    volatile_closes = [Decimal("100.00") if i % 2 == 0 else Decimal("102.00") for i in range(30)]
    vol = engine.estimate_annualized_vol(volatile_closes, timeframe_minutes=15)
    assert vol > Decimal("5.0")


def test_volatility_scaling_and_risk_sizing():
    from quantara.trading.setups import calculate_risk_position_size

    engine = MultiAssetRiskParityEngine(target_annual_vol_pct=Decimal("15.0"))

    # When realized vol is 30% (2x target), vol_scale should be 0.50
    scale = engine.get_volatility_scale("ETHUSD", realized_vol_pct=Decimal("30.0"))
    assert scale == Decimal("0.50")

    # Unscaled sizing (1% of $1,000 = $10 risk)
    # Entry 2000, SL 1980 (SL dist 20). Budget $10 -> 0.50 ETH
    res_unscaled = calculate_risk_position_size(
        symbol="ETHUSD",
        account_balance=Decimal("1000.00"),
        entry_price=Decimal("2000.00"),
        stop_loss=Decimal("1980.00"),
        risk_pct=Decimal("1.0"),
        volatility_scale=Decimal("1.0"),
    )
    # Scaled with 0.50 vol_scale -> budget $5 -> 0.25 ETH
    res_scaled = calculate_risk_position_size(
        symbol="ETHUSD",
        account_balance=Decimal("1000.00"),
        entry_price=Decimal("2000.00"),
        stop_loss=Decimal("1980.00"),
        risk_pct=Decimal("1.0"),
        volatility_scale=scale,
    )
    assert res_scaled.quantity < res_unscaled.quantity
    assert res_scaled.quantity == Decimal("0.25")


def test_usd_skew_inventory_penalty():
    engine = MultiAssetRiskParityEngine()
    total_equity = Decimal("10000.00")

    # 1. Starting with Long EUR/USD ($2,000) and Long GBP/USD ($1,500)
    # EUR/USD (-1 loading) -> -$2,000 USD exp
    # GBP/USD (-1 loading) -> -$1,500 USD exp
    # Current net USD exposure = -$3,500 (35% short USD)
    positions = {
        "EURUSD": Decimal("2000.00"),
        "GBPUSD": Decimal("1500.00"),
    }

    # Case A: Adding another Long XAU/USD ($1,500) increases short USD to -$5,000 (50% skew)
    # Under lambda=2.0, exp(-2.0 * 0.50) = exp(-1.0) = 0.37 multiplier
    mult, permitted = engine.calculate_inventory_penalty(
        current_positions=positions,
        candidate_symbol="XAUUSD",
        candidate_side="LONG",
        candidate_notional=Decimal("1500.00"),
        total_equity=total_equity,
    )
    assert permitted is True
    assert Decimal("0.30") <= mult <= Decimal("0.40")

    # Case B: Adding an extreme Long AUD/USD ($3,000) pushes skew to -$6,500 (65% > 60% max limit)
    # Must be rejected (permitted=False, mult=0.0)
    mult_blocked, permitted_blocked = engine.calculate_inventory_penalty(
        current_positions=positions,
        candidate_symbol="AUDUSD",
        candidate_side="LONG",
        candidate_notional=Decimal("3000.00"),
        total_equity=total_equity,
        max_usd_skew_ratio=Decimal("0.60"),
    )
    assert permitted_blocked is False
    assert mult_blocked == Decimal("0.0")

    # Case C: Adding Long USD/JPY ($2,000) hedges USD exposure!
    # USD/JPY (+1 loading) reduces net USD exposure from -$3,500 to -$1,500.
    # Must be permitted with 1.0 (no penalty)
    mult_hedge, permitted_hedge = engine.calculate_inventory_penalty(
        current_positions=positions,
        candidate_symbol="USDJPY",
        candidate_side="LONG",
        candidate_notional=Decimal("2000.00"),
        total_equity=total_equity,
    )
    assert permitted_hedge is True
    assert mult_hedge == Decimal("1.0")
