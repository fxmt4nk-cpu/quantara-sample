"""Multi-Currency Financial Accounting & FX Conversion Engine (ADR-12 Compliance).

Provides deterministic quote-to-account currency conversion, contract specifications,
and tick/pip value calculations for institutional CFD and Forex trading.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from quantara.fortress.types import OrderSide


class MissingConversionRateError(ValueError):
    """Raised when an authoritative exchange rate is unavailable for currency conversion."""


class InvalidExchangeRateError(ValueError):
    """Raised when an exchange rate is non-positive or corrupted."""


def _as_decimal(val: Decimal | int | float | str, field_name: str = "value") -> Decimal:
    if isinstance(val, Decimal):
        return val
    try:
        return Decimal(str(val))
    except Exception as exc:
        raise ValueError(f"Cannot convert {field_name}={val!r} to Decimal: {exc}") from exc


@dataclass(frozen=True)
class InstrumentSpecification:
    """Instrument contract specification for CFD and FX trading."""

    symbol: str
    base_currency: str
    quote_currency: str
    contract_size: Decimal = Decimal("1.0")
    tick_size: Decimal = Decimal("0.00001")
    pip_size: Decimal = Decimal("0.0001")
    margin_rate: Decimal = Decimal("0.033333333333333333")  # Default 30:1 leverage (1/30)
    spread_pips: Decimal = Decimal("1.0")
    commission_bps: Decimal = Decimal("0.35")  # 0.35 bps per side (~$3.50 per $100k notional)
    max_order_units: Decimal = Decimal("5000000.0")  # Sanity liquidity ceiling in base units


# Standard institutional specification registry for Quantara target universe
STANDARD_SPECS: dict[str, InstrumentSpecification] = {
    "EUR/USD": InstrumentSpecification(
        symbol="EUR/USD",
        base_currency="EUR",
        quote_currency="USD",
        contract_size=Decimal("1.0"),
        tick_size=Decimal("0.00001"),
        pip_size=Decimal("0.0001"),
        margin_rate=Decimal("0.033333333333333333"),
        spread_pips=Decimal("0.8"),
        commission_bps=Decimal("0.35"),
        max_order_units=Decimal("5000000.0"),
    ),
    "GBP/USD": InstrumentSpecification(
        symbol="GBP/USD",
        base_currency="GBP",
        quote_currency="USD",
        contract_size=Decimal("1.0"),
        tick_size=Decimal("0.00001"),
        pip_size=Decimal("0.0001"),
        margin_rate=Decimal("0.033333333333333333"),
        spread_pips=Decimal("1.1"),
        commission_bps=Decimal("0.35"),
        max_order_units=Decimal("5000000.0"),
    ),
    "USD/JPY": InstrumentSpecification(
        symbol="USD/JPY",
        base_currency="USD",
        quote_currency="JPY",
        contract_size=Decimal("1.0"),
        tick_size=Decimal("0.001"),
        pip_size=Decimal("0.01"),
        margin_rate=Decimal("0.033333333333333333"),
        spread_pips=Decimal("0.9"),
        commission_bps=Decimal("0.35"),
        max_order_units=Decimal("5000000.0"),
    ),
    "USD/CAD": InstrumentSpecification(
        symbol="USD/CAD",
        base_currency="USD",
        quote_currency="CAD",
        contract_size=Decimal("1.0"),
        tick_size=Decimal("0.00001"),
        pip_size=Decimal("0.0001"),
        margin_rate=Decimal("0.033333333333333333"),
        spread_pips=Decimal("1.2"),
        commission_bps=Decimal("0.35"),
        max_order_units=Decimal("5000000.0"),
    ),
    "AUD/USD": InstrumentSpecification(
        symbol="AUD/USD",
        base_currency="AUD",
        quote_currency="USD",
        contract_size=Decimal("1.0"),
        tick_size=Decimal("0.00001"),
        pip_size=Decimal("0.0001"),
        margin_rate=Decimal("0.033333333333333333"),
        spread_pips=Decimal("1.0"),
        commission_bps=Decimal("0.35"),
        max_order_units=Decimal("5000000.0"),
    ),
    "XAU/USD": InstrumentSpecification(
        symbol="XAU/USD",
        base_currency="XAU",
        quote_currency="USD",
        contract_size=Decimal("1.0"),
        tick_size=Decimal("0.01"),
        pip_size=Decimal("0.10"),
        margin_rate=Decimal("0.05"),  # 20:1 leverage for Gold
        spread_pips=Decimal("2.5"),
        commission_bps=Decimal("1.00"),
        max_order_units=Decimal("1000.0"),
    ),
    "BTC/USD": InstrumentSpecification(
        symbol="BTC/USD",
        base_currency="BTC",
        quote_currency="USD",
        contract_size=Decimal("1.0"),
        tick_size=Decimal("0.10"),
        pip_size=Decimal("1.00"),
        margin_rate=Decimal("0.50"),  # 2:1 leverage for Crypto
        spread_pips=Decimal("25.0"),
        commission_bps=Decimal("5.00"),
        max_order_units=Decimal("25.0"),
    ),
    "ETH/USD": InstrumentSpecification(
        symbol="ETH/USD",
        base_currency="ETH",
        quote_currency="USD",
        contract_size=Decimal("1.0"),
        tick_size=Decimal("0.01"),
        pip_size=Decimal("0.10"),
        margin_rate=Decimal("0.50"),
        spread_pips=Decimal("1.5"),
        commission_bps=Decimal("5.00"),
        max_order_units=Decimal("250.0"),
    ),
}


def parse_symbol(symbol: str) -> tuple[str, str]:
    """Parse base and quote currency from an instrument symbol.

    Examples:
        'EUR/USD' -> ('EUR', 'USD')
        'USDJPY'  -> ('USD', 'JPY')
    """
    clean = symbol.strip().upper()
    if "/" in clean:
        parts = clean.split("/", 1)
        return parts[0].strip(), parts[1].strip()
    if "_" in clean:
        parts = clean.split("_", 1)
        return parts[0].strip(), parts[1].strip()
    if len(clean) == 6:
        return clean[:3], clean[3:]
    if len(clean) <= 5 and clean.isalpha():
        return clean, "USD"
    raise ValueError(f"Unrecognized symbol format: {symbol}")


def get_instrument_spec(symbol: str) -> InstrumentSpecification:
    """Retrieve or dynamically construct specification for a symbol."""
    clean = symbol.strip().upper()
    if clean in STANDARD_SPECS:
        return STANDARD_SPECS[clean]
    base, quote = parse_symbol(clean)
    normalized_key = f"{base}/{quote}"
    if normalized_key in STANDARD_SPECS:
        return STANDARD_SPECS[normalized_key]
    return InstrumentSpecification(
        symbol=normalized_key,
        base_currency=base,
        quote_currency=quote,
    )


class CurrencyConverter:
    """Deterministic, pure Decimal multi-currency conversion service."""

    @staticmethod
    def convert(
        amount: Decimal,
        from_currency: str,
        to_currency: str,
        market_quotes: Mapping[str, Decimal],
    ) -> Decimal:
        """Convert a financial amount from from_currency into to_currency.

        Args:
            amount: The monetary amount to convert.
            from_currency: Source currency ISO code (e.g., 'JPY').
            to_currency: Destination reporting currency ISO code (e.g., 'USD').
            market_quotes: Real-time mid-price quotes keyed by canonical symbol (e.g., 'USD/JPY': 158.00).

        Returns:
            The equivalent amount in to_currency as pure Decimal.

        Raises:
            MissingConversionRateError: If no valid conversion path exists.
            InvalidExchangeRateError: If a conversion rate is <= 0.
        """
        amount_dec = _as_decimal(amount, "amount")
        src = from_currency.strip().upper()
        dst = to_currency.strip().upper()

        if src == dst:
            return amount_dec

        # Normalize quotes keys to 'BASE/QUOTE'
        norm_quotes: dict[str, Decimal] = {}
        for k, v in market_quotes.items():
            try:
                b, q = parse_symbol(k)
                norm_quotes[f"{b}/{q}"] = _as_decimal(v, f"quote_{k}")
            except Exception:
                norm_quotes[k.strip().upper()] = _as_decimal(v, f"quote_{k}")

        # 1. Direct pair: SRC/DST (e.g. EUR/USD converting EUR -> USD)
        direct_key = f"{src}/{dst}"
        if direct_key in norm_quotes:
            rate = norm_quotes[direct_key]
            if rate <= Decimal("0"):
                raise InvalidExchangeRateError(f"Exchange rate for {direct_key} must be positive, got {rate}")
            return amount_dec * rate

        # 2. Inverted pair: DST/SRC (e.g. USD/JPY converting JPY -> USD)
        inv_key = f"{dst}/{src}"
        if inv_key in norm_quotes:
            rate = norm_quotes[inv_key]
            if rate <= Decimal("0"):
                raise InvalidExchangeRateError(f"Exchange rate for {inv_key} must be positive, got {rate}")
            return amount_dec / rate

        # 3. Cross currency via USD bridge
        if src != "USD" and dst != "USD":
            # Convert src -> USD
            src_usd_rate: Decimal | None = None
            if f"{src}/USD" in norm_quotes:
                src_usd_rate = norm_quotes[f"{src}/USD"]
                amount_in_usd = amount_dec * src_usd_rate
            elif f"USD/{src}" in norm_quotes:
                src_usd_rate = norm_quotes[f"USD/{src}"]
                if src_usd_rate <= Decimal("0"):
                    raise InvalidExchangeRateError(f"Exchange rate for USD/{src} must be positive")
                amount_in_usd = amount_dec / src_usd_rate
            else:
                raise MissingConversionRateError(
                    f"No conversion path found for {src} -> USD to bridge to {dst}"
                )

            # Convert USD -> dst
            if f"USD/{dst}" in norm_quotes:
                usd_dst_rate = norm_quotes[f"USD/{dst}"]
                if usd_dst_rate <= Decimal("0"):
                    raise InvalidExchangeRateError(f"Exchange rate for USD/{dst} must be positive")
                return amount_in_usd * usd_dst_rate
            elif f"{dst}/USD" in norm_quotes:
                dst_usd_rate = norm_quotes[f"{dst}/USD"]
                if dst_usd_rate <= Decimal("0"):
                    raise InvalidExchangeRateError(f"Exchange rate for {dst}/USD must be positive")
                return amount_in_usd / dst_usd_rate
            else:
                raise MissingConversionRateError(
                    f"No conversion path found for USD -> {dst} after bridging from {src}"
                )

        raise MissingConversionRateError(
            f"No exchange rate available in market_quotes to convert {src} to {dst}. "
            f"Available quotes: {list(norm_quotes.keys())}"
        )

    @classmethod
    def compute_pnl_in_account_currency(
        cls,
        side: OrderSide,
        entry_price: Decimal,
        exit_price: Decimal,
        quantity: Decimal,
        symbol: str,
        account_currency: str,
        market_quotes: Mapping[str, Decimal],
        contract_multiplier: Decimal = Decimal("1.0"),
    ) -> tuple[Decimal, Decimal]:
        """Compute Gross PnL in quote currency and converted to account reporting currency.

        Returns:
            (gross_pnl_quote_currency, gross_pnl_account_currency)
        """
        entry_p = _as_decimal(entry_price, "entry_price")
        exit_p = _as_decimal(exit_price, "exit_price")
        qty = _as_decimal(quantity, "quantity")
        mult = _as_decimal(contract_multiplier, "contract_multiplier")

        spec = get_instrument_spec(symbol)
        if side == OrderSide.BUY:
            gross_quote = (exit_p - entry_p) * qty * mult
        else:
            gross_quote = (entry_p - exit_p) * qty * mult

        gross_account = cls.convert(
            amount=gross_quote,
            from_currency=spec.quote_currency,
            to_currency=account_currency,
            market_quotes=market_quotes,
        )
        return gross_quote, gross_account


def compute_instrument_execution_cost(
    symbol: str,
    fill_qty: Decimal,
    fill_price: Decimal,
    account_currency: str,
    market_quotes: Mapping[str, Decimal],
    commission_bps_override: Decimal | None = None,
) -> tuple[Decimal, Decimal]:
    """Compute per-side execution commission in quote currency and converted to account currency.

    Ensures entry and exit fees use the exact same per-instrument model and converts
    non-USD quote fees (e.g., JPY on USD/JPY) into the account reporting currency.
    """
    qty = _as_decimal(fill_qty, "fill_qty")
    price = _as_decimal(fill_price, "fill_price")
    spec = get_instrument_spec(symbol)
    bps = (
        _as_decimal(commission_bps_override, "commission_bps_override")
        if commission_bps_override is not None
        else spec.commission_bps
    )
    notional_quote = qty * price * spec.contract_size
    fee_quote = notional_quote * (bps / Decimal("10000"))
    fee_account = CurrencyConverter.convert(
        amount=fee_quote,
        from_currency=spec.quote_currency,
        to_currency=account_currency,
        market_quotes=market_quotes,
    )
    return fee_quote, fee_account
