"""Unit tests for M3 Advanced Cost Models, Sizing Protocols, and Risk Constraints."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from quantara.backtesting.calendar import (
    MarketSessionType,
    SessionSchedule,
    TradingSessionEvaluator,
)
from quantara.backtesting.costs import (
    FinancingCostModel,
    SessionAwareCostProfile,
    TieredCommissionCostProfile,
)
from quantara.backtesting.engine import AuthoritativeSimulator
from quantara.backtesting.sizing import (
    FixedFractionalSizingModel,
    FixedNotionalSizingModel,
    RiskConstraints,
    VolatilityTargetedSizingModel,
)
from quantara.backtesting.types import OrderSide, StaticCostProfile
from quantara.market_data import (
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    Timeframe,
    VolumeUnit,
)
from quantara.strategies.templates import build_ema_cross_spec


def _make_candle(
    index: int,
    open_p: str,
    high_p: str,
    low_p: str,
    close_p: str,
    volume: str = "100.0",
    start_dt: datetime | None = None,
) -> NormalizedCandle:
    base_dt = start_dt or datetime(2026, 1, 1, tzinfo=UTC)
    bar_start = base_dt + timedelta(hours=index)
    bar_end = bar_start + timedelta(hours=1)
    return NormalizedCandle(
        instrument_id=UUID("11111111-1111-4111-8111-111111111111"),
        specification_id=UUID("22222222-2222-4222-8222-222222222222"),
        source_id=UUID("33333333-3333-4333-8333-333333333333"),
        mapping_id=UUID("44444444-4444-4444-8444-444444444444"),
        run_id=UUID("55555555-5555-4555-8555-555555555555"),
        timeframe=Timeframe.H1,
        bar_start_ns=int(bar_start.timestamp() * 1e9),
        bar_end_ns=int(bar_end.timestamp() * 1e9),
        open=Decimal(open_p),
        high=Decimal(high_p),
        low=Decimal(low_p),
        close=Decimal(close_p),
        volume=Decimal(volume),
        volume_unit=VolumeUnit.BASE,
        availability_time=bar_end,
        ingestion_time=bar_end,
    )


@pytest.fixture
def btc_instrument() -> InstrumentSpecification:
    return InstrumentSpecification(
        specification_id=UUID("22222222-2222-4222-8222-222222222222"),
        product_type=ProductType.CRYPTO,
        base="BTC",
        quote="USD",
        venue="binance",
        tick_size=Decimal("0.1"),
        contract_multiplier=Decimal("1"),
        volume_unit=VolumeUnit.BASE,
    )


def test_session_schedule_crypto_and_forex() -> None:
    crypto_sched = SessionSchedule(MarketSessionType.CRYPTO_24_7)
    sunday = datetime(2026, 1, 4, 12, 0, tzinfo=UTC)
    assert crypto_sched.is_market_open(sunday) is True

    forex_sched = SessionSchedule(MarketSessionType.FOREX)
    # Saturday is closed in Forex
    saturday = datetime(2026, 1, 3, 12, 0, tzinfo=UTC)
    assert forex_sched.is_market_open(saturday) is False
    # Tuesday 14:00 UTC is open in Forex
    tuesday = datetime(2026, 1, 6, 14, 0, tzinfo=UTC)
    assert forex_sched.is_market_open(tuesday) is True


def test_session_aware_cost_profile_and_stress_multipliers(
    btc_instrument: InstrumentSpecification,
) -> None:
    candle = _make_candle(0, "100.0", "105.0", "95.0", "100.0")
    profile_1x = SessionAwareCostProfile(cost_multiplier=Decimal("1.0"))
    profile_2x = SessionAwareCostProfile(cost_multiplier=Decimal("2.0"))

    evaluator = TradingSessionEvaluator()
    costs_1x = profile_1x.calculate_costs(
        order_side=profile_1x.OrderSide.BUY if hasattr(profile_1x, "OrderSide") else "buy",  # type: ignore[arg-type]
        order_qty=Decimal("1.0"),
        open_price=Decimal("100.0"),
        signal_bar=candle,
        instrument=btc_instrument,
        evaluator=evaluator,
    )
    costs_2x = profile_2x.calculate_costs(
        order_side=profile_2x.OrderSide.BUY if hasattr(profile_2x, "OrderSide") else "buy",  # type: ignore[arg-type]
        order_qty=Decimal("1.0"),
        open_price=Decimal("100.0"),
        signal_bar=candle,
        instrument=btc_instrument,
        evaluator=evaluator,
    )

    # 2x multiplier doubles spread, slippage, and commission exactly
    assert costs_2x.spread_price == costs_1x.spread_price * Decimal("2.0")
    assert costs_2x.slippage_price == costs_1x.slippage_price * Decimal("2.0")
    assert costs_2x.commission == costs_1x.commission * Decimal("2.0")


def test_tiered_commission_cost_profile(btc_instrument: InstrumentSpecification) -> None:
    candle = _make_candle(0, "100.0", "105.0", "95.0", "100.0")
    tiered = TieredCommissionCostProfile()

    # Small order (< $25k) -> 10 bps
    costs_small = tiered.calculate_costs(
        order_side="buy",  # type: ignore[arg-type]
        order_qty=Decimal("10.0"),
        open_price=Decimal("100.0"),  # Notional = 1000
        signal_bar=candle,
        instrument=btc_instrument,
    )
    # 1000 * 10 / 10000 = 1.0
    assert costs_small.commission == Decimal("1.0")

    # Large order (> $100k) -> 4 bps
    costs_large = tiered.calculate_costs(
        order_side="buy",  # type: ignore[arg-type]
        order_qty=Decimal("2000.0"),
        open_price=Decimal("100.0"),  # Notional = 200,000
        signal_bar=candle,
        instrument=btc_instrument,
    )
    # 200000 * 4 / 10000 = 80.0
    assert costs_large.commission == Decimal("80.0")


@pytest.mark.parametrize(
    "profile",
    [StaticCostProfile(), SessionAwareCostProfile()],
    ids=["static", "session-aware"],
)
def test_per_lot_commission_uses_contract_lots(profile) -> None:
    instrument = InstrumentSpecification(
        product_type=ProductType.FOREX,
        base="EUR",
        quote="USD",
        venue="test",
        tick_size=Decimal("0.00001"),
        contract_multiplier=Decimal("100000"),
        volume_unit=VolumeUnit.BASE,
        commission_per_lot=Decimal("6.0"),
        commission_type="PER_LOT",
    )
    costs = profile.calculate_costs(
        order_side=OrderSide.BUY,
        order_qty=Decimal("25000"),
        open_price=Decimal("1.10"),
        signal_bar=_make_candle(0, "1.10", "1.11", "1.09", "1.10"),
        instrument=instrument,
    )

    assert costs.commission == Decimal("0.75")


@pytest.mark.parametrize(
    "profile",
    [StaticCostProfile(), SessionAwareCostProfile()],
    ids=["static", "session-aware"],
)
def test_percentage_commission_uses_notional(profile) -> None:
    instrument = InstrumentSpecification(
        product_type=ProductType.CRYPTO,
        base="BTC",
        quote="USD",
        venue="test",
        tick_size=Decimal("0.1"),
        contract_multiplier=Decimal("1"),
        volume_unit=VolumeUnit.BASE,
        commission_per_lot=Decimal("0.001"),
        commission_type="PERCENTAGE",
    )
    costs = profile.calculate_costs(
        order_side=OrderSide.BUY,
        order_qty=Decimal("0.25"),
        open_price=Decimal("40000"),
        signal_bar=_make_candle(0, "40000", "40100", "39900", "40000"),
        instrument=instrument,
    )

    assert costs.commission == Decimal("10")


def test_unsupported_instrument_commission_type_is_rejected(
    btc_instrument: InstrumentSpecification,
) -> None:
    instrument = replace(
        btc_instrument,
        commission_per_lot=Decimal("0.001"),
        commission_type="FIXED",
    )

    with pytest.raises(ValueError, match="Unsupported commission_type"):
        StaticCostProfile().calculate_costs(
            order_side=OrderSide.BUY,
            order_qty=Decimal("1"),
            open_price=Decimal("100"),
            signal_bar=_make_candle(0, "100", "101", "99", "100"),
            instrument=instrument,
        )


def test_financing_fee_calculator() -> None:
    fin = FinancingCostModel(annual_rate_pct=Decimal("7.3"))  # 7.3% per year
    # $100,000 notional: daily fee = 100,000 * 0.073 / 365 = $20.0
    fee = fin.daily_financing_fee(Decimal("100000"))
    assert fee == Decimal("20.0")


def test_sizing_models() -> None:
    # Fixed fractional (1% of 100k = $1000 -> 10 BTC at $100)
    ff = FixedFractionalSizingModel(risk_fraction=Decimal("0.01"))
    qty_ff = ff.calculate_qty(
        equity=Decimal("100000"),
        close_price=Decimal("100.0"),
        step_size=Decimal("0.001"),
    )
    assert qty_ff == Decimal("10.0")

    # Fixed notional ($5000 / $100 = 50 BTC)
    fn = FixedNotionalSizingModel(fixed_notional=Decimal("5000.0"))
    qty_fn = fn.calculate_qty(
        equity=Decimal("100000"),
        close_price=Decimal("100.0"),
        step_size=Decimal("0.001"),
    )
    assert qty_fn == Decimal("50.0")

    # Volatility targeted sizing (1% equity = $1000 risk, ATR=5.0, k=2.0)
    # risk_per_unit = 10.0 -> target qty = 100 BTC
    vt = VolatilityTargetedSizingModel(
        target_risk_fraction=Decimal("0.01"), atr_multiplier=Decimal("2.0")
    )
    qty_vt = vt.calculate_qty(
        equity=Decimal("100000"),
        close_price=Decimal("10.0"),
        step_size=Decimal("0.001"),
        atr=Decimal("5.0"),
    )
    assert qty_vt == Decimal("100.0")


def test_risk_constraints_circuit_breaker(btc_instrument: InstrumentSpecification) -> None:
    rc = RiskConstraints(max_drawdown_pct=Decimal("10.0"), daily_loss_limit_pct=Decimal("3.0"))

    # Peak = 100k, Current = 88k (12% drawdown > 10% limit) -> Should reject new order
    permitted = rc.validate_new_order(
        current_equity=Decimal("88000"),
        peak_equity=Decimal("100000"),
        daily_start_equity=Decimal("88000"),
        proposed_notional=Decimal("1000"),
    )
    assert permitted is False

    # Normal state: Current = 98k, Peak = 100k -> Permitted
    permitted_ok = rc.validate_new_order(
        current_equity=Decimal("98000"),
        peak_equity=Decimal("100000"),
        daily_start_equity=Decimal("98000"),
        proposed_notional=Decimal("1000"),
    )
    assert permitted_ok is True


def test_engine_cost_stress_survival(btc_instrument: InstrumentSpecification) -> None:
    # 20 bars with trend
    candles: list[NormalizedCandle] = []
    prices = [
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "105.0",
        "110.0",
        "115.0",
        "120.0",
        "125.0",
        "120.0",
        "110.0",
        "100.0",
        "95.0",
        "90.0",
    ]
    for i, p in enumerate(prices):
        candles.append(
            _make_candle(
                i,
                p,
                str(Decimal(p) + Decimal("2.0")),
                str(Decimal(p) - Decimal("2.0")),
                p,
            )
        )

    spec = build_ema_cross_spec(
        "btc_ema_cross_test",
        uuid4(),
        uuid4(),
        fast_period=3,
        slow_period=6,
    )

    # 1.0x cost simulator
    sim_1x = AuthoritativeSimulator(
        cost_model=SessionAwareCostProfile(cost_multiplier=Decimal("1.0")),
        sizing_model=FixedFractionalSizingModel(risk_fraction=Decimal("0.02")),
    )
    res_1x = sim_1x.run(spec, candles, btc_instrument)

    # 2.0x cost stress simulator
    sim_2x = AuthoritativeSimulator(
        cost_model=SessionAwareCostProfile(cost_multiplier=Decimal("2.0")),
        sizing_model=FixedFractionalSizingModel(risk_fraction=Decimal("0.02")),
    )
    res_2x = sim_2x.run(spec, candles, btc_instrument)

    # Commission and execution costs under 2x stress must be strictly higher
    assert res_2x.metrics.total_commission > res_1x.metrics.total_commission
    assert res_2x.metrics.net_pnl < res_1x.metrics.net_pnl
