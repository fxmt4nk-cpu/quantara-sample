"""Unit tests for Institutional Fibonacci OTE Indicator (ADR-12, ADR-14)."""

from decimal import Decimal
import pytest

from quantara.features import default_registry, fibonacci_ote, FibonacciOteResult


def test_fibonacci_ote_basic_calculation() -> None:
    highs = [Decimal("100.0")] * 5 + [Decimal("200.0")] * 15
    lows = [Decimal("100.0")] * 5 + [Decimal("100.0")] * 15
    # Close retraces to 135 (which is 65% retracement from 200 down towards 100)
    # Range = 100. Bullish OTE zone is between 200 - 78.6 = 121.4 and 200 - 61.8 = 138.2
    closes = [Decimal("100.0")] * 5 + [Decimal("135.0")] * 15

    res = fibonacci_ote(highs, lows, closes, lookback_bars=20)
    assert isinstance(res, FibonacciOteResult)
    assert len(res.swing_high) == 20
    assert res.swing_high[-1] == Decimal("200.0")
    assert res.swing_low[-1] == Decimal("100.0")
    assert res.ote_618[-1] == Decimal("138.200")
    assert res.ote_786[-1] == Decimal("121.400")
    assert res.in_bullish_ote[-1] == Decimal("1")
    assert res.in_bearish_ote[-1] == Decimal("0")


def test_fibonacci_ote_registry_registration() -> None:
    reg = default_registry()
    assert "fibonacci_ote" in reg.names()
    spec = reg.get("fibonacci_ote")
    assert spec.name == "fibonacci_ote"
    assert "lookback_bars" in spec.parameters
