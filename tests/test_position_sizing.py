"""Unit tests for Universal Instrument-Aware Position Sizer (Quantara v2.1)."""

from decimal import Decimal
import pytest

from quantara.trading.position_sizing import (
    UniversalPositionSizer,
    get_canonical_instrument_spec,
)


def test_eurusd_position_sizing_5000_prop_account() -> None:
    sizer = UniversalPositionSizer()
    # $5,000 account, 0.5% risk = $25.00
    # EURUSD 20-pip SL. Pip value = $10.00/lot. Exposure per lot = 20 * $10 = $200.00
    # Expected raw lots = $25.00 / $200.00 = 0.125 lots -> floor to 0.12 lots
    lots = sizer.calculate_lot_size(
        account_equity=Decimal("5000.00"),
        risk_pct=Decimal("0.005"),
        stop_loss_pips=Decimal("20.0"),
        symbol="EURUSD",
    )
    assert lots == Decimal("0.12")


def test_gbpusd_position_sizing_1000_personal_account() -> None:
    sizer = UniversalPositionSizer()
    # $1,000 account, 0.5% risk = $5.00
    # GBPUSD 25-pip SL. Pip value = $10.00/lot. Exposure per lot = 25 * $10 = $250.00
    # Raw lots = $5.00 / $250.00 = 0.020 lots -> 0.02 lots
    lots = sizer.calculate_lot_size(
        account_equity=Decimal("1000.00"),
        risk_pct=Decimal("0.005"),
        stop_loss_pips=Decimal("25.0"),
        symbol="GBPUSD",
    )
    assert lots == Decimal("0.02")


def test_usdjpy_position_sizing_with_currency_conversion() -> None:
    sizer = UniversalPositionSizer()
    # USDJPY: Quote is JPY. Pip size = 0.01. Pip value = 1,000 JPY per lot.
    # If USD/JPY exchange rate is 150.00, then 1 JPY = 1/150 USD.
    # Pip value in USD = 1,000 / 150 = $6.666666...
    # $5,000 equity, 0.5% risk = $25.00. 30-pip SL.
    # Exposure per lot = 30 * (1000 / 150) = $200.00
    # Raw lots = $25.00 / $200.00 = 0.125 lots -> floor to 0.12 lots
    conv_rate = Decimal("1.0") / Decimal("150.00")
    lots = sizer.calculate_lot_size(
        account_equity=Decimal("5000.00"),
        risk_pct=Decimal("0.005"),
        stop_loss_pips=Decimal("30.0"),
        symbol="USDJPY",
        quote_to_account_rate=conv_rate,
    )
    assert lots == Decimal("0.12")


def test_xauusd_gold_position_sizing() -> None:
    sizer = UniversalPositionSizer()
    spec = get_canonical_instrument_spec("XAUUSD")
    assert spec.contract_size == Decimal("100") # 100 oz
    assert spec.pip_size == Decimal("0.10")     # 10 cents per pip
    assert spec.pip_value_per_lot_quote == Decimal("10.00")

    # $5,000 equity, 0.5% risk = $25.00. Stop Loss = $1.50 = 15 pips
    # Exposure per lot = 15 * $10.00 = $150.00
    # Raw lots = $25.00 / $150.00 = 0.1666... -> floor to 0.16 lots
    lots = sizer.calculate_lot_size(
        account_equity=Decimal("5000.00"),
        risk_pct=Decimal("0.005"),
        stop_loss_pips=Decimal("15.0"),
        symbol="XAUUSD",
    )
    assert lots == Decimal("0.16")


def test_btcusd_crypto_position_sizing() -> None:
    sizer = UniversalPositionSizer()
    spec = get_canonical_instrument_spec("BTCUSD")
    assert spec.contract_size == Decimal("1")
    assert spec.pip_size == Decimal("1.00") # $1 per point

    # $5,000 equity, 0.5% risk = $25.00. Stop loss = $500.00 = 500 pips
    # Exposure per lot = 500 * $1.00 = $500.00
    # Raw lots = $25.00 / $500.00 = 0.05 BTC
    lots = sizer.calculate_lot_size(
        account_equity=Decimal("5000.00"),
        risk_pct=Decimal("0.005"),
        stop_loss_pips=Decimal("500.0"),
        symbol="BTCUSD",
    )
    assert lots == Decimal("0.05")


def test_adverse_quantization_never_rounds_up() -> None:
    sizer = UniversalPositionSizer()
    # Force a calculation that yields 0.129999 lots: it MUST floor to 0.12, NEVER 0.13
    lots = sizer.calculate_lot_size(
        account_equity=Decimal("5000.00"),
        risk_pct=Decimal("0.005"),      # $25.00
        stop_loss_pips=Decimal("19.24"), # 19.24 * $10 = $192.40 -> $25 / $192.40 = 0.129937...
        symbol="EURUSD",
    )
    assert lots == Decimal("0.12")


def test_position_size_rejected_if_below_minimum_volume() -> None:
    sizer = UniversalPositionSizer()
    # Micro-account of $100 risking 0.1% = $0.10. 50-pip stop on EURUSD (exposure = $500)
    # Raw lots = $0.10 / $500 = 0.0002 lots (< min_volume 0.01)
    # Sizer MUST reject (return 0.0) rather than violate the risk limit!
    lots = sizer.calculate_lot_size(
        account_equity=Decimal("100.00"),
        risk_pct=Decimal("0.001"),
        stop_loss_pips=Decimal("50.0"),
        symbol="EURUSD",
    )
    assert lots == Decimal("0.0")


def test_sol_absolute_ban_enforced() -> None:
    with pytest.raises(ValueError, match="ABSOLUTE_SOL_BAN"):
        get_canonical_instrument_spec("SOLUSD")

    with pytest.raises(ValueError, match="ABSOLUTE_SOL_BAN"):
        get_canonical_instrument_spec("SOL/USD")

    with pytest.raises(ValueError, match="ABSOLUTE_SOL_BAN"):
        get_canonical_instrument_spec("SOLUSDT")


def test_ethusd_crypto_position_sizing() -> None:
    sizer = UniversalPositionSizer()
    spec = get_canonical_instrument_spec("ETHUSD")
    assert spec.contract_size == Decimal("1")
    assert spec.pip_size == Decimal("1.00")

    # $5,000 equity, 0.5% risk = $25.00. Stop loss = $50.00 = 50 pips
    # Exposure per lot = 50 * $1.00 = $50.00 -> 0.50 ETH
    lots = sizer.calculate_lot_size(
        account_equity=Decimal("5000.00"),
        risk_pct=Decimal("0.005"),
        stop_loss_pips=Decimal("50.0"),
        symbol="ETHUSD",
    )
    assert lots == Decimal("0.50")


def test_audusd_forex_position_sizing() -> None:
    sizer = UniversalPositionSizer()
    spec = get_canonical_instrument_spec("AUDUSD")
    assert spec.contract_size == Decimal("100000")
    # $5,000 equity, 0.5% risk = $25.00. 20-pip SL. Pip value = $10/lot -> Exposure = $200
    lots = sizer.calculate_lot_size(
        account_equity=Decimal("5000.00"),
        risk_pct=Decimal("0.005"),
        stop_loss_pips=Decimal("20.0"),
        symbol="AUDUSD",
    )
    assert lots == Decimal("0.12")

