"""Conservative stop proposals using immutable entry-order risk, never current SL."""

from __future__ import annotations

import math
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any


def initial_risk(position: dict[str, Any], orders: list[dict[str, Any]]) -> float | None:
    """Only simple, single-entry positions have an unambiguous original risk.

    MT5's completed opening order retains its original SL after SLTP changes.
    Scale-ins and reversals deliberately require a richer risk ledger.
    """
    identifier = int(position.get("identifier", position["ticket"]))
    if position.get("type") not in ("BUY", "SELL"):
        return None
    entries = [
        o
        for o in orders
        if int(o.get("position_id", 0)) == identifier and int(o.get("ticket", 0)) == identifier
    ]
    if len(entries) != 1:
        return None
    order = entries[0]
    side = 0 if position["type"] == "BUY" else 1
    # Market, limit, stop and stop-limit opening orders share MT5 side parity.
    if int(order.get("type", -1)) not in ((0, 2, 4, 6) if side == 0 else (1, 3, 5, 7)):
        return None
    entry = float(position["price_open"])
    original_sl = float(order.get("sl", 0))
    risk = entry - original_sl if side == 0 else original_sl - entry
    if original_sl <= 0 or not math.isfinite(risk) or risk <= 0:
        return None
    return risk


def atr(candles: list[list[Any]], period: int = 14) -> float | None:
    if len(candles) < period + 1:
        return None
    ranges = []
    for previous, current in zip(candles[-period - 1 : -1], candles[-period:], strict=True):
        high, low, close = float(current[2]), float(current[3]), float(previous[4])
        if not all(math.isfinite(v) and v > 0 for v in (high, low, close)) or high < low:
            return None
        ranges.append(max(high - low, abs(high - close), abs(low - close)))
    value = sum(ranges) / period
    return value if value > 0 else None


def propose_stop(
    position: dict[str, Any],
    symbol: dict[str, Any],
    tick: dict[str, Any],
    risk: float,
    *,
    trailing_atr: float | None = None,
) -> float | None:
    """Break even at 1R, then trail marked runners by two closed-bar ATRs."""
    long = position["type"] == "BUY"
    entry, old = float(position["price_open"]), float(position.get("sl", 0))
    market = float(tick["bid"] if long else tick["ask"])
    point = float(symbol["point"])
    step = float(symbol.get("trade_tick_size", 0)) or point
    if not all(math.isfinite(v) for v in (entry, old, market, point, step, risk)):
        return None
    if min(entry, market, point, step, risk) <= 0:
        return None
    if (market - entry if long else entry - market) < risk:
        return None
    stop = entry
    if trailing_atr is not None and math.isfinite(trailing_atr) and trailing_atr > 0:
        stop = (
            max(stop, market - 2 * trailing_atr) if long else min(stop, market + 2 * trailing_atr)
        )
    distance = (
        max(int(symbol.get("trade_stops_level", 0)), int(symbol.get("trade_freeze_level", 0)))
        * point
    )
    # Add a tick to stay outside a broker's inclusive freeze boundary.
    boundary = market - distance - step if long else market + distance + step
    stop = min(stop, boundary) if long else max(stop, boundary)
    rounding = ROUND_FLOOR if long else ROUND_CEILING
    stop = float(
        (Decimal(str(stop)) / Decimal(str(step))).to_integral_value(rounding=rounding)
        * Decimal(str(step))
    )
    stop = round(stop, int(symbol["digits"]))
    if stop <= 0 or (stop < entry if long else stop > entry):
        return None
    if old > 0 and (stop <= old if long else stop >= old):
        return None
    freeze = int(symbol.get("trade_freeze_level", 0)) * point
    if old > 0 and (market - old if long else old - market) <= freeze:
        return None
    return stop
