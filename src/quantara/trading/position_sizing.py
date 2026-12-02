"""Universal Instrument-Aware Position Sizing Engine (Quantara v2.1).

Computes bit-exact Decimal lot sizing for multi-asset universes (Forex, Metals, Crypto)
honoring exact contract specifications, tick/pip values, and volume-step quantization.
Preserves ADR-12 (Exact Decimal Money Path).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal

from quantara.market_data import _as_decimal

logger = logging.getLogger("quantara.trading.position_sizing")

__all__ = [
    "InstrumentTradingSpec",
    "UniversalPositionSizer",
    "calculate_paper_order_quantity",
    "get_canonical_instrument_spec",
    "resolve_quote_to_account_rate",
]


@dataclass(frozen=True)
class InstrumentTradingSpec:
    """Canonical broker trading specification for an instrument."""

    symbol: str
    base_currency: str
    quote_currency: str
    contract_size: Decimal              # e.g., 100,000 for FX, 100 for Gold, 1 for BTC
    pip_size: Decimal                   # e.g., 0.0001 for EURUSD, 0.01 for USDJPY, 0.10 for XAUUSD
    tick_size: Decimal                  # Smallest price increment (e.g. 0.00001 / 0.1 pip)
    pip_value_per_lot_quote: Decimal    # Pip value in quote currency per 1.0 standard lot
    min_volume: Decimal = Decimal("0.01")
    max_volume: Decimal = Decimal("100.00")
    volume_step: Decimal = Decimal("0.01")
    margin_percentage: Decimal = Decimal("3.33")  # 1:30 leverage default

    def __post_init__(self) -> None:
        for attr in (
            "contract_size",
            "pip_size",
            "tick_size",
            "pip_value_per_lot_quote",
            "min_volume",
            "max_volume",
            "volume_step",
            "margin_percentage",
        ):
            object.__setattr__(self, attr, _as_decimal(getattr(self, attr), field_name=attr))


# Canonical verified instrument specifications (Vantage Markets & Institutional MT5 Standards)
CANONICAL_SPECS: dict[str, InstrumentTradingSpec] = {
    "EURUSD": InstrumentTradingSpec(
        symbol="EURUSD",
        base_currency="EUR",
        quote_currency="USD",
        contract_size=Decimal("100000"),
        pip_size=Decimal("0.0001"),
        tick_size=Decimal("0.00001"),
        pip_value_per_lot_quote=Decimal("10.00"),  # 100,000 * 0.0001 = $10.00 USD
    ),
    "GBPUSD": InstrumentTradingSpec(
        symbol="GBPUSD",
        base_currency="GBP",
        quote_currency="USD",
        contract_size=Decimal("100000"),
        pip_size=Decimal("0.0001"),
        tick_size=Decimal("0.00001"),
        pip_value_per_lot_quote=Decimal("10.00"),  # 100,000 * 0.0001 = $10.00 USD
    ),
    "USDJPY": InstrumentTradingSpec(
        symbol="USDJPY",
        base_currency="USD",
        quote_currency="JPY",
        contract_size=Decimal("100000"),
        pip_size=Decimal("0.01"),
        tick_size=Decimal("0.001"),
        pip_value_per_lot_quote=Decimal("1000.00"),  # 100,000 * 0.01 = 1,000 JPY
    ),
    "XAUUSD": InstrumentTradingSpec(
        symbol="XAUUSD",
        base_currency="XAU",
        quote_currency="USD",
        contract_size=Decimal("100"),             # 1 standard lot = 100 troy ounces
        pip_size=Decimal("0.10"),                 # 1 pip = 10 cents ($0.10)
        tick_size=Decimal("0.01"),                # 1 tick = 1 cent ($0.01)
        pip_value_per_lot_quote=Decimal("10.00"),  # 100 oz * $0.10 = $10.00 USD
    ),
    "BTCUSD": InstrumentTradingSpec(
        symbol="BTCUSD",
        base_currency="BTC",
        quote_currency="USD",
        contract_size=Decimal("1"),               # 1 standard lot = 1 Bitcoin
        pip_size=Decimal("1.00"),                 # 1 point/pip = $1.00 USD
        tick_size=Decimal("0.01"),
        pip_value_per_lot_quote=Decimal("1.00"),  # 1 BTC * $1.00 = $1.00 USD
    ),
    "ETHUSD": InstrumentTradingSpec(
        symbol="ETHUSD",
        base_currency="ETH",
        quote_currency="USD",
        contract_size=Decimal("1"),               # 1 standard lot = 1 Ethereum
        pip_size=Decimal("1.00"),                 # 1 point/pip = $1.00 USD
        tick_size=Decimal("0.01"),
        pip_value_per_lot_quote=Decimal("1.00"),  # 1 ETH * $1.00 = $1.00 USD
    ),
    "AUDUSD": InstrumentTradingSpec(
        symbol="AUDUSD",
        base_currency="AUD",
        quote_currency="USD",
        contract_size=Decimal("100000"),
        pip_size=Decimal("0.0001"),
        tick_size=Decimal("0.00001"),
        pip_value_per_lot_quote=Decimal("10.00"),  # 100,000 * 0.0001 = $10.00 USD
    ),
    "USDCAD": InstrumentTradingSpec(
        symbol="USDCAD",
        base_currency="USD",
        quote_currency="CAD",
        contract_size=Decimal("100000"),
        pip_size=Decimal("0.0001"),
        tick_size=Decimal("0.00001"),
        pip_value_per_lot_quote=Decimal("10.00"),  # 100,000 * 0.0001 = $10.00 CAD
    ),
}

# Aliases for USDT-denominated crypto pairs
CANONICAL_SPECS["BTCUSDT"] = CANONICAL_SPECS["BTCUSD"]
CANONICAL_SPECS["ETHUSDT"] = CANONICAL_SPECS["ETHUSD"]


def get_canonical_instrument_spec(symbol: str) -> InstrumentTradingSpec:
    clean_sym = symbol.replace("/", "").replace("_", "").replace("-", "").upper()
    if clean_sym in ("SOL", "SOLUSD", "SOLUSDT"):
        raise ValueError(f"ABSOLUTE_SOL_BAN: Trading {symbol} is permanently and unconditionally prohibited.")
    if clean_sym == "BTCUSDT":
        clean_sym = "BTCUSD"
    elif clean_sym == "ETHUSDT":
        clean_sym = "ETHUSD"
    if clean_sym not in CANONICAL_SPECS:
        raise KeyError(f"Unsupported trading symbol for position sizing: {symbol} (canonical: {clean_sym})")
    return CANONICAL_SPECS[clean_sym]


class UniversalPositionSizer:
    """Calculates risk-bounded position sizes with adverse quantization and currency normalization."""

    def __init__(self, specs: dict[str, InstrumentTradingSpec] | None = None) -> None:
        self.specs = specs or CANONICAL_SPECS

    def calculate_lot_size(
        self,
        account_equity: Decimal,
        risk_pct: Decimal,
        stop_loss_pips: Decimal,
        symbol: str,
        quote_to_account_rate: Decimal = Decimal("1.0"),  # e.g., for USDJPY quote is JPY, so 1/USDJPY rate converts JPY to USD
        slippage_buffer_pips: Decimal = Decimal("0.0"),
        current_drawdown_pct: Decimal = Decimal("0.0"),
    ) -> Decimal:
        """Calculate bit-exact position size in lots, rounding strictly DOWN to volume_step.

        Includes institutional auto-throttle drawdown steps:
        - Drawdown >= 4.0%: 0.0 lots (trading halt)
        - Drawdown >= 3.0%: 0.50x risk throttle
        - Drawdown >= 2.0%: 0.75x risk throttle
        - Drawdown >= 1.0%: 0.90x risk throttle

        Formula:
            Risk Amount = Account Equity * (Risk Percentage * Throttle Multiplier)
            Total Stop Exposure Pips = Stop Loss Pips + Slippage Buffer Pips
            Pip Value in Account Currency = Pip Value in Quote Currency * Quote to Account Rate
            Exposure Per Lot = Total Stop Exposure Pips * Pip Value in Account Currency
            Raw Lots = Risk Amount / Exposure Per Lot
            Quantized Lots = floor(Raw Lots / volume_step) * volume_step
        """
        equity = _as_decimal(account_equity, field_name="account_equity")
        risk_p = _as_decimal(risk_pct, field_name="risk_pct")
        sl_pips = _as_decimal(stop_loss_pips, field_name="stop_loss_pips")
        conv_rate = _as_decimal(quote_to_account_rate, field_name="quote_to_account_rate")
        slip_buffer = _as_decimal(slippage_buffer_pips, field_name="slippage_buffer_pips")
        current_dd = _as_decimal(current_drawdown_pct, field_name="current_drawdown_pct")

        if equity <= 0:
            logger.warning("Position sizing rejected: Account equity is non-positive (%s)", equity)
            return Decimal("0.0")

        if sl_pips <= 0:
            raise ValueError(f"Stop loss distance must be strictly positive: {sl_pips}")

        # Auto-throttle drawdown step policy
        throttle_mult = Decimal("1.0")
        if current_dd >= Decimal("0.04"):
            logger.warning("Auto-throttle: Account drawdown %s >= 4.0%% ceiling; sizing reduced to 0.0 lots", current_dd)
            return Decimal("0.0")
        elif current_dd >= Decimal("0.03"):
            throttle_mult = Decimal("0.50")
        elif current_dd >= Decimal("0.02"):
            throttle_mult = Decimal("0.75")
        elif current_dd >= Decimal("0.01"):
            throttle_mult = Decimal("0.90")

        spec = get_canonical_instrument_spec(symbol)
        risk_amount = equity * (risk_p * throttle_mult)
        effective_stop_pips = sl_pips + slip_buffer

        # Monetary exposure per 1.0 standard lot in account currency
        pip_value_account = spec.pip_value_per_lot_quote * conv_rate
        exposure_per_lot = effective_stop_pips * pip_value_account

        if exposure_per_lot <= 0:
            raise ValueError(f"Calculated monetary exposure per lot is non-positive: {exposure_per_lot}")

        raw_lots = risk_amount / exposure_per_lot

        # Strict adverse quantization: ROUND_DOWN (floor) to volume_step to prevent risk expansion
        step = spec.volume_step
        quantized_lots = (raw_lots // step) * step

        # Cap by maximum allowable volume
        if quantized_lots > spec.max_volume:
            quantized_lots = spec.max_volume

        # If quantized lots are below minimum broker volume, we CANNOT take the trade safely
        if quantized_lots < spec.min_volume:
            logger.info(
                "Calculated position size (%s) below broker minimum volume (%s) for %s; trade rejected",
                quantized_lots,
                spec.min_volume,
                symbol,
            )
            return Decimal("0.0")

        return quantized_lots.quantize(step, rounding=ROUND_DOWN)


def resolve_quote_to_account_rate(symbol: str, market_price: Decimal) -> Decimal:
    """Resolve quote-to-USD conversion rate for dynamic position sizing."""
    spec = get_canonical_instrument_spec(symbol)
    if spec.quote_currency == "USD":
        return Decimal("1.0")
    price_dec = _as_decimal(market_price, field_name="market_price")
    if price_dec <= Decimal("0"):
        raise ValueError(f"market_price must be strictly positive for {symbol}: {market_price}")
    if spec.base_currency == "USD":
        return Decimal("1.0") / price_dec
    raise ValueError(
        f"Unsupported cross-currency quote conversion for {symbol} ({spec.base_currency}/{spec.quote_currency})"
    )


def calculate_paper_order_quantity(
    *,
    account_equity: Decimal,
    risk_pct: Decimal,
    entry_price: Decimal,
    stop_loss: Decimal,
    symbol: str,
    sizer: UniversalPositionSizer | None = None,
    max_order_notional: Decimal = Decimal("25000.00"),
) -> Decimal:
    """Compute PaperTradingPipeline base-unit quantity aligned with UniversalPositionSizer & FORTRESS caps."""
    price_dec = _as_decimal(entry_price, field_name="entry_price")
    sl_dec = _as_decimal(stop_loss, field_name="stop_loss")
    sl_dist = abs(price_dec - sl_dec)
    if price_dec <= Decimal("0") or sl_dist <= Decimal("0"):
        return Decimal("0")

    spec = get_canonical_instrument_spec(symbol)
    sl_pips = sl_dist / spec.pip_size
    if sl_pips <= Decimal("0"):
        return Decimal("0")

    pos_sizer = sizer or UniversalPositionSizer()
    conv_rate = resolve_quote_to_account_rate(symbol, price_dec)
    lots = pos_sizer.calculate_lot_size(
        account_equity=account_equity,
        risk_pct=risk_pct,
        stop_loss_pips=sl_pips,
        symbol=symbol,
        quote_to_account_rate=conv_rate,
    )
    if lots <= Decimal("0"):
        return Decimal("0")

    # PaperTradingPipeline accounts PnL & notional with contract_size=1.0 (base units),
    # while FORTRESS checks quantity * effective_price <= max_order_notional.
    units = (lots * spec.contract_size).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    if max_order_notional > Decimal("0"):
        safe_ceiling = (max_order_notional * Decimal("0.98")) / price_dec
        ceiling_units = safe_ceiling.quantize(Decimal("0.01"), rounding=ROUND_DOWN)
        units = min(units, ceiling_units)
    return max(Decimal("0"), units)
