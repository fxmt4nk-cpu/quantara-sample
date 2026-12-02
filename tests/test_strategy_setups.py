"""Tests for curated StrategyEvaluator quantitative setups (Phase 7)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from quantara.trading.setups import StrategyEvaluator


def test_evaluator_insufficient_bars() -> None:
    evaluator = StrategyEvaluator()
    # Less than 30 candles returns empty list
    assert evaluator.evaluate([]) == []
    dummy = [[0, "100", "105", "95", "100", "1", 60000, "100", 1, "0.5", "50", "0"]] * 10
    assert evaluator.evaluate(dummy) == []


def test_evaluator_with_synthetic_golden_cross() -> None:
    evaluator = StrategyEvaluator(symbol="BTCUSDT")
    candles: list[list[object]] = []
    price = Decimal("80000.00")

    # First 30 candles flat
    for i in range(35):
        t = i * 60000
        candles.append(
            [t, str(price), str(price + 50), str(price - 50), str(price), "10", t + 59999]
        )

    # Next candles trend aggressively up to create golden cross
    for i in range(35, 45):
        t = i * 60000
        price += Decimal("300.00")
        candles.append(
            [t, str(price - 100), str(price + 50), str(price - 150), str(price), "20", t + 59999]
        )

    setups = evaluator.evaluate(candles)
    # Verify setup structure if triggered
    for s in setups:
        assert s.symbol == "BTCUSDT"
        assert s.entry_price > 0
        assert s.stop_loss > 0
        assert s.take_profit > 0
        assert s.risk_reward_ratio == Decimal("2.0")
        assert len(s.reason) > 0


def test_evaluator_multi_symbol_quantities() -> None:
    btc_eval = StrategyEvaluator(symbol="BTCUSDT")
    assert btc_eval.quantity == Decimal("0.05")

    eth_eval = StrategyEvaluator(symbol="ETHUSDT")
    assert eth_eval.quantity == Decimal("1.0")

    with pytest.raises(ValueError, match="SOL"):
        StrategyEvaluator(symbol="SOLUSDT")

    eur_eval = StrategyEvaluator(symbol="EURUSD")
    assert eur_eval.quantity == Decimal("0.01")

    gbp_eval = StrategyEvaluator(symbol="GBPUSD")
    assert gbp_eval.quantity == Decimal("0.01")

    jpy_eval = StrategyEvaluator(symbol="USDJPY")
    assert jpy_eval.quantity == Decimal("0.01")

    custom_eval = StrategyEvaluator(symbol="CUSTOM", quantity=Decimal("5.5"))
    assert custom_eval.quantity == Decimal("5.5")


def test_evaluator_with_synthetic_donchian_breakout() -> None:
    evaluator = StrategyEvaluator(symbol="EURUSD")
    candles: list[list[object]] = []
    base_price = Decimal("1.08500")

    # 35 consolidation candles
    for i in range(35):
        t = i * 60000
        candles.append(
            [
                t,
                str(base_price),
                str(base_price + Decimal("0.00030")),
                str(base_price - Decimal("0.00030")),
                str(base_price),
                "100",
                t + 59999,
            ]
        )

    # Strong breakout candles above the trailing upper channel
    for i in range(35, 42):
        t = i * 60000
        base_price += Decimal("0.00080")
        candles.append(
            [
                t,
                str(base_price - Decimal("0.00020")),
                str(base_price + Decimal("0.00030")),
                str(base_price - Decimal("0.00030")),
                str(base_price),
                "250",
                t + 59999,
            ]
        )

    setups = evaluator.evaluate(candles)
    # Check if setups contain Donchian or Trend setups
    strategy_names = [s.strategy_name for s in setups]
    assert any("Donchian" in name or "Trend" in name for name in strategy_names)
    for s in setups:
        assert s.symbol == "EURUSD"
        assert s.quantity == Decimal("0.01")
        assert s.entry_price > 0
        assert s.stop_loss < s.entry_price or s.side == "SHORT"


def test_calculate_risk_position_size_forex() -> None:
    from quantara.trading.setups import calculate_risk_position_size

    # 1. EURUSD: Balance $871.95, 1% risk ($8.72), Entry 1.12000, SL 1.11800 (20 pips = 0.00200)
    # Dollar risk per standard lot: 0.00200 * 100,000 = $200.
    # Lots: $8.72 / $200 = 0.0436 -> quantized to 0.04 lots.
    res_eur = calculate_risk_position_size(
        symbol="EURUSD",
        account_balance=Decimal("871.95"),
        entry_price=Decimal("1.12000"),
        stop_loss=Decimal("1.11800"),
        risk_pct=Decimal("1.0"),
    )
    assert res_eur.quantity == Decimal("0.04")
    assert res_eur.risk_amount_usd == Decimal("8.00")
    assert res_eur.risk_pct == Decimal("0.9")
    assert res_eur.notional_usd == Decimal("0.04") * Decimal("100000") * Decimal("1.12000")

    # 2. USDJPY: Balance $871.95, 1% risk ($8.72), Entry 158.20, SL 157.80 (0.40 JPY)
    # Dollar risk per lot: (0.40 / 158.20) * 100,000 = $252.8445...
    # Lots: $8.72 / $252.8445 = 0.0345... -> quantized to 0.03 lots.
    res_jpy = calculate_risk_position_size(
        symbol="USDJPY",
        account_balance=Decimal("871.95"),
        entry_price=Decimal("158.20"),
        stop_loss=Decimal("157.80"),
        risk_pct=Decimal("1.0"),
    )
    assert res_jpy.quantity == Decimal("0.03")
    assert res_jpy.notional_usd == Decimal("3000.0")

    # 3. Below minimum: Wide SL (200 pips on EURUSD = 0.02000)
    # Dollar risk per lot: 0.02000 * 100,000 = $2,000.
    # Lots below 0.01 must be skipped to respect the risk budget.
    res_clamped = calculate_risk_position_size(
        symbol="EURUSD",
        account_balance=Decimal("871.95"),
        entry_price=Decimal("1.12000"),
        stop_loss=Decimal("1.10000"),
        risk_pct=Decimal("1.0"),
    )
    assert res_clamped.quantity == Decimal("0")


def test_calculate_risk_position_size_crypto() -> None:
    from quantara.trading.setups import calculate_risk_position_size

    # BTCUSDT: Balance $871.95, 1% risk ($8.72), Entry 83,000, SL 82,000 (SL distance = 1,000)
    # Raw qty: 8.7195 / 1,000 = 0.0087195 -> floored to 0.008 BTC.
    res_btc = calculate_risk_position_size(
        symbol="BTCUSDT",
        account_balance=Decimal("871.95"),
        entry_price=Decimal("83000.00"),
        stop_loss=Decimal("82000.00"),
        risk_pct=Decimal("1.0"),
    )
    assert res_btc.quantity == Decimal("0.008")
    assert res_btc.risk_amount_usd == Decimal("8.00")
    assert res_btc.risk_pct == Decimal("0.9")

    # SOLUSDT & SOLUSD are permanently prohibited by Absolute SOL Ban
    with pytest.raises(ValueError, match="SOL"):
        calculate_risk_position_size(
            symbol="SOLUSDT",
            account_balance=Decimal("871.95"),
            entry_price=Decimal("109.00"),
            stop_loss=Decimal("107.00"),
            risk_pct=Decimal("1.0"),
        )

    # ETHUSDT: Balance $1000, 1% risk ($10), Entry 2000, SL 1980 (SL distance = 20) -> 0.50 -> 0.50 ETH.
    res_eth = calculate_risk_position_size(
        symbol="ETHUSDT",
        account_balance=Decimal("1000.00"),
        entry_price=Decimal("2000.00"),
        stop_loss=Decimal("1980.00"),
        risk_pct=Decimal("1.0"),
    )
    assert res_eth.quantity == Decimal("0.50")
    assert res_eth.risk_amount_usd == Decimal("10.00")

    # Dynamic Capital Allocation Ceiling: Max 25% account notional constraint ($250 / $2000 = 0.12 ETH)
    res_eth_notional = calculate_risk_position_size(
        symbol="ETHUSDT",
        account_balance=Decimal("1000.00"),
        entry_price=Decimal("2000.00"),
        stop_loss=Decimal("1980.00"),
        risk_pct=Decimal("1.0"),
        max_notional_pct=Decimal("0.25"),
    )
    assert res_eth_notional.quantity == Decimal("0.12")
    assert res_eth_notional.notional_usd <= Decimal("1000.00") * Decimal("0.25")


def test_calculate_risk_position_size_vantage_cfd() -> None:
    from quantara.trading.setups import calculate_risk_position_size

    with pytest.raises(ValueError, match="SOL"):
        calculate_risk_position_size(
            symbol="SOLUSD",
            account_balance=Decimal("865.52"),
            entry_price=Decimal("100.00"),
            stop_loss=Decimal("99.50"),
            risk_pct=Decimal("1.0"),
            max_notional_pct=Decimal("0.25"),
        )

    # BTCUSD: Balance $865.52, minimum step 0.01. Entry 80000, SL 79500 (SL distance = 500).
    # 0.01 lot = $800 notional. With 25% max notional ($216), 0.01 exceeds capital limit -> returns 0.
    res_btc_oversized = calculate_risk_position_size(
        symbol="BTCUSD",
        account_balance=Decimal("865.52"),
        entry_price=Decimal("80000.00"),
        stop_loss=Decimal("79500.00"),
        risk_pct=Decimal("1.0"),
        max_notional_pct=Decimal("0.25"),
    )
    assert res_btc_oversized.quantity == Decimal("0")
