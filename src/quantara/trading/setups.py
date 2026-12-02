"""Curated quantitative trading setups for live paper validation (Phase 7)."""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import ROUND_DOWN, Decimal
from typing import Any

from quantara.features.indicators import atr, bollinger, donchian, ema, rsi

__all__ = [
    "EvaluatedSetup",
    "PositionSizingResult",
    "StrategyEvaluator",
    "calculate_risk_position_size",
]


@dataclass(frozen=True)
class PositionSizingResult:
    """Exact position size calculated from risk and account balance."""

    quantity: Decimal
    risk_amount_usd: Decimal
    risk_pct: Decimal
    notional_usd: Decimal


def calculate_risk_position_size(
    symbol: str,
    account_balance: Decimal,
    entry_price: Decimal,
    stop_loss: Decimal,
    risk_pct: Decimal = Decimal("1.0"),
    max_notional_pct: Decimal | None = None,
    volatility_scale: Decimal = Decimal("1.0"),
    allow_minimum_lot_floor: bool = True,
) -> PositionSizingResult:
    """Floor size to instrument step without exceeding risk budget or capital allocation.

    XAUUSD is 100 oz/lot: a .10 pip is $10/lot and a .01 tick is $1/lot.
    Invalid inputs and budgets below the minimum step produce an all-zero result.
    Calculates size dynamically from equity risk budget, stop loss distance, and
    optional single-position capital allocation ceiling (% of equity).
    """
    zero = PositionSizingResult(*(Decimal("0") for _ in range(4)))
    try:
        acc_bal = Decimal(str(account_balance))
        ep = Decimal(str(entry_price))
        sl = Decimal(str(stop_loss))
        rp = Decimal(str(risk_pct))
        vs = Decimal(str(volatility_scale))
    except Exception:
        return zero

    if any(
        not v.is_finite() or v <= 0
        for v in (acc_bal, ep, sl, rp, vs)
    ):
        return zero
    sl_dist = abs(ep - sl)
    if not sl_dist:
        return zero
    sym = symbol.upper()
    if sym in ("SOLUSD", "SOLUSDT", "SOL"):
        raise ValueError(f"Prohibited instrument {symbol} (Absolute SOL Ban)")
    if sym == "XAUUSD" and any(p != p.quantize(Decimal("0.01")) for p in (ep, sl)):
        return zero
    contract = (
        Decimal("100000")
        if sym in ("EURUSD", "GBPUSD", "USDJPY")
        else (
            Decimal("100")
            if sym == "XAUUSD"
            else Decimal("1")
        )
    )
    step = {
        "BTCUSDT": Decimal("0.001"),  # Paper/Spot crypto step
        "BTCUSD": Decimal("0.01"),  # Vantage MT5 broker minimum volume
        "ETHUSDT": Decimal("0.01"),
        "ETHUSD": Decimal("0.01"),
        "XAUUSD": Decimal("0.01"),
    }.get(sym, Decimal("0.01"))

    risk_per_unit = sl_dist * contract
    notional_per_unit = entry_price * contract
    if sym == "USDJPY":
        risk_per_unit /= entry_price
        notional_per_unit = contract

    budget = account_balance * min(risk_pct * volatility_scale, Decimal("5.0")) / 100
    qty_by_risk = budget / risk_per_unit

    if (
        max_notional_pct is not None
        and max_notional_pct.is_finite()
        and max_notional_pct > Decimal("0")
    ):
        max_notional = account_balance * max_notional_pct
        qty_by_capital = max_notional / notional_per_unit
        raw_qty = min(qty_by_risk, qty_by_capital)
    else:
        raw_qty = qty_by_risk

    # Technical safety ceiling against corrupt broker order volume overflow
    max_broker_lots = Decimal("100.0")
    raw_qty = min(max_broker_lots, raw_qty)

    qty = raw_qty.quantize(step, rounding=ROUND_DOWN)
    if qty < step:
        # Founder exception: allow minimum 0.01 lot floor for XAUUSD when balance >= $100
        if allow_minimum_lot_floor and sym == "XAUUSD" and account_balance >= Decimal("100.00"):
            qty = step
        else:
            return zero
    actual_risk = qty * risk_per_unit
    return PositionSizingResult(
        quantity=qty,
        risk_amount_usd=actual_risk,
        risk_pct=(actual_risk / account_balance * 100).quantize(Decimal("0.1")),
        notional_usd=qty * notional_per_unit,
    )


@dataclass(frozen=True)
class EvaluatedSetup:
    """A mathematically validated trade setup ready for HITL approval."""

    strategy_name: str
    symbol: str
    side: str  # "LONG" or "SHORT"
    entry_price: Decimal
    stop_loss: Decimal
    take_profit: Decimal
    risk_reward_ratio: Decimal
    reason: str
    bar_time: int
    quantity: Decimal = Decimal("0.05")

    @property
    def strategy_key(self) -> str:
        """Alias strategy_key to strategy_name for uniform fleet tracking."""
        return self.strategy_name


class StrategyEvaluator:
    """Evaluates 4 distinct quantitative setups on closed candlestick series:

    1. RSI Mean Reversion / Reversal (RSI < 35 bounce or RSI > 65 rejection).
    2. Bollinger Bands Envelope Re-entry (Band pierce followed by close back inside).
    3. EMA Dynamic Trend Continuation (EMA 9 / 21 alignment).
    4. Donchian Multi-Timeframe Breakout (Trailing channel breakout + ATR stops).
    """

    def __init__(
        self,
        symbol: str = "BTCUSDT",
        quantity: Decimal | None = None,
        timeframe: str | None = None,
    ) -> None:
        self.symbol = symbol
        self.timeframe = timeframe
        if symbol.upper() in ("SOLUSD", "SOLUSDT", "SOL"):
            raise ValueError(f"Prohibited instrument {symbol} (Absolute SOL Ban)")
        if quantity is not None:
            self.quantity = quantity
        elif symbol == "BTCUSDT":
            self.quantity = Decimal("0.05")
        elif symbol == "ETHUSDT":
            self.quantity = Decimal("1.0")
        elif symbol in ("EURUSD", "GBPUSD", "USDJPY", "XAUUSD"):
            # Vantage MT5 minimum lot size is 0.01 standard lot (1,000 units)
            self.quantity = Decimal("0.01")
        else:
            self.quantity = Decimal("1.0")
        self._last_evaluated_bar: int | None = None
        self._emitted_setups: set[str] = set()

    def evaluate(
        self,
        raw_candles: list[list[Any]],
        account_balance: Decimal | None = None,
        risk_pct: Decimal = Decimal("1.0"),
        max_notional_pct: Decimal | None = None,
        volatility_scale: Decimal = Decimal("1.0"),
    ) -> list[EvaluatedSetup]:
        """Evaluate setups over closed candles.

        raw_candles format: [open_time, open, high, low, close, volume, close_time, ...]
        """
        if len(raw_candles) < 30:
            return []

        # Parse high, low, close into Decimal series
        highs = [Decimal(str(c[2])) for c in raw_candles]
        lows = [Decimal(str(c[3])) for c in raw_candles]
        closes = [Decimal(str(c[4])) for c in raw_candles]
        close_times = [int(c[6]) for c in raw_candles]

        # Trailing closed bar index
        idx = len(closes) - 1
        current_close = closes[idx]
        current_time = close_times[idx]
        bar_key = f"{self.symbol}:{self.timeframe or ''}:{current_time}"

        def _get_qty(sl_price: Decimal) -> Decimal:
            if self.symbol == "XAUUSD":
                sl_price = sl_price.quantize(Decimal("0.01"))
            if account_balance is not None:
                return calculate_risk_position_size(
                    symbol=self.symbol,
                    account_balance=account_balance,
                    entry_price=current_close,
                    stop_loss=sl_price,
                    risk_pct=risk_pct,
                    max_notional_pct=max_notional_pct,
                    volatility_scale=volatility_scale,
                ).quantity
            return self.quantity

        # Calculate indicators across trailing series
        rsi_series = rsi(closes, period=14)
        boll_series = bollinger(closes, period=20, k=Decimal("2.0"))
        ema9_series = ema(closes, period=9)
        ema21_series = ema(closes, period=21)
        atr_series = atr(highs, lows, closes, period=14)

        current_rsi = rsi_series[idx]
        current_upper = boll_series.upper[idx]
        current_lower = boll_series.lower[idx]
        current_ema9 = ema9_series[idx]
        current_ema21 = ema21_series[idx]
        current_atr = atr_series[idx] or Decimal("150.00")

        prev_close = closes[idx - 1]
        prev_rsi = rsi_series[idx - 1]
        prev_upper = boll_series.upper[idx - 1]
        prev_lower = boll_series.lower[idx - 1]
        prev_ema9 = ema9_series[idx - 1]
        prev_ema21 = ema21_series[idx - 1]

        valid_setups: list[EvaluatedSetup] = []

        # -------------------------------------------------------------
        # Setup 1: RSI Oversold/Overbought Reversal
        # -------------------------------------------------------------
        if current_rsi is not None and prev_rsi is not None:
            # Bullish: Oversold bounce back above 32
            if prev_rsi <= Decimal("32.0") and current_rsi > Decimal("32.0"):
                key = f"RSI_LONG_{bar_key}"
                if key not in self._emitted_setups:
                    sl = current_close - (current_atr * Decimal("1.5"))
                    tp = current_close + (current_atr * Decimal("3.0"))
                    valid_setups.append(
                        EvaluatedSetup(
                            strategy_name="RSI Mean Reversion Alpha",
                            symbol=self.symbol,
                            side="LONG",
                            entry_price=current_close,
                            stop_loss=sl,
                            take_profit=tp,
                            risk_reward_ratio=Decimal("2.0"),
                            reason=(
                                f"RSI crossed up from oversold territory ({prev_rsi:.1f} -> "
                                f"{current_rsi:.1f}). Bullish reversal confirmation."
                            ),
                            bar_time=current_time,
                            quantity=_get_qty(sl),
                        )
                    )
                    self._emitted_setups.add(key)

            # Bearish: Overbought rejection back below 68
            elif prev_rsi >= Decimal("68.0") and current_rsi < Decimal("68.0"):
                key = f"RSI_SHORT_{bar_key}"
                if key not in self._emitted_setups:
                    sl = current_close + (current_atr * Decimal("1.5"))
                    tp = current_close - (current_atr * Decimal("3.0"))
                    valid_setups.append(
                        EvaluatedSetup(
                            strategy_name="RSI Mean Reversion Alpha",
                            symbol=self.symbol,
                            side="SHORT",
                            entry_price=current_close,
                            stop_loss=sl,
                            take_profit=tp,
                            risk_reward_ratio=Decimal("2.0"),
                            reason=(
                                f"RSI rejected from overbought territory ({prev_rsi:.1f} -> "
                                f"{current_rsi:.1f}). Bearish reversal confirmation."
                            ),
                            bar_time=current_time,
                            quantity=_get_qty(sl),
                        )
                    )
                    self._emitted_setups.add(key)

        # -------------------------------------------------------------
        # Setup 2: Bollinger Bands Envelope Mean Reversion
        # -------------------------------------------------------------
        if (
            current_lower is not None
            and prev_lower is not None
            and current_upper is not None
            and prev_upper is not None
        ):
            # Bullish: Pierced below lower band then closed back inside
            if prev_close < prev_lower and current_close >= current_lower:
                key = f"BB_LONG_{bar_key}"
                if key not in self._emitted_setups:
                    sl = current_close - (current_atr * Decimal("1.5"))
                    tp = current_close + (current_atr * Decimal("3.0"))
                    valid_setups.append(
                        EvaluatedSetup(
                            strategy_name="Bollinger Band Re-entry",
                            symbol=self.symbol,
                            side="LONG",
                            entry_price=current_close,
                            stop_loss=sl,
                            take_profit=tp,
                            risk_reward_ratio=Decimal("2.0"),
                            reason=(
                                f"Price re-entered Bollinger Envelope from sub-band "
                                f"(${current_close:,.2f} >= ${current_lower:,.2f})."
                            ),
                            bar_time=current_time,
                            quantity=_get_qty(sl),
                        )
                    )
                    self._emitted_setups.add(key)

            # Bearish: Pierced above upper band then closed back inside
            elif prev_close > prev_upper and current_close <= current_upper:
                key = f"BB_SHORT_{bar_key}"
                if key not in self._emitted_setups:
                    sl = current_close + (current_atr * Decimal("1.5"))
                    tp = current_close - (current_atr * Decimal("3.0"))
                    valid_setups.append(
                        EvaluatedSetup(
                            strategy_name="Bollinger Band Re-entry",
                            symbol=self.symbol,
                            side="SHORT",
                            entry_price=current_close,
                            stop_loss=sl,
                            take_profit=tp,
                            risk_reward_ratio=Decimal("2.0"),
                            reason=(
                                f"Price re-entered Bollinger Envelope from upper-band "
                                f"(${current_close:,.2f} <= ${current_upper:,.2f})."
                            ),
                            bar_time=current_time,
                            quantity=_get_qty(sl),
                        )
                    )
                    self._emitted_setups.add(key)

        # -------------------------------------------------------------
        # Setup 3: EMA Dynamic Trend Crossover
        # -------------------------------------------------------------
        if (
            current_ema9 is not None
            and prev_ema9 is not None
            and current_ema21 is not None
            and prev_ema21 is not None
        ):
            # Bullish Golden Cross
            if prev_ema9 <= prev_ema21 and current_ema9 > current_ema21:
                key = f"EMA_LONG_{bar_key}"
                if key not in self._emitted_setups:
                    sl = current_close - (current_atr * Decimal("1.5"))
                    tp = current_close + (current_atr * Decimal("3.0"))
                    valid_setups.append(
                        EvaluatedSetup(
                            strategy_name="EMA Dynamic Trend Breakout",
                            symbol=self.symbol,
                            side="LONG",
                            entry_price=current_close,
                            stop_loss=sl,
                            take_profit=tp,
                            risk_reward_ratio=Decimal("2.0"),
                            reason=(
                                f"Fast EMA(9) crossed above Slow EMA(21) "
                                f"(${current_ema9:,.2f} > ${current_ema21:,.2f})."
                            ),
                            bar_time=current_time,
                            quantity=_get_qty(sl),
                        )
                    )
                    self._emitted_setups.add(key)

            # Bearish Death Cross
            elif prev_ema9 >= prev_ema21 and current_ema9 < current_ema21:
                key = f"EMA_SHORT_{bar_key}"
                if key not in self._emitted_setups:
                    sl = current_close + (current_atr * Decimal("1.5"))
                    tp = current_close - (current_atr * Decimal("3.0"))
                    valid_setups.append(
                        EvaluatedSetup(
                            strategy_name="EMA Dynamic Trend Breakout",
                            symbol=self.symbol,
                            side="SHORT",
                            entry_price=current_close,
                            stop_loss=sl,
                            take_profit=tp,
                            risk_reward_ratio=Decimal("2.0"),
                            reason=(
                                f"Fast EMA(9) crossed below Slow EMA(21) "
                                f"(${current_ema9:,.2f} < ${current_ema21:,.2f})."
                            ),
                            bar_time=current_time,
                            quantity=_get_qty(sl),
                        )
                    )
                    self._emitted_setups.add(key)

        # -------------------------------------------------------------
        # Setup 4: Donchian Multi-Timeframe Channel Breakout
        # -------------------------------------------------------------
        donch_period = min(20, len(closes) - 1)
        if donch_period >= 10:
            donch_res = donchian(highs, lows, period=donch_period)
            prev_donch_upper = donch_res.upper[idx - 1]
            prev_donch_lower = donch_res.lower[idx - 1]

            if (
                prev_donch_upper is not None
                and prev_donch_lower is not None
                and current_ema9 is not None
                and current_ema21 is not None
            ):
                # Bullish Breakout: Close crosses above trailing Donchian high
                if (
                    prev_close <= prev_donch_upper
                    and current_close > prev_donch_upper + (current_atr * Decimal("0.05"))
                    and current_ema9 > current_ema21
                ):
                    key = f"DONCHIAN_LONG_{bar_key}"
                    if key not in self._emitted_setups:
                        sl = current_close - (current_atr * Decimal("2.0"))
                        tp = current_close + (current_atr * Decimal("4.0"))
                        valid_setups.append(
                            EvaluatedSetup(
                                strategy_name="Donchian Trend Breakout",
                                symbol=self.symbol,
                                side="LONG",
                                entry_price=current_close,
                                stop_loss=sl,
                                take_profit=tp,
                                risk_reward_ratio=Decimal("2.0"),
                                reason=(
                                    f"Price broke out above {donch_period}-period Donchian Upper "
                                    f"(${current_close:,.2f} > ${prev_donch_upper:,.2f}) with "
                                    "EMA(9) > EMA(21) trend confirmation."
                                ),
                                bar_time=current_time,
                                quantity=_get_qty(sl),
                            )
                        )
                        self._emitted_setups.add(key)

                # Bearish Breakdown: Close crosses below trailing Donchian low
                elif (
                    prev_close >= prev_donch_lower
                    and current_close < prev_donch_lower - (current_atr * Decimal("0.05"))
                    and current_ema9 < current_ema21
                ):
                    key = f"DONCHIAN_SHORT_{bar_key}"
                    if key not in self._emitted_setups:
                        sl = current_close + (current_atr * Decimal("2.0"))
                        tp = current_close - (current_atr * Decimal("4.0"))
                        valid_setups.append(
                            EvaluatedSetup(
                                strategy_name="Donchian Trend Breakout",
                                symbol=self.symbol,
                                side="SHORT",
                                entry_price=current_close,
                                stop_loss=sl,
                                take_profit=tp,
                                risk_reward_ratio=Decimal("2.0"),
                                reason=(
                                    f"Price broke down below {donch_period}-period Donchian Lower "
                                    f"(${current_close:,.2f} < ${prev_donch_lower:,.2f}) with "
                                    "EMA(9) < EMA(21) trend confirmation."
                                ),
                                bar_time=current_time,
                                quantity=_get_qty(sl),
                            )
                        )
                        self._emitted_setups.add(key)

        if self.symbol == "XAUUSD":
            valid_setups = [
                replace(
                    s,
                    entry_price=s.entry_price.quantize(Decimal("0.01")),
                    stop_loss=s.stop_loss.quantize(Decimal("0.01")),
                    take_profit=s.take_profit.quantize(Decimal("0.01")),
                )
                for s in valid_setups
            ]
        if self.timeframe:
            valid_setups = [
                replace(s, strategy_name=f"{s.strategy_name} [{self.timeframe}]")
                for s in valid_setups
            ]
        return valid_setups
