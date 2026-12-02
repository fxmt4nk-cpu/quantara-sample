"""Tests for FinRL Multi-Asset Turbulence Index and FORTRESS integration."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from quantara.chronos.types import DataQualityStatus, MarketState
from quantara.fortress.engine import FortressRiskEngine
from quantara.fortress.turbulence import TurbulenceCalculator
from quantara.fortress.types import (
    AccountRiskSnapshot,
    FortressPolicyConfig,
    OrderIntent,
    OrderSide,
    OrderType,
    RiskDecisionVerdict,
    RiskRejectionReason,
    TimeInForce,
)


def _make_intent() -> OrderIntent:
    return OrderIntent(
        intent_id=uuid4(),
        strategy_id=uuid4(),
        strategy_version="1.0.0",
        account_id=uuid4(),
        instrument_id=UUID("11111111-1111-4111-8111-111111111111"),
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Decimal("1000.0"),
        limit_price=None,
        time_in_force=TimeInForce.IOC,
        signal_timestamp=datetime.now(UTC),
        market_state_id="ms_01",
        feature_context_version="fc_01",
        idempotency_key=f"idem_{uuid4()}",
    )


def _make_market_state() -> MarketState:
    return MarketState.create(
        instrument_id=UUID("11111111-1111-4111-8111-111111111111"),
        source="vantage",
        event_timestamp_ns=1_000_000_000,
        received_timestamp_ns=1_000_010_000,
        sequence_number=1,
        best_bid=Decimal("1.0800"),
        best_ask=Decimal("1.0802"),
        best_bid_size=Decimal("10.0"),
        best_ask_size=Decimal("10.0"),
        data_quality=DataQualityStatus.PRISTINE,
        freshness_ns=10_000_000,
    )


def _make_account() -> AccountRiskSnapshot:
    return AccountRiskSnapshot(
        equity=Decimal("5000.00"),
        balance=Decimal("5000.00"),
        available_margin=Decimal("4000.00"),
        peak_equity=Decimal("5000.00"),
        daily_starting_equity=Decimal("5000.00"),
        gross_exposure=Decimal("0.00"),
        net_exposure=Decimal("0.00"),
    )


def test_turbulence_calculator_nominal_and_shock() -> None:
    calc = TurbulenceCalculator(
        assets=("EURUSD", "GBPUSD", "XAUUSD", "BTCUSD"),
        lookback_window=30,
        warning_threshold=Decimal("9.5"),
        critical_threshold=Decimal("13.3"),
    )

    # 1. Warm-up with normal calm correlation returns
    for i in range(25):
        noise = (i % 5) * 0.0001
        calc.record_returns_vector(
            {
                "EURUSD": 0.0002 + noise,
                "GBPUSD": 0.0003 + noise,
                "XAUUSD": -0.0001 - noise,
                "BTCUSD": 0.0005 + noise * 2,
            }
        )

    # Nominal calm conditions should have small turbulence distance
    calm_eval = calc.evaluate()
    assert not calm_eval.is_critical
    assert calm_eval.risk_multiplier == Decimal("1.0")

    # 2. Inject massive cross-asset shock dislocation
    shock_dist = calc.record_returns_vector(
        {
            "EURUSD": -0.045,  # -4.5% flash crash
            "GBPUSD": -0.052,
            "XAUUSD": 0.060,  # Gold spikes +6.0%
            "BTCUSD": -0.150,  # Crypto liquidations -15%
        }
    )

    assert shock_dist > Decimal("13.3")
    shock_eval = calc.evaluate()
    assert shock_eval.is_critical
    assert shock_eval.is_throttled
    assert shock_eval.risk_multiplier == Decimal("0.0")


def test_fortress_engine_blocks_order_during_turbulence_shock() -> None:
    config = FortressPolicyConfig(
        enable_turbulence_filter=True,
        turbulence_critical_threshold=Decimal("13.3"),
    )
    engine = FortressRiskEngine(config=config)
    acc = _make_account()
    mkt = _make_market_state()

    # Pre-shock order clears
    intent = _make_intent()
    res1 = engine.evaluate_intent(intent, acc, mkt)
    assert res1.verdict == RiskDecisionVerdict.APPROVE

    # Warm up engine turbulence calculator
    for i in range(25):
        engine.update_market_returns(
            {
                "EURUSD": 0.0001 * (i % 3),
                "GBPUSD": 0.0001 * (i % 3),
                "XAUUSD": -0.0001,
                "BTCUSD": 0.0002,
            }
        )

    # Trigger systemic shock
    turb = engine.update_market_returns(
        {
            "EURUSD": -0.06,
            "GBPUSD": -0.07,
            "XAUUSD": 0.08,
            "BTCUSD": -0.20,
        }
    )
    assert turb > Decimal("13.3")

    # Subsequent order intent MUST be rejected
    res2 = engine.evaluate_intent(intent, acc, mkt)
    assert res2.verdict == RiskDecisionVerdict.REJECT
    assert res2.reason == RiskRejectionReason.TURBULENCE_CRITICAL
    assert "systemic dislocation" in res2.details
