"""Multi-Currency Financial Accounting & FX Conversion Engine (ADR-12 Compliance).

Re-exports core currency conversion and instrument specifications from quantara.market_data.currency
while maintaining full backwards compatibility for quantara.trading callers.
"""

from __future__ import annotations

from quantara.market_data.currency import (
    STANDARD_SPECS,
    CurrencyConverter,
    InstrumentSpecification,
    InvalidExchangeRateError,
    MissingConversionRateError,
    _as_decimal,
    get_instrument_spec,
    parse_symbol,
)

__all__ = [
    "CurrencyConverter",
    "InstrumentSpecification",
    "InvalidExchangeRateError",
    "MissingConversionRateError",
    "STANDARD_SPECS",
    "_as_decimal",
    "get_instrument_spec",
    "parse_symbol",
]
