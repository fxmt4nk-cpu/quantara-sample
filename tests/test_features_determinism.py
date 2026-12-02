"""Determinism and look-ahead proofs for the feature engine (TASK-012).

Every built-in feature must satisfy three properties on the same input series:

1. **Repeatability** - five consecutive runs produce identical output.
2. **Context independence** - a hostile ambient ``decimal`` context (precision 5,
   ``ROUND_DOWN``) cannot change a result, and the engine never mutates the
   ambient context while computing.
3. **No look-ahead** - computing over a truncated prefix yields exactly the
   values the full computation produced at those positions, for every cut
   point. This is the structural proof that output[i] depends only on
   inputs[0..i].

The input series deliberately contains a ``None`` observation so the proofs
also cover the gap/restart behaviour of the recursive indicators.
"""

from __future__ import annotations

import decimal
from collections.abc import Callable
from decimal import Decimal

import pytest

from quantara.features import atr, bollinger, ema, macd, rsi, sma
from quantara.features.series import Series


def series(*items: str | None) -> Series:
    """Build a series from exact decimal literals; ``None`` means "missing"."""
    return tuple(None if item is None else Decimal(item) for item in items)


# One shared OHLC slice: 12 bars, with a missing close at index 4 so the gap
# handling of every indicator is exercised by all three proofs.
CLOSES = series("10", "11", "10", "11", None, "12", "11", "13", "12", "14", "13", "15")
HIGHS = series("11", "12", "11", "12", "13", "13", "12", "14", "13", "15", "14", "16")
LOWS = series("9", "10", "9", "10", "10", "11", "10", "12", "11", "13", "12", "14")


def _sma(values: Series) -> tuple[Series, ...]:
    return (sma(values, period=3),)


def _ema(values: Series) -> tuple[Series, ...]:
    return (ema(values, period=3),)


def _rsi(values: Series) -> tuple[Series, ...]:
    return (rsi(values, period=3),)


def _macd(values: Series) -> tuple[Series, ...]:
    result = macd(values, fast=3, slow=5, signal=3)
    return (result.macd, result.signal, result.histogram)


def _atr(values: Series) -> tuple[Series, ...]:
    return (atr(HIGHS[: len(values)], LOWS[: len(values)], values, period=3),)


def _bollinger(values: Series) -> tuple[Series, ...]:
    result = bollinger(values, period=4, k=Decimal("2"))
    return (result.middle, result.upper, result.lower, result.stddev)


CASES: dict[str, Callable[[Series], tuple[Series, ...]]] = {
    "atr": _atr,
    "bollinger": _bollinger,
    "ema": _ema,
    "macd": _macd,
    "rsi": _rsi,
    "sma": _sma,
}


def test_the_shared_input_series_actually_contains_a_gap() -> None:
    # guards against the proofs above silently degenerating: if nobody here
    # sees a None, the gap paths are never exercised by the three properties
    assert None in CLOSES
    assert all(high is not None for high in HIGHS)
    assert all(low is not None for low in LOWS)


@pytest.mark.parametrize("name", sorted(CASES))
def test_repeated_computation_is_identical(name: str) -> None:
    case = CASES[name]
    runs = [case(CLOSES) for _ in range(5)]
    first = runs[0]
    assert any(value is not None for component in first for value in component), (
        f"{name} produced nothing but missing values - the comparison is vacuous"
    )
    for run in runs[1:]:
        assert run == first, f"{name} is not repeatable"


@pytest.mark.parametrize("name", sorted(CASES))
def test_result_does_not_depend_on_the_ambient_decimal_context(name: str) -> None:
    case = CASES[name]
    baseline = case(CLOSES)
    with decimal.localcontext() as ambient:
        ambient.prec = 5
        ambient.rounding = decimal.ROUND_DOWN
        observed = case(CLOSES)
        # the engine must compute in its own context, not leak settings back
        assert decimal.getcontext().prec == 5
        assert decimal.getcontext().rounding == decimal.ROUND_DOWN
    assert observed == baseline, f"{name} changed under a hostile ambient context"


@pytest.mark.parametrize("name", sorted(CASES))
def test_no_look_ahead_a_truncated_prefix_matches_the_full_run(name: str) -> None:
    case = CASES[name]
    full = case(CLOSES)
    for cut in range(1, len(CLOSES) + 1):
        prefix = case(CLOSES[:cut])
        assert len(prefix) == len(full), f"{name} changed arity on a prefix of {cut}"
        for index, (whole, part) in enumerate(zip(full, prefix, strict=True)):
            assert len(part) == cut, f"{name}[{index}] changed length on a prefix of {cut}"
            assert part == whole[:cut], (
                f"{name}[{index}] diverged at cut {cut}: reading ahead past index {cut - 1}"
            )


@pytest.mark.parametrize("name", sorted(CASES))
def test_outputs_are_never_fabricated_non_missing_values(name: str) -> None:
    # warm-up positions stay missing - they must not be zero-filled
    case = CASES[name]
    warm_up = case(CLOSES[:2])
    assert all(component[0] is None for component in warm_up), f"{name} invented bar 0"
