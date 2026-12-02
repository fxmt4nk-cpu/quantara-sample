"""Unit tests for Cornish-Fisher mVaR and Factor Risk Parity."""

from decimal import Decimal

from quantara.portfolio.risk_parity import MultiAssetRiskParityEngine


def test_moments_and_cornish_fisher_mvar_penalizes_fat_tails():
    engine = MultiAssetRiskParityEngine()

    # Gaussian / normal-like returns around 0
    normal_returns = [
        Decimal("0.01"),
        Decimal("-0.01"),
        Decimal("0.005"),
        Decimal("-0.005"),
        Decimal("0.012"),
        Decimal("-0.011"),
        Decimal("0.008"),
        Decimal("-0.007"),
        Decimal("0.003"),
        Decimal("-0.004"),
        Decimal("0.009"),
        Decimal("-0.010"),
    ] * 5

    # Fat-tailed crypto returns with negative crash skew and large kurtosis
    fat_tail_returns = list(normal_returns)
    fat_tail_returns.extend([Decimal("-0.15"), Decimal("-0.12"), Decimal("0.08"), Decimal("-0.18")])

    mvar_normal = engine.calculate_cornish_fisher_mvar(normal_returns, confidence=Decimal("0.99"))
    mvar_fat_tail = engine.calculate_cornish_fisher_mvar(
        fat_tail_returns, confidence=Decimal("0.99")
    )

    # Fat tail crash series must produce significantly higher mVaR
    assert mvar_fat_tail > mvar_normal
    assert mvar_normal > Decimal("5.0")
    assert mvar_fat_tail > Decimal("20.0")


def test_factor_risk_parity_dampens_usd_collinear_loading():
    engine = MultiAssetRiskParityEngine(target_annual_vol_pct=Decimal("15.0"))

    # 4 pairs all short USD (EURUSD, GBPUSD, XAUUSD, BTCUSD) + 1 pair long USD (USDJPY)
    vols = {
        "EURUSD": Decimal("8.0"),
        "GBPUSD": Decimal("9.0"),
        "XAUUSD": Decimal("16.0"),
        "BTCUSD": Decimal("55.0"),
        "USDJPY": Decimal("10.0"),
    }

    # Baseline hierarchical allocation
    base_alloc = engine.allocate_hierarchical_risk_parity(vols, account_balance=Decimal("1000.00"))

    # Factor risk parity with max 30% USD factor loading
    factor_alloc = engine.allocate_factor_risk_parity(
        vols,
        account_balance=Decimal("1000.00"),
        max_usd_factor_loading=Decimal("0.30"),
    )

    # Net USD exposure: USDJPY minus all quote-USD pairs
    base_usd_exposure = (
        base_alloc.weights["USDJPY"]
        - base_alloc.weights["EURUSD"]
        - base_alloc.weights["GBPUSD"]
        - base_alloc.weights["XAUUSD"]
        - base_alloc.weights["BTCUSD"]
    )
    factor_usd_exposure = (
        factor_alloc.weights["USDJPY"]
        - factor_alloc.weights["EURUSD"]
        - factor_alloc.weights["GBPUSD"]
        - factor_alloc.weights["XAUUSD"]
        - factor_alloc.weights["BTCUSD"]
    )

    # Factor allocation must reduce the excessive net short-USD exposure
    assert abs(factor_usd_exposure) <= Decimal("0.301")
    assert abs(factor_usd_exposure) < abs(base_usd_exposure)

    # Weights must still sum to 1.0000
    total_w = sum(factor_alloc.weights.values())
    assert Decimal("0.999") <= total_w <= Decimal("1.001")


def test_factor_risk_parity_with_returns_series_fat_tail_penalization():
    engine = MultiAssetRiskParityEngine()

    vols = {
        "BTCUSD": Decimal("60.0"),
        "EURUSD": Decimal("8.0"),
        "USDJPY": Decimal("10.0"),
    }

    # Calm returns for EURUSD, extreme crash shocks for BTCUSD
    calm_returns = [Decimal("0.002") if i % 2 == 0 else Decimal("-0.002") for i in range(40)]
    crash_btc = [Decimal("0.01") if i % 2 == 0 else Decimal("-0.01") for i in range(35)]
    crash_btc.extend(
        [Decimal("-0.20"), Decimal("-0.25"), Decimal("-0.18"), Decimal("0.10"), Decimal("-0.22")]
    )

    alloc = engine.allocate_factor_risk_parity(
        volatilities=vols,
        account_balance=Decimal("1000.00"),
        returns_series={"BTCUSD": crash_btc, "EURUSD": calm_returns},
    )

    # BTC weight must be small to protect capital against severe negative skew
    assert alloc.weights["BTCUSD"] < Decimal("0.15")
    assert alloc.weights["EURUSD"] > alloc.weights["BTCUSD"]
