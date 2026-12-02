"""Unit tests for institutional market impact and slippage model."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from quantara.backtesting.slippage import SlippageModel
from quantara.market_data import (
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    Timeframe,
    VolumeUnit,
)


@pytest.fixture
def xau_instrument() -> InstrumentSpecification:
    return InstrumentSpecification(
        specification_id=uuid4(),
        product_type=ProductType.FOREX,
        base="XAU",
        quote="USD",
        venue="oanda",
        tick_size=Decimal("0.01"),
        contract_multiplier=Decimal("1"),
        volume_unit=VolumeUnit.CONTRACT,
    )


def _make_bar(
    dt: datetime, volume: Decimal, price: Decimal = Decimal("2000.0")
) -> NormalizedCandle:
    return NormalizedCandle(
        instrument_id=uuid4(),
        specification_id=uuid4(),
        source_id=uuid4(),
        mapping_id=uuid4(),
        run_id=uuid4(),
        timeframe=Timeframe.M15,
        bar_start_ns=int(dt.timestamp() * 1e9),
        bar_end_ns=int((dt.timestamp() + 900) * 1e9),
        open=price,
        high=price + Decimal("2.0"),
        low=price - Decimal("2.0"),
        close=price,
        volume=volume,
        volume_unit=VolumeUnit.CONTRACT,
        availability_time=dt,
        ingestion_time=dt,
    )


def test_slippage_asian_session_penalty(xau_instrument: InstrumentSpecification) -> None:
    model = SlippageModel(asian_hours_penalty=Decimal("1.5"))

    asian_dt = datetime(2026, 3, 10, 4, 0, tzinfo=UTC)  # 04:00 UTC = Asian
    london_dt = datetime(2026, 3, 10, 14, 0, tzinfo=UTC)  # 14:00 UTC = London/NY

    asian_bar = _make_bar(asian_dt, volume=Decimal("300"))
    london_bar = _make_bar(london_dt, volume=Decimal("300"))

    asian_slip = model.estimate_slippage(asian_bar, xau_instrument, Decimal("1.0"))
    london_slip = model.estimate_slippage(london_bar, xau_instrument, Decimal("1.0"))

    assert asian_slip > london_slip
    assert abs((asian_slip / london_slip) - Decimal("1.5")) < Decimal("0.01")


def test_slippage_volume_impact(xau_instrument: InstrumentSpecification) -> None:
    model = SlippageModel()
    dt = datetime(2026, 3, 10, 14, 0, tzinfo=UTC)

    low_vol_bar = _make_bar(dt, volume=Decimal("50"))
    high_vol_bar = _make_bar(dt, volume=Decimal("600"))

    low_vol_slip = model.estimate_slippage(low_vol_bar, xau_instrument, Decimal("1.0"))
    high_vol_slip = model.estimate_slippage(high_vol_bar, xau_instrument, Decimal("1.0"))

    assert low_vol_slip > high_vol_slip


def test_slippage_order_size_scaling(xau_instrument: InstrumentSpecification) -> None:
    model = SlippageModel()
    dt = datetime(2026, 3, 10, 14, 0, tzinfo=UTC)
    bar = _make_bar(dt, volume=Decimal("300"))

    small_slip = model.estimate_slippage(bar, xau_instrument, Decimal("0.1"))
    large_slip = model.estimate_slippage(bar, xau_instrument, Decimal("10.0"))

    assert large_slip > small_slip
