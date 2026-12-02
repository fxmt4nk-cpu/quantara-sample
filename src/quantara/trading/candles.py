"""Closed UTC candle aggregation from chronological one-minute OHLCV data."""

from __future__ import annotations

import time
from decimal import Decimal, InvalidOperation
from typing import Any


def aggregate_candles(
    candles: list[list[Any]],
    minutes: int,
    now_ms: int | None = None,
) -> list[list[Any]]:
    """Return complete 1/5/15-minute bars in Binance's first-seven-field layout.

    Input must be consecutive, UTC-aligned M1 bars, with inclusive close times
    (open + 59999). Gaps, duplicates, disorder and malformed OHLCV raise
    ValueError rather than silently constructing a misleading series. Partial
    edge buckets and bars not yet closed at now_ms are excluded. Numeric fields
    are decimal strings, preserving precision without a float round-trip.
    """
    if type(minutes) is not int or minutes not in (1, 5, 15, 60):
        raise ValueError("minutes must be 1, 5, 15 or 60")
    if now_ms is None:
        now_ms = time.time_ns() // 1_000_000
    if type(now_ms) is not int or now_ms < 0:
        raise ValueError("now_ms must be a non-negative integer")
    interval = minutes * 60_000
    parsed: list[tuple[int, list[Decimal]]] = []
    previous: int | None = None
    for row in candles:
        try:
            start, end = int(row[0]), int(row[6])
            if Decimal(str(row[0])) != start or Decimal(str(row[6])) != end:
                raise ValueError("fractional candle timestamp")
            values = [Decimal(str(v)) for v in row[1:6]]
            if len(values) != 5 or any(not v.is_finite() for v in values):
                raise ValueError("invalid OHLCV")
            opening, high, low, close, volume = values
            if min(opening, high, low, close) <= 0 or volume < 0:
                raise ValueError("invalid OHLCV")
            if low > min(opening, close) or high < max(opening, close) or low > high:
                raise ValueError("inconsistent OHLC prices")
        except (IndexError, TypeError, InvalidOperation, OverflowError) as exc:
            raise ValueError("malformed M1 candle") from exc
        if start < 0 or start % 60_000 or end != start + 59_999:
            raise ValueError("candles must be UTC-aligned M1 bars")
        if previous is not None and start != previous + 60_000:
            raise ValueError("M1 candles must be contiguous without duplicates")
        previous = start
        if end < now_ms:
            parsed.append((start, values))

    result: list[list[Any]] = []
    i = 0
    while i < len(parsed):
        start = parsed[i][0]
        if start % interval:
            i += 1
            continue
        group = parsed[i : i + minutes]
        if len(group) < minutes or start + interval > now_ms:
            break
        result.append(
            [
                start,
                str(group[0][1][0]),
                str(max(v[1] for _, v in group)),
                str(min(v[2] for _, v in group)),
                str(group[-1][1][3]),
                str(sum((v[4] for _, v in group), Decimal("0"))),
                start + interval - 1,
            ]
        )
        i += minutes
    return result
