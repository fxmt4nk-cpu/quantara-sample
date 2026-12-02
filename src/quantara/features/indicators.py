"""Technical features in exact decimal arithmetic (TASK-011).

Definitions - every one of them a forward fold, so output[i] uses only
inputs[0..i]:

``sma``
    Simple mean of the trailing ``period`` observations; first valid output at
    index ``period - 1``. A window containing a ``None`` yields ``None`` and
    the indicator recovers once the window has rolled past the gap.

``ema``
    Seeded with the simple mean of the first ``period`` consecutive
    observations, then ``value * alpha + previous * (1 - alpha)`` with
    ``alpha = 2 / (period + 1)``. A ``None`` observation ends the chain:
    seeding restarts on the next observation, so outputs are ``None`` while
    the chain re-warms instead of carrying a value across missing data.

``rsi``
    Wilder's relative strength index. Seed = mean of the first ``period``
    gains and losses, then ``average = (average * (period - 1) + current) /
    period``. A flat run has neither gains nor losses, so the index is
    undefined there and stays ``None`` rather than inventing 50.

``macd``
    ``EMA(fast) - EMA(slow)``; the signal line is an ``EMA(signal)`` of that
    line and the histogram is line minus signal. Requires ``fast < slow``.

``atr``
    Wilder's average true range over ``max(high - low, |high - prev_close|,
    |low - prev_close|)``. The first bar has no previous close, so its true
    range is the bar's own range; a later missing close leaves the true range
    missing and restarts the average.

``bollinger``
    Middle band is the trailing simple mean, ``sd`` is the *population*
    standard deviation over the same window (divided by ``period``, not
    ``period - 1``), and the bands are ``mean +/- k * sd``.

Warm-up positions are ``None`` in every output - never zero, never a
fill. Missing observations stay missing.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from quantara.features.series import (
    Series,
    coerce_series,
    feature_context,
    require_decimal,
    require_period,
)

__all__ = [
    "Alpha15Result",
    "AsianRangeFadeResult",
    "BollingerResult",
    "BrooksBarType",
    "BrooksCycleResult",
    "BrooksMarketCycle",
    "CausalFvgResult",
    "CausalOrderBlockResult",
    "ConnorsRsiPullbackResult",
    "DonchianResult",
    "DualThrustResult",
    "FvgResult",
    "Garch11Result",
    "IntermarketSpreadZScoreResult",
    "KillZoneResult",
    "LeadLagCrossCorrResult",
    "MacdResult",
    "MacroYieldDifferentialResult",
    "MtfConsensusResult",
    "OrnsteinUhlenbeckResult",
    "OrderBlockResult",
    "SessionProfileResult",
    "SweepBreakResult",
    "SweepResult",
    "alpha15_cfd",
    "asian_range_fade",
    "atr",
    "atr_percentile_rank",
    "bollinger",
    "brooks_market_cycle",
    "carry_vol_skew",
    "causal_fvg",
    "causal_order_block",
    "connors_rsi_pullback",
    "donchian",
    "dual_thrust",
    "dxy_yield_differential",
    "economic_calendar_blackout",
    "ema",
    "fvg",
    "garch11_volatility",
    "intermarket_spread_zscore",
    "kill_zone",
    "lead_lag_cross_correlation",
    "liquidity_sweep",
    "macd",
    "mtf_bias",
    "mtf_consensus",
    "order_block",
    "ornstein_uhlenbeck_half_life",
    "rsi",
    "session_spread_volatility",
    "sma",
    "sweep_break",
]


@dataclass(frozen=True, slots=True)
class DualThrustResult:
    """The three aligned series produced by :func:`dual_thrust`."""

    upper_trigger: Series
    lower_trigger: Series
    range_val: Series


@dataclass(frozen=True, slots=True)
class Alpha15Result:
    """Curated 15 non-collinear factors extracted from Qlib Alpha158 for CFD bars."""

    kmid: Series
    klen: Series
    kmid2: Series
    kup: Series
    klow: Series
    roc_5: Series
    roc_10: Series
    roc_20: Series
    garman_klass_vol: Series
    parkinson_vol: Series
    norm_atr: Series
    band_width: Series
    z_score_20: Series
    volume_momentum: Series
    vwap_deviation: Series


@dataclass(frozen=True, slots=True)
class MacdResult:
    """The three aligned series produced by :func:`macd`."""

    macd: Series
    signal: Series
    histogram: Series


@dataclass(frozen=True, slots=True)
class MtfConsensusResult:
    """The multi-timeframe directional consensus series produced by :func:`mtf_consensus`."""

    alignment: Series
    score: Series
    divergence: Series
    trend_strength: Series


@dataclass(frozen=True, slots=True)
class BollingerResult:
    """The four aligned series produced by :func:`bollinger`."""

    middle: Series
    upper: Series
    lower: Series
    stddev: Series


@dataclass(frozen=True, slots=True)
class DonchianResult:
    """The three aligned series produced by :func:`donchian`."""

    upper: Series
    lower: Series
    middle: Series


@dataclass(frozen=True, slots=True)
class FvgResult:
    """Fair Value Gap (FVG) indicator series."""

    is_fvg: Series
    bullish_gap: Series
    bearish_gap: Series
    consequent_encroachment: Series


@dataclass(frozen=True, slots=True)
class KillZoneResult:
    """The two aligned series produced by :func:`kill_zone`."""

    is_kill_zone: Series
    session_id: Series


@dataclass(frozen=True, slots=True)
class OrderBlockResult:
    """The four aligned series produced by :func:`order_block`."""

    is_ob: Series
    ob_high: Series
    ob_low: Series
    mean_threshold: Series


@dataclass(frozen=True, slots=True)
class SweepResult:
    """Liquidity sweep indicator series."""

    sweep_high: Series
    sweep_low: Series
    swing_high: Series
    swing_low: Series


@dataclass(frozen=True, slots=True)
class SweepBreakResult:
    """The aligned series produced by :func:`sweep_break`."""

    long_signal: Series
    short_signal: Series
    itrend: Series
    sweep_sl: Series
    risk: Series


@dataclass(frozen=True, slots=True)
class AsianRangeFadeResult:
    """The aligned series produced by :func:`asian_range_fade` (ARLF)."""

    long_signal: Series
    short_signal: Series
    asian_high: Series
    asian_low: Series
    buy_l1: Series
    buy_l2: Series
    sell_l1: Series
    sell_l2: Series
    asian_mid: Series = ()


@dataclass(frozen=True, slots=True)
class FibonacciOteResult:
    """The aligned series produced by :func:`fibonacci_ote` (SMC OTE)."""

    swing_high: Series
    swing_low: Series
    ote_618: Series
    ote_705: Series
    ote_786: Series
    in_bullish_ote: Series
    in_bearish_ote: Series


def sma(values: Sequence[Decimal | None], *, period: int) -> Series:
    """Trailing simple mean; ``None`` during warm-up or over a gapped window."""
    data = coerce_series(values)
    window_length = require_period(period)
    output: list[Decimal | None] = [None] * len(data)
    with feature_context():
        window: list[Decimal | None] = []
        total = Decimal(0)
        missing = 0
        for index, value in enumerate(data):
            window.append(value)
            if value is None:
                missing += 1
            else:
                total += value
            if len(window) > window_length:
                dropped = window.pop(0)
                if dropped is None:
                    missing -= 1
                else:
                    total -= dropped
            if len(window) == window_length and missing == 0:
                output[index] = total / Decimal(window_length)
    return tuple(output)


def ema(values: Sequence[Decimal | None], *, period: int) -> Series:
    """Exponentially weighted mean; the chain restarts after a gap."""
    data = coerce_series(values)
    window_length = require_period(period)
    output: list[Decimal | None] = [None] * len(data)
    with feature_context():
        alpha = Decimal(2) / Decimal(window_length + 1)
        weight = Decimal(1) - alpha
        seed: list[Decimal] = []
        previous: Decimal | None = None
        for index, value in enumerate(data):
            if value is None:
                seed.clear()
                previous = None
                continue
            if previous is None:
                seed.append(value)
                if len(seed) == window_length:
                    previous = sum(seed, Decimal(0)) / Decimal(window_length)
                    output[index] = previous
                    seed.clear()
                continue
            current = value * alpha + previous * weight
            output[index] = current
            previous = current
    return tuple(output)


def _rsi_value(average_gain: Decimal, average_loss: Decimal) -> Decimal | None:
    """RSI from smoothed gains and losses; ``None`` when nothing moved."""
    total = average_gain + average_loss
    if total == 0:
        return None
    if average_loss == 0:
        return Decimal(100)
    if average_gain == 0:
        return Decimal(0)
    return Decimal(100) * average_gain / total


def rsi(values: Sequence[Decimal | None], *, period: int) -> Series:
    """Wilder's relative strength index; ``None`` while undefined."""
    data = coerce_series(values)
    window_length = require_period(period)
    output: list[Decimal | None] = [None] * len(data)
    with feature_context():
        divisor = Decimal(window_length)
        smoothing = Decimal(window_length - 1)
        seed_gains: list[Decimal] = []
        seed_losses: list[Decimal] = []
        average_gain: Decimal | None = None
        average_loss: Decimal | None = None
        previous: Decimal | None = None
        for index, value in enumerate(data):
            if value is None:
                seed_gains.clear()
                seed_losses.clear()
                average_gain = None
                average_loss = None
                previous = None
                continue
            if previous is None:
                previous = value
                continue
            change = value - previous
            previous = value
            gain = change if change > 0 else Decimal(0)
            loss = -change if change < 0 else Decimal(0)
            if average_gain is None or average_loss is None:
                seed_gains.append(gain)
                seed_losses.append(loss)
                if len(seed_gains) == window_length:
                    average_gain = sum(seed_gains, Decimal(0)) / divisor
                    average_loss = sum(seed_losses, Decimal(0)) / divisor
                    seed_gains.clear()
                    seed_losses.clear()
                    output[index] = _rsi_value(average_gain, average_loss)
                continue
            average_gain = (average_gain * smoothing + gain) / divisor
            average_loss = (average_loss * smoothing + loss) / divisor
            output[index] = _rsi_value(average_gain, average_loss)
    return tuple(output)


def _true_ranges(high: Series, low: Series, close: Series) -> list[Decimal | None]:
    ranges: list[Decimal | None] = []
    for index in range(len(high)):
        bar_high, bar_low, bar_close = high[index], low[index], close[index]
        if bar_high is None or bar_low is None or bar_close is None:
            ranges.append(None)
            continue
        if index == 0:
            ranges.append(bar_high - bar_low)
            continue
        previous_close = close[index - 1]
        if previous_close is None:
            ranges.append(None)
            continue
        ranges.append(
            max(bar_high - bar_low, abs(bar_high - previous_close), abs(bar_low - previous_close))
        )
    return ranges


def atr(
    highs: Sequence[Decimal | None],
    lows: Sequence[Decimal | None],
    closes: Sequence[Decimal | None],
    *,
    period: int,
) -> Series:
    """Wilder's average true range; ``None`` during warm-up or after a gap."""
    high = coerce_series(highs, field="highs")
    low = coerce_series(lows, field="lows")
    close = coerce_series(closes, field="closes")
    if not (len(high) == len(low) == len(close)):
        raise ValueError(
            f"atr requires inputs of the same length, got {len(high)} highs, "
            f"{len(low)} lows, {len(close)} closes"
        )
    window_length = require_period(period)
    output: list[Decimal | None] = [None] * len(high)
    with feature_context():
        ranges = _true_ranges(high, low, close)
        divisor = Decimal(window_length)
        smoothing = Decimal(window_length - 1)
        seed: list[Decimal] = []
        average: Decimal | None = None
        for index, true_range in enumerate(ranges):
            if true_range is None:
                seed.clear()
                average = None
                continue
            if average is None:
                seed.append(true_range)
                if len(seed) == window_length:
                    average = sum(seed, Decimal(0)) / divisor
                    output[index] = average
                    seed.clear()
                continue
            average = (average * smoothing + true_range) / divisor
            output[index] = average
    return tuple(output)


def atr_percentile_rank(
    highs: Sequence[Decimal | None],
    lows: Sequence[Decimal | None],
    closes: Sequence[Decimal | None],
    *,
    period: int = 14,
    window: int = 100,
) -> Series:
    """Rolling percentile rank (0 to 100) of Wilder's ATR over a rolling lookback window.

    Causal closed-bar invariant (ADR-14):
    For each bar t, only ATR values in [t - window + 1, t] are evaluated.
    Returns None during warm-up (fewer than period + window - 1 valid bars).
    Output is pure Decimal in range [0, 100].
    """
    atr_vals = atr(highs, lows, closes, period=period)
    win_len = require_period(window)
    output: list[Decimal | None] = [None] * len(atr_vals)

    with feature_context():
        valid_buffer: list[Decimal] = []
        for idx, val in enumerate(atr_vals):
            if val is None:
                valid_buffer.clear()
                output[idx] = None
                continue
            valid_buffer.append(val)
            if len(valid_buffer) > win_len:
                valid_buffer.pop(0)
            if len(valid_buffer) < win_len:
                output[idx] = None
                continue
            # Rank current value against rolling window (percentile in [0, 100])
            count_le = sum(1 for x in valid_buffer if x <= val)
            rank = (Decimal(count_le) * Decimal("100.0")) / Decimal(win_len)
            output[idx] = rank
    return tuple(output)


def bollinger(
    values: Sequence[Decimal | None],
    *,
    period: int,
    k: Decimal | int = Decimal("2"),
) -> BollingerResult:
    """Bands at ``mean +/- k * population sd`` over the trailing window."""
    data = coerce_series(values)
    window_length = require_period(period)
    band = require_decimal(k, field="k")
    size = len(data)
    middle: list[Decimal | None] = [None] * size
    upper: list[Decimal | None] = [None] * size
    lower: list[Decimal | None] = [None] * size
    spread: list[Decimal | None] = [None] * size
    with feature_context():
        divisor = Decimal(window_length)
        for index in range(window_length - 1, size):
            window = [
                observation
                for observation in data[index - window_length + 1 : index + 1]
                if observation is not None
            ]
            if len(window) != window_length:
                continue
            mean = sum(window, Decimal(0)) / divisor
            squared = Decimal(0)
            for observation in window:
                distance = observation - mean
                squared += distance * distance
            deviation = (squared / divisor).sqrt()
            middle[index] = mean
            spread[index] = deviation
            upper[index] = mean + band * deviation
            lower[index] = mean - band * deviation
    return BollingerResult(
        middle=tuple(middle),
        upper=tuple(upper),
        lower=tuple(lower),
        stddev=tuple(spread),
    )


def macd(values: Sequence[Decimal | None], *, fast: int, slow: int, signal: int) -> MacdResult:
    """MACD line, signal line and histogram as three aligned series."""
    data = coerce_series(values)
    fast_length = require_period(fast, name="fast")
    slow_length = require_period(slow, name="slow")
    signal_length = require_period(signal, name="signal")
    if fast_length >= slow_length:
        raise ValueError(
            f"fast period must be shorter than the slow period, got {fast_length} >= {slow_length}"
        )
    fast_line = ema(data, period=fast_length)
    slow_line = ema(data, period=slow_length)
    with feature_context():
        line = [
            fast_value - slow_value if fast_value is not None and slow_value is not None else None
            for fast_value, slow_value in zip(fast_line, slow_line, strict=True)
        ]
        signal_line = ema(line, period=signal_length)
        histogram = [
            value - line_value if value is not None and line_value is not None else None
            for value, line_value in zip(line, signal_line, strict=True)
        ]
    return MacdResult(macd=tuple(line), signal=signal_line, histogram=tuple(histogram))


def donchian(
    highs: Sequence[Decimal | None],
    lows: Sequence[Decimal | None],
    *,
    period: int,
) -> DonchianResult:
    """Donchian channels: highest high, lowest low, and midline over trailing window."""
    high_data = coerce_series(highs)
    low_data = coerce_series(lows)
    if len(high_data) != len(low_data):
        raise ValueError(
            f"high and low series must have identical length, "
            f"got {len(high_data)} != {len(low_data)}"
        )
    window_length = require_period(period)
    size = len(high_data)
    upper: list[Decimal | None] = [None] * size
    lower: list[Decimal | None] = [None] * size
    middle: list[Decimal | None] = [None] * size
    with feature_context():
        divisor = Decimal("2")
        for index in range(window_length - 1, size):
            h_win = [h for h in high_data[index - window_length + 1 : index + 1] if h is not None]
            l_win = [
                low for low in low_data[index - window_length + 1 : index + 1] if low is not None
            ]
            if len(h_win) != window_length or len(l_win) != window_length:
                continue
            max_h = max(h_win)
            min_l = min(l_win)
            upper[index] = max_h
            lower[index] = min_l
            middle[index] = (max_h + min_l) / divisor
    return DonchianResult(
        upper=tuple(upper),
        lower=tuple(lower),
        middle=tuple(middle),
    )


def fvg(
    highs: Sequence[Decimal | None],
    lows: Sequence[Decimal | None],
    *,
    min_gap_pts: Decimal | int | str = Decimal("0"),
) -> FvgResult:
    """Fair Value Gap (FVG) 3-bar imbalance detector.

    Bullish FVG: Low[t] > High[t-2]. Gap = High[t-2] to Low[t].
    Bearish FVG: High[t] < Low[t-2]. Gap = High[t] to Low[t-2].
    Consequent Encroachment (CE) = 50% midpoint of the gap.
    """
    high_data = coerce_series(highs)
    low_data = coerce_series(lows)
    if len(high_data) != len(low_data):
        raise ValueError(
            f"high and low series must have identical length, "
            f"got {len(high_data)} != {len(low_data)}"
        )
    threshold = require_decimal(min_gap_pts, field="min_gap_pts")
    size = len(high_data)
    is_fvg: list[Decimal | None] = [Decimal("0")] * size
    bullish_gap: list[Decimal | None] = [None] * size
    bearish_gap: list[Decimal | None] = [None] * size
    ce: list[Decimal | None] = [None] * size

    with feature_context():
        divisor = Decimal("2")
        for i in range(2, size):
            h_prev2 = high_data[i - 2]
            l_curr = low_data[i]
            l_prev2 = low_data[i - 2]
            h_curr = high_data[i]

            if h_prev2 is None or l_curr is None or l_prev2 is None or h_curr is None:
                continue

            # Bullish FVG
            if l_curr > h_prev2 and (l_curr - h_prev2) >= threshold:
                is_fvg[i] = Decimal("1")
                bullish_gap[i] = l_curr
                ce[i] = (l_curr + h_prev2) / divisor
            # Bearish FVG
            elif h_curr < l_prev2 and (l_prev2 - h_curr) >= threshold:
                is_fvg[i] = Decimal("-1")
                bearish_gap[i] = h_curr
                ce[i] = (h_curr + l_prev2) / divisor

    return FvgResult(
        is_fvg=tuple(is_fvg),
        bullish_gap=tuple(bullish_gap),
        bearish_gap=tuple(bearish_gap),
        consequent_encroachment=tuple(ce),
    )


def liquidity_sweep(
    highs: Sequence[Decimal | None],
    lows: Sequence[Decimal | None],
    closes: Sequence[Decimal | None],
    *,
    lookback: int = 20,
    hold_bars: int = 5,
) -> SweepResult:
    """Liquidity sweep / stop run detector over trailing lookback window.

    Bearish sweep (BSL raid): High[t] > max(High[t-lookback:t])
    but Close[t] <= max(High[t-lookback:t]).
    Bullish sweep (SSL raid): Low[t] < min(Low[t-lookback:t])
    but Close[t] >= min(Low[t-lookback:t]).
    Signals remain active for `hold_bars` to allow displacement and FVG formation.
    """
    high_data = coerce_series(highs)
    low_data = coerce_series(lows)
    close_data = coerce_series(closes)
    if not (len(high_data) == len(low_data) == len(close_data)):
        raise ValueError("high, low, and close series must have identical length")
    window = require_period(lookback, name="lookback")
    decay = require_period(hold_bars, name="hold_bars")
    size = len(high_data)
    sweep_high: list[Decimal | None] = [Decimal("0")] * size
    sweep_low: list[Decimal | None] = [Decimal("0")] * size
    swing_high: list[Decimal | None] = [None] * size
    swing_low: list[Decimal | None] = [None] * size

    with feature_context():
        last_sweep_h = -999999
        last_sweep_l = -999999
        for i in range(window, size):
            h_window = [h for h in high_data[i - window : i] if h is not None]
            l_window = [low_val for low_val in low_data[i - window : i] if low_val is not None]
            c_curr = close_data[i]
            h_curr = high_data[i]
            l_curr = low_data[i]

            if not h_window or not l_window or c_curr is None or h_curr is None or l_curr is None:
                continue

            prior_max_h = max(h_window)
            prior_min_l = min(l_window)
            swing_high[i] = prior_max_h
            swing_low[i] = prior_min_l

            # Bullish sweep (Sell-side liquidity raided then closed back inside)
            if l_curr < prior_min_l and c_curr >= prior_min_l:
                last_sweep_l = i

            # Bearish sweep (Buy-side liquidity raided then closed back inside)
            if h_curr > prior_max_h and c_curr <= prior_max_h:
                last_sweep_h = i

            if 0 <= i - last_sweep_l < decay:
                # Invalidation check: candle closing beyond sweep extreme invalidates setup
                if i > last_sweep_l:
                    sweep_l_cand = low_data[last_sweep_l]
                    if sweep_l_cand is not None and c_curr < sweep_l_cand:
                        last_sweep_l = -999999
                if last_sweep_l != -999999:
                    sweep_low[i] = Decimal("1")

            if 0 <= i - last_sweep_h < decay:
                # Invalidation check: candle closing beyond sweep extreme invalidates setup
                if i > last_sweep_h:
                    sweep_h_cand = high_data[last_sweep_h]
                    if sweep_h_cand is not None and c_curr > sweep_h_cand:
                        last_sweep_h = -999999
                if last_sweep_h != -999999:
                    sweep_high[i] = Decimal("1")

    return SweepResult(
        sweep_high=tuple(sweep_high),
        sweep_low=tuple(sweep_low),
        swing_high=tuple(swing_high),
        swing_low=tuple(swing_low),
    )


def order_block(
    opens: Sequence[Decimal | None],
    highs: Sequence[Decimal | None],
    lows: Sequence[Decimal | None],
    closes: Sequence[Decimal | None],
    *,
    displacement_mult: Decimal | int | str = Decimal("1.5"),
    hold_bars: int = 10,
) -> OrderBlockResult:
    """Institutional Order Block (OB) indicator.

    Bullish OB: Last down candle (Close < Open) immediately followed by an aggressive
    bullish displacement bar where (Close - Open) >= displacement_mult * avg_range and
    Close exceeds the down candle's high.
    Bearish OB: Last up candle (Close > Open) immediately followed by an aggressive
    bearish displacement bar where (Open - Close) >= displacement_mult * avg_range and
    Close drops below the up candle's low.
    Active OB boundaries and Mean Threshold (50% midpoint) persist for `hold_bars`.
    """
    open_data = coerce_series(opens)
    high_data = coerce_series(highs)
    low_data = coerce_series(lows)
    close_data = coerce_series(closes)
    if not (len(open_data) == len(high_data) == len(low_data) == len(close_data)):
        raise ValueError("open, high, low, and close series must have identical length")

    factor = require_decimal(displacement_mult, field="displacement_mult")
    decay = require_period(hold_bars, name="hold_bars")
    size = len(high_data)

    is_ob: list[Decimal | None] = [Decimal("0")] * size
    ob_high: list[Decimal | None] = [None] * size
    ob_low: list[Decimal | None] = [None] * size
    mean_threshold: list[Decimal | None] = [None] * size

    with feature_context():
        divisor = Decimal("2")
        last_ob_idx = -999999
        active_ob_type = Decimal("0")
        active_ob_h: Decimal | None = None
        active_ob_l: Decimal | None = None
        active_ob_mt: Decimal | None = None

        for i in range(1, size):
            o_prev, h_prev, l_prev, c_prev = (
                open_data[i - 1],
                high_data[i - 1],
                low_data[i - 1],
                close_data[i - 1],
            )
            o_curr, h_curr, l_curr, c_curr = (
                open_data[i],
                high_data[i],
                low_data[i],
                close_data[i],
            )

            if (
                o_prev is None
                or h_prev is None
                or l_prev is None
                or c_prev is None
                or o_curr is None
                or h_curr is None
                or l_curr is None
                or c_curr is None
            ):
                continue

            # Calculate trailing average range over prior up to 10 bars
            w_start = max(0, i - 10)
            ranges = [
                h - low_v
                for h, low_v in zip(high_data[w_start:i], low_data[w_start:i], strict=True)
                if h is not None and low_v is not None
            ]
            avg_range = (sum(ranges) / Decimal(len(ranges))) if ranges else Decimal("1")
            min_disp = factor * avg_range

            # Bullish Order Block: Candle i-1 is down, Candle i is massive bullish displacement
            if c_prev < o_prev and (c_curr - o_curr) >= min_disp and c_curr > h_prev:
                last_ob_idx = i
                active_ob_type = Decimal("1")
                active_ob_h = h_prev
                active_ob_l = l_prev
                active_ob_mt = (h_prev + l_prev) / divisor

            # Bearish Order Block: Candle i-1 is up, Candle i is massive bearish displacement
            elif c_prev > o_prev and (o_curr - c_curr) >= min_disp and c_curr < l_prev:
                last_ob_idx = i
                active_ob_type = Decimal("-1")
                active_ob_h = h_prev
                active_ob_l = l_prev
                active_ob_mt = (h_prev + l_prev) / divisor

            if 0 <= i - last_ob_idx < decay:
                is_ob[i] = active_ob_type
                ob_high[i] = active_ob_h
                ob_low[i] = active_ob_l
                mean_threshold[i] = active_ob_mt

    return OrderBlockResult(
        is_ob=tuple(is_ob),
        ob_high=tuple(ob_high),
        ob_low=tuple(ob_low),
        mean_threshold=tuple(mean_threshold),
    )


def kill_zone(
    timestamps: Sequence[Decimal | int | None],
    *,
    session: str = "all",
) -> KillZoneResult:
    """Institutional ICT Kill Zone indicator based on UTC session hours.

    Session windows (UTC):
    - London Open Kill Zone (LOKZ): 07:00 to 10:00 UTC (session_id = 1)
    - New York AM Kill Zone (NYKZ): 12:00 to 15:00 UTC (session_id = 2)
    - Silver Bullet Window (SBW): 14:00 to 16:00 UTC (session_id = 3)
    - Asian Kill Zone (AKZ): 00:00 to 04:00 UTC (session_id = 4)
    - 'all' or 'any': active if in London, NY AM, or Silver Bullet.
    """
    ts_dec: list[Decimal | None] = [
        Decimal(str(t)) if isinstance(t, int) else t for t in timestamps
    ]
    ts_data = coerce_series(ts_dec)
    size = len(ts_data)
    is_kz: list[Decimal | None] = [Decimal("0")] * size
    sess_id: list[Decimal | None] = [Decimal("0")] * size

    with feature_context():
        for i, ts in enumerate(ts_data):
            if ts is None:
                is_kz[i] = None
                sess_id[i] = None
                continue

            # Support nanoseconds (> 1e16), microseconds (> 1e13), milliseconds (> 1e10), or seconds
            ts_int = int(ts)
            if ts_int > 10_000_000_000_000_000:
                sec = ts_int / 1_000_000_000
            elif ts_int > 10_000_000_000_000:
                sec = ts_int / 1_000_000
            elif ts_int > 10_000_000_000:
                sec = ts_int / 1_000
            else:
                sec = ts_int

            dt = datetime.fromtimestamp(sec, tz=UTC)
            hour = dt.hour

            # Check individual sessions
            is_london = 7 <= hour < 10
            is_ny = 12 <= hour < 15
            is_sb = 14 <= hour < 16
            is_asia = 0 <= hour < 4

            s_code = Decimal("0")
            active = False

            if is_london:
                s_code = Decimal("1")
                if session in ("all", "any", "london"):
                    active = True
            elif is_ny:
                s_code = Decimal("2")
                if session in ("all", "any", "ny"):
                    active = True
            elif is_sb:
                s_code = Decimal("3")
                if session in ("all", "any", "silver_bullet"):
                    active = True
            elif is_asia:
                s_code = Decimal("4")
                if session == "asia":
                    active = True

            sess_id[i] = s_code
            is_kz[i] = Decimal("1") if active else Decimal("0")

    return KillZoneResult(
        is_kill_zone=tuple(is_kz),
        session_id=tuple(sess_id),
    )


def mtf_bias(
    values: Sequence[Decimal | None],
    *,
    fast_period: int = 10,
    slow_period: int = 30,
    multiplier: int | Decimal = 12,
) -> Series:
    """Multi-timeframe trend bias (+1 bullish, -1 bearish) using scaled EMA proxy.

    Computes moving average over `fast_period * multiplier` and `slow_period * multiplier`
    to represent higher-timeframe trend alignment without lookahead bias.
    """
    data = coerce_series(values)
    mult_int = int(multiplier)
    fast_len = require_period(fast_period, name="fast_period") * require_period(
        mult_int, name="multiplier"
    )
    slow_len = require_period(slow_period, name="slow_period") * require_period(
        mult_int, name="multiplier"
    )
    if fast_len >= slow_len:
        raise ValueError("fast_period * multiplier must be less than slow_period * multiplier")

    fast_series = ema(data, period=fast_len)
    slow_series = ema(data, period=slow_len)
    output: list[Decimal | None] = [Decimal("0")] * len(data)

    with feature_context():
        for i in range(len(data)):
            f_val = fast_series[i]
            s_val = slow_series[i]
            if f_val is None or s_val is None:
                output[i] = Decimal("0")
            elif f_val > s_val:
                output[i] = Decimal("1")
            elif f_val < s_val:
                output[i] = Decimal("-1")
            else:
                output[i] = Decimal("0")

    return tuple(output)


def mtf_consensus(
    values: Sequence[Decimal | None],
    *,
    fast_period: int = 8,
    slow_period: int = 21,
    m1_mult: int = 1,
    m2_mult: int = 4,
    m3_mult: int = 16,
    m4_mult: int = 64,
    min_consensus: int = 3,
) -> MtfConsensusResult:
    """Hierarchical multi-timeframe directional consensus (-4 to +4) and trend alignment.

    Evaluates trend alignment across 4 hierarchical time horizons:
    - Tier 1: Execution timeframe (m1_mult, e.g. 15m)
    - Tier 2: Refinement timeframe (m2_mult, e.g. 1H)
    - Tier 3: Swing timeframe (m3_mult, e.g. 4H)
    - Tier 4: Macro timeframe (m4_mult, e.g. 1D)

    Consensus metrics:
    - score: Sum of biases across all 4 tiers (-4 to +4).
    - divergence: 1 if Tier 1 opposes Tier 4 (lower-TF counter-trend trap), else 0.
    - alignment: +1 (Strong Bullish: score >= min_consensus and divergence == 0)
                 -1 (Strong Bearish: score <= -min_consensus and divergence == 0)
                  0 (Chop / Divergent / Conflict)
    - trend_strength: Percentage consensus alignment strength (abs(score) / 4 * 100).
    """
    f_p = require_period(fast_period, name="fast_period")
    s_p = require_period(slow_period, name="slow_period")
    if f_p >= s_p:
        raise ValueError("fast_period must be strictly less than slow_period")

    m1 = require_period(m1_mult, name="m1_mult")
    m2 = require_period(m2_mult, name="m2_mult")
    m3 = require_period(m3_mult, name="m3_mult")
    m4 = require_period(m4_mult, name="m4_mult")
    if not (m1 <= m2 <= m3 <= m4):
        raise ValueError(
            "Tier multipliers must be monotonically non-decreasing: m1 <= m2 <= m3 <= m4"
        )

    min_con = int(min_consensus)
    if min_con < 1 or min_con > 4:
        raise ValueError("min_consensus must be between 1 and 4")

    data = coerce_series(values)
    size = len(data)
    if size == 0:
        return MtfConsensusResult(
            alignment=(),
            score=(),
            divergence=(),
            trend_strength=(),
        )

    tiers = [m1, m2, m3, m4]
    fast_emas = [ema(data, period=f_p * m) for m in tiers]
    slow_emas = [ema(data, period=s_p * m) for m in tiers]

    alignment_out: list[Decimal | None] = [Decimal("0")] * size
    score_out: list[Decimal | None] = [Decimal("0")] * size
    divergence_out: list[Decimal | None] = [Decimal("0")] * size
    strength_out: list[Decimal | None] = [Decimal("0")] * size

    min_con_dec = Decimal(str(min_con))
    neg_min_con_dec = -min_con_dec
    four_dec = Decimal("4")
    hundred_dec = Decimal("100")

    with feature_context():
        for i in range(size):
            tier_biases: list[int] = []
            valid = True
            for k in range(4):
                f_val = fast_emas[k][i]
                s_val = slow_emas[k][i]
                if f_val is None or s_val is None:
                    valid = False
                    break
                if f_val > s_val:
                    tier_biases.append(1)
                elif f_val < s_val:
                    tier_biases.append(-1)
                else:
                    tier_biases.append(0)

            if not valid:
                continue

            total_score = sum(tier_biases)
            score_dec = Decimal(str(total_score))
            score_out[i] = score_dec

            # Divergence between execution tier (0) and macro tier (3)
            base_bias = tier_biases[0]
            macro_bias = tier_biases[3]
            is_divergent = (base_bias > 0 and macro_bias < 0) or (
                base_bias < 0 and macro_bias > 0
            )
            divergence_out[i] = Decimal("1") if is_divergent else Decimal("0")

            # Strength: abs(score) / 4 * 100
            strength_out[i] = (abs(score_dec) / four_dec) * hundred_dec

            # Alignment determination
            if score_dec >= min_con_dec and not is_divergent:
                alignment_out[i] = Decimal("1")
            elif score_dec <= neg_min_con_dec and not is_divergent:
                alignment_out[i] = Decimal("-1")
            else:
                alignment_out[i] = Decimal("0")

    return MtfConsensusResult(
        alignment=tuple(alignment_out),
        score=tuple(score_out),
        divergence=tuple(divergence_out),
        trend_strength=tuple(strength_out),
    )


def carry_vol_skew(
    values: Sequence[Decimal | None],
    *,
    short_period: int = 14,
    long_period: int = 60,
) -> Series:
    """Carry Crash Volatility Skew ratio from 'Good Carry, Bad Carry' (Phase 8 adaptation).

    Computes short-term realized volatility divided by long-term realized volatility.
    Ratio > 1.5 indicates a volatility shock / crash risk regime ('Bad Carry').
    Ratio <= 1.0 indicates stable, low-volatility carry accumulation ('Good Carry').
    """
    data = coerce_series(values)
    s_len = require_period(short_period, name="short_period")
    l_len = require_period(long_period, name="long_period")
    if s_len >= l_len:
        raise ValueError("short_period must be less than long_period")

    size = len(data)
    output: list[Decimal | None] = [None] * size
    if size < l_len:
        return tuple(output)

    with feature_context():
        # Compute bar-to-bar fractional returns
        returns: list[Decimal | None] = [None] * size
        for i in range(1, size):
            p0 = data[i - 1]
            p1 = data[i]
            if p0 is not None and p1 is not None and p0 > Decimal("0"):
                returns[i] = (p1 - p0) / p0

        for i in range(l_len, size):
            s_window = [r for r in returns[i - s_len + 1 : i + 1] if r is not None]
            l_window = [r for r in returns[i - l_len + 1 : i + 1] if r is not None]

            if len(s_window) < s_len or len(l_window) < l_len:
                continue

            mean_s = sum(s_window, Decimal("0")) / Decimal(len(s_window))
            var_s = sum(((r - mean_s) ** 2 for r in s_window), Decimal("0")) / Decimal(
                len(s_window) - 1
            )
            std_s = Decimal(str(float(var_s) ** 0.5))

            mean_l = sum(l_window, Decimal("0")) / Decimal(len(l_window))
            var_l = sum(((r - mean_l) ** 2 for r in l_window), Decimal("0")) / Decimal(
                len(l_window) - 1
            )
            std_l = Decimal(str(float(var_l) ** 0.5))

            if std_l > Decimal("0.0000001"):
                skew_ratio = (std_s / std_l).quantize(Decimal("0.01"))
            else:
                skew_ratio = Decimal("1.00")

            output[i] = skew_ratio

    return tuple(output)


def dual_thrust(
    opens: Sequence[Decimal | None],
    highs: Sequence[Decimal | None],
    lows: Sequence[Decimal | None],
    closes: Sequence[Decimal | None],
    *,
    lookback: int = 20,
    k1: Decimal | int = Decimal("0.5"),
    k2: Decimal | int = Decimal("0.5"),
) -> DualThrustResult:
    """Michael Chalek's Dual Thrust breakout system from QuantConnect LEAN.

    Range = max(HH - LC, HC - LL) over trailing lookback bars.
    Upper Trigger = Open + k1 * Range
    Lower Trigger = Open - k2 * Range
    """
    open_data = coerce_series(opens)
    high_data = coerce_series(highs)
    low_data = coerce_series(lows)
    close_data = coerce_series(closes)

    if not (len(open_data) == len(high_data) == len(low_data) == len(close_data)):
        raise ValueError("open, high, low, close series must have identical length")

    window = require_period(lookback, name="lookback")
    mult_k1 = require_decimal(k1, field="k1")
    mult_k2 = require_decimal(k2, field="k2")

    size = len(close_data)
    upper: list[Decimal | None] = [None] * size
    lower: list[Decimal | None] = [None] * size
    rng: list[Decimal | None] = [None] * size

    with feature_context():
        for i in range(window, size):
            h_win = [h for h in high_data[i - window : i] if h is not None]
            l_win = [low_val for low_val in low_data[i - window : i] if low_val is not None]
            c_win = [c for c in close_data[i - window : i] if c is not None]

            if len(h_win) < window or len(l_win) < window or len(c_win) < window:
                continue

            hh = max(h_win)
            hc = max(c_win)
            ll = min(l_win)
            lc = min(c_win)

            curr_open = open_data[i]
            if curr_open is None:
                continue

            r = max(hh - lc, hc - ll)
            rng[i] = r
            upper[i] = curr_open + (mult_k1 * r)
            lower[i] = curr_open - (mult_k2 * r)

    return DualThrustResult(
        upper_trigger=tuple(upper),
        lower_trigger=tuple(lower),
        range_val=tuple(rng),
    )


def alpha15_cfd(
    opens: Sequence[Decimal | None],
    highs: Sequence[Decimal | None],
    lows: Sequence[Decimal | None],
    closes: Sequence[Decimal | None],
    volumes: Sequence[Decimal | None],
    *,
    period: int = 20,
) -> Alpha15Result:
    """Curated 15 non-collinear factors extracted from Qlib Alpha158 for CFD bars."""
    open_data = coerce_series(opens)
    high_data = coerce_series(highs)
    low_data = coerce_series(lows)
    close_data = coerce_series(closes)
    vol_data = coerce_series(volumes)

    if not (len(open_data) == len(high_data) == len(low_data) == len(close_data) == len(vol_data)):
        raise ValueError("open, high, low, close, volume series must have identical length")

    win = require_period(period, name="period")
    size = len(close_data)

    kmid: list[Decimal | None] = [None] * size
    klen: list[Decimal | None] = [None] * size
    kmid2: list[Decimal | None] = [None] * size
    kup: list[Decimal | None] = [None] * size
    klow: list[Decimal | None] = [None] * size
    roc_5: list[Decimal | None] = [None] * size
    roc_10: list[Decimal | None] = [None] * size
    roc_20: list[Decimal | None] = [None] * size
    gk_vol: list[Decimal | None] = [None] * size
    park_vol: list[Decimal | None] = [None] * size
    norm_atr: list[Decimal | None] = [None] * size
    band_width: list[Decimal | None] = [None] * size
    z_score: list[Decimal | None] = [None] * size
    vol_mom: list[Decimal | None] = [None] * size
    vwap_dev: list[Decimal | None] = [None] * size

    boll = bollinger(close_data, period=win, k=Decimal("2.0"))
    atr_vals = atr(high_data, low_data, close_data, period=win)

    ln2 = math.log(2.0)
    gk_const = 2.0 * ln2 - 1.0

    with feature_context():
        for i in range(size):
            o = open_data[i]
            h = high_data[i]
            low_val = low_data[i]
            c = close_data[i]
            v = vol_data[i]

            if (
                o is not None
                and h is not None
                and low_val is not None
                and c is not None
                and o > Decimal("0")
            ):
                kmid[i] = (c - o) / o
                klen[i] = (h - low_val) / o
                span = h - low_val
                kmid2[i] = (c - o) / span if span > Decimal("0") else Decimal("0")
                kup[i] = (h - max(o, c)) / o
                klow[i] = (min(o, c) - low_val) / o

            if i >= 5 and c is not None:
                c_prev5 = close_data[i - 5]
                if c_prev5 is not None and c_prev5 > Decimal("0"):
                    roc_5[i] = (c / c_prev5) - Decimal("1")

            if i >= 10 and c is not None:
                c_prev10 = close_data[i - 10]
                if c_prev10 is not None and c_prev10 > Decimal("0"):
                    roc_10[i] = (c / c_prev10) - Decimal("1")

            if i >= 20 and c is not None:
                c_prev20 = close_data[i - 20]
                if c_prev20 is not None and c_prev20 > Decimal("0"):
                    roc_20[i] = (c / c_prev20) - Decimal("1")

            if i >= win - 1:
                gk_terms = []
                park_terms = []
                for j in range(i - win + 1, i + 1):
                    oj = open_data[j]
                    hj = high_data[j]
                    lj = low_data[j]
                    cj = close_data[j]
                    if (
                        oj is not None
                        and hj is not None
                        and lj is not None
                        and cj is not None
                        and oj > Decimal("0")
                        and lj > Decimal("0")
                        and hj >= lj
                    ):
                        hl_log = math.log(max(1.0, float(hj) / float(lj)))
                        co_log = math.log(max(1e-8, float(cj) / float(oj)))
                        gk_terms.append(0.5 * (hl_log**2) - gk_const * (co_log**2))
                        park_terms.append((hl_log**2) / (4.0 * ln2))

                if len(gk_terms) == win:
                    gk_mean = max(0.0, sum(gk_terms) / float(win))
                    gk_vol[i] = Decimal(str(round(math.sqrt(gk_mean), 6)))
                    park_mean = max(0.0, sum(park_terms) / float(win))
                    park_vol[i] = Decimal(str(round(math.sqrt(park_mean), 6)))

                cur_atr = atr_vals[i]
                if cur_atr is not None and c is not None and c > Decimal("0"):
                    norm_atr[i] = cur_atr / c

                b_mid = boll.middle[i]
                b_up = boll.upper[i]
                b_low = boll.lower[i]
                if (
                    b_mid is not None
                    and b_up is not None
                    and b_low is not None
                    and b_mid > Decimal("0")
                ):
                    band_width[i] = (b_up - b_low) / b_mid

                b_sd = boll.stddev[i]
                if c is not None and b_mid is not None and b_sd is not None and b_sd > Decimal("0"):
                    z_score[i] = (c - b_mid) / b_sd

                v_win = [vj for vj in vol_data[i - win + 1 : i + 1] if vj is not None]
                if len(v_win) == win and v is not None:
                    v_mean = sum(v_win, Decimal("0")) / Decimal(win)
                    if v_mean > Decimal("0"):
                        vol_mom[i] = v / v_mean

                pv_sum = Decimal("0")
                tot_v = Decimal("0")
                for j in range(i - win + 1, i + 1):
                    cj = close_data[j]
                    vj = vol_data[j]
                    if cj is not None and vj is not None:
                        pv_sum += cj * vj
                        tot_v += vj
                if tot_v > Decimal("0") and c is not None:
                    rolling_vwap = pv_sum / tot_v
                    if rolling_vwap > Decimal("0"):
                        vwap_dev[i] = (c - rolling_vwap) / rolling_vwap

    return Alpha15Result(
        kmid=tuple(kmid),
        klen=tuple(klen),
        kmid2=tuple(kmid2),
        kup=tuple(kup),
        klow=tuple(klow),
        roc_5=tuple(roc_5),
        roc_10=tuple(roc_10),
        roc_20=tuple(roc_20),
        garman_klass_vol=tuple(gk_vol),
        parkinson_vol=tuple(park_vol),
        norm_atr=tuple(norm_atr),
        band_width=tuple(band_width),
        z_score_20=tuple(z_score),
        volume_momentum=tuple(vol_mom),
        vwap_deviation=tuple(vwap_dev),
    )


def sweep_break(
    opens: Sequence[Decimal | None],
    highs: Sequence[Decimal | None],
    lows: Sequence[Decimal | None],
    closes: Sequence[Decimal | None],
    *,
    int_len: int = 5,
    atr_period: int = 14,
    atr_min_mult: Decimal = Decimal("0.7"),
    body_pct: Decimal = Decimal("0.5"),
    close_pct: Decimal = Decimal("0.3"),
    max_risk_atr: Decimal = Decimal("2.0"),
    use_struct: bool = True,
    bias_before: bool = False,
) -> SweepBreakResult:
    """Sweep & Breakout TP Tracker + Internal Structure (PineScript v6 SBT port).

    Detects:
    1. Internal structure pivot highs/lows over ``int_len`` window.
    2. Previous candle sweep (low < low[1] for long; high > high[1] for short).
    3. Breakout close beyond previous extreme (close > high[1] or close < low[1]).
    4. Candle quality checks: body ratio >= ``body_pct`` and close in top/bottom ``close_pct``.
    5. Volatility checks: previous range >= ``atr_min_mult * ATR`` and SL <= ``max_risk_atr * ATR``.
    """
    open_data = coerce_series(opens, field="opens")
    high_data = coerce_series(highs, field="highs")
    low_data = coerce_series(lows, field="lows")
    close_data = coerce_series(closes, field="closes")
    size = len(open_data)
    if not (size == len(high_data) == len(low_data) == len(close_data)):
        raise ValueError("opens, highs, lows, and closes series must have identical length")

    int_len_val = require_period(int_len, name="int_len")
    atr_period_val = require_period(atr_period, name="atr_period")
    if isinstance(atr_min_mult, (int, str)):
        atr_min_mult = Decimal(str(atr_min_mult))
    if isinstance(body_pct, (int, str)):
        body_pct = Decimal(str(body_pct))
    if isinstance(close_pct, (int, str)):
        close_pct = Decimal(str(close_pct))
    if isinstance(max_risk_atr, (int, str)):
        max_risk_atr = Decimal(str(max_risk_atr))
    if isinstance(use_struct, str):
        use_struct = use_struct.strip().lower() in ("true", "1", "yes")
    elif isinstance(use_struct, (int, Decimal)):
        use_struct = bool(use_struct)
    if isinstance(bias_before, str):
        bias_before = bias_before.strip().lower() in ("true", "1", "yes")
    elif isinstance(bias_before, (int, Decimal)):
        bias_before = bool(bias_before)

    atr_series = atr(high_data, low_data, close_data, period=atr_period_val)

    long_signal: list[Decimal | None] = [Decimal("0")] * size
    short_signal: list[Decimal | None] = [Decimal("0")] * size
    itrend_series: list[Decimal | None] = [Decimal("0")] * size
    sweep_sl: list[Decimal | None] = [None] * size
    risk_series: list[Decimal | None] = [None] * size

    with feature_context():
        itrend = 0
        ih_lvl: Decimal | None = None
        ih_cross = True
        il_lvl: Decimal | None = None
        il_cross = True

        for i in range(size):
            p = i - int_len_val
            if p >= int_len_val:
                cand_h = high_data[p]
                if cand_h is not None:
                    is_ph = True
                    for left_idx in range(p - int_len_val, p):
                        lh = high_data[left_idx]
                        if lh is None or cand_h <= lh:
                            is_ph = False
                            break
                    if is_ph:
                        for right_idx in range(p + 1, p + int_len_val + 1):
                            rh = high_data[right_idx]
                            if rh is None or cand_h < rh:
                                is_ph = False
                                break
                    if is_ph:
                        ih_lvl = cand_h
                        ih_cross = False

                cand_l = low_data[p]
                if cand_l is not None:
                    is_pl = True
                    for left_idx in range(p - int_len_val, p):
                        ll = low_data[left_idx]
                        if ll is None or cand_l >= ll:
                            is_pl = False
                            break
                    if is_pl:
                        for right_idx in range(p + 1, p + int_len_val + 1):
                            rl = low_data[right_idx]
                            if rl is None or cand_l > rl:
                                is_pl = False
                                break
                    if is_pl:
                        il_lvl = cand_l
                        il_cross = False

            c_curr = close_data[i]
            o_curr = open_data[i]
            h_curr = high_data[i]
            l_curr = low_data[i]

            prior_itrend = itrend
            if c_curr is not None:
                if ih_lvl is not None and not ih_cross and c_curr > ih_lvl:
                    itrend = 1
                    ih_cross = True
                elif il_lvl is not None and not il_cross and c_curr < il_lvl:
                    itrend = -1
                    il_cross = True

            itrend_series[i] = Decimal(itrend)
            bias = prior_itrend if bias_before else itrend

            if i < 1 or o_curr is None or h_curr is None or l_curr is None or c_curr is None:
                continue

            h_prev = high_data[i - 1]
            l_prev = low_data[i - 1]
            if h_prev is None or l_prev is None:
                continue

            atr_prev = atr_series[i - 1]
            rng_prev = h_prev - l_prev
            atr_ok = True
            if atr_prev is not None and atr_min_mult > Decimal("0"):
                atr_ok = rng_prev >= atr_min_mult * atr_prev

            rng_curr = h_curr - l_curr
            if rng_curr <= Decimal("0"):
                continue

            body_curr = abs(c_curr - o_curr)
            body_ok = (body_curr / rng_curr) >= body_pct

            buy_q = (
                body_ok
                and c_curr > o_curr
                and ((c_curr - l_curr) / rng_curr) >= (Decimal("1") - close_pct)
            )
            sell_q = (
                body_ok
                and c_curr < o_curr
                and ((h_curr - c_curr) / rng_curr) >= (Decimal("1") - close_pct)
            )

            risk_l = c_curr - l_curr
            risk_s = h_curr - c_curr
            curr_atr = atr_series[i]
            risk_ok_l = True
            risk_ok_s = True
            if curr_atr is not None and max_risk_atr > Decimal("0"):
                risk_ok_l = risk_l <= max_risk_atr * curr_atr
                risk_ok_s = risk_s <= max_risk_atr * curr_atr

            struct_ok_l = not use_struct or bias == 1
            struct_ok_s = not use_struct or bias == -1

            long_setup = (
                l_curr < l_prev
                and c_curr > h_prev
                and buy_q
                and atr_ok
                and risk_ok_l
                and struct_ok_l
            )

            short_setup = (
                h_curr > h_prev
                and c_curr < l_prev
                and sell_q
                and atr_ok
                and risk_ok_s
                and struct_ok_s
            )

            if long_setup:
                long_signal[i] = Decimal("1")
                sweep_sl[i] = l_curr
                risk_series[i] = risk_l
            elif short_setup:
                short_signal[i] = Decimal("1")
                sweep_sl[i] = h_curr
                risk_series[i] = risk_s

    return SweepBreakResult(
        long_signal=tuple(long_signal),
        short_signal=tuple(short_signal),
        itrend=tuple(itrend_series),
        sweep_sl=tuple(sweep_sl),
        risk=tuple(risk_series),
    )


class BrooksMarketCycle(StrEnum):
    """Al Brooks 3-stage market cycle regime."""

    SPIKE = "spike"
    CHANNEL = "channel"
    RANGE = "range"


class BrooksBarType(StrEnum):
    """Al Brooks candlestick morphology classification."""

    TREND_BULL = "trend_bull"
    TREND_BEAR = "trend_bear"
    DOJI = "doji"
    TRADING_RANGE = "trading_range"


@dataclass(frozen=True, slots=True)
class BrooksCycleResult:
    """Result of Al Brooks Market Cycle and H1/H2 bar counting."""

    cycle: tuple[str, ...]
    bar_type: tuple[str, ...]
    body_ratio: Series
    h_count: Series
    l_count: Series
    is_spike: Series
    is_channel: Series
    is_range: Series


def brooks_market_cycle(
    opens: Sequence[Decimal | None],
    highs: Sequence[Decimal | None],
    lows: Sequence[Decimal | None],
    closes: Sequence[Decimal | None],
    *,
    ema_period: int = 20,
) -> BrooksCycleResult:
    """Al Brooks Market Cycle state machine (Spike -> Channel -> Range) and H1/H2 bar counting."""
    open_data = coerce_series(opens)
    high_data = coerce_series(highs)
    low_data = coerce_series(lows)
    close_data = coerce_series(closes)
    size = len(high_data)
    if not (len(open_data) == len(high_data) == len(low_data) == len(close_data)):
        raise ValueError("open, high, low, close series must have identical length")

    ema_series = ema(close_data, period=ema_period)
    atr_series = atr(high_data, low_data, close_data, period=ema_period)

    cycle_out: list[str] = [BrooksMarketCycle.RANGE.value] * size
    bar_type_out: list[str] = [BrooksBarType.TRADING_RANGE.value] * size
    body_ratio_out: list[Decimal | None] = [None] * size
    h_count_out: list[Decimal | None] = [Decimal("0")] * size
    l_count_out: list[Decimal | None] = [Decimal("0")] * size
    is_spike_out: list[Decimal | None] = [Decimal("0")] * size
    is_channel_out: list[Decimal | None] = [Decimal("0")] * size
    is_range_out: list[Decimal | None] = [Decimal("1")] * size

    current_state = BrooksMarketCycle.RANGE
    trend_dir = 0  # +1 bull, -1 bear
    trend_extreme: Decimal | None = None
    spike_bar_count = 0
    in_pullback = False
    h_count = 0
    l_count = 0

    with feature_context():
        for i in range(size):
            o_c, h_c, l_c, c_c = open_data[i], high_data[i], low_data[i], close_data[i]
            if o_c is None or h_c is None or l_c is None or c_c is None:
                continue

            rng = h_c - l_c
            body = abs(c_c - o_c)
            ratio = (body / rng) if rng > Decimal("0") else Decimal("0")
            body_ratio_out[i] = ratio

            # Candlestick morphology
            if ratio >= Decimal("0.45"):
                b_type = BrooksBarType.TREND_BULL if c_c > o_c else BrooksBarType.TREND_BEAR
            elif ratio < Decimal("0.25"):
                b_type = BrooksBarType.DOJI
            else:
                b_type = BrooksBarType.TRADING_RANGE
            bar_type_out[i] = b_type.value

            curr_ema = ema_series[i]
            curr_atr = atr_series[i]

            prev_h = high_data[i - 1] if i > 0 else None
            prev_l = low_data[i - 1] if i > 0 else None
            prev_b_type = bar_type_out[i - 1] if i > 0 else None

            # 1. State machine transitions
            if current_state == BrooksMarketCycle.RANGE:
                consecutive_bull = (
                    b_type == BrooksBarType.TREND_BULL
                    and prev_b_type == BrooksBarType.TREND_BULL.value
                    and (curr_ema is None or c_c > curr_ema)
                )
                consecutive_bear = (
                    b_type == BrooksBarType.TREND_BEAR
                    and prev_b_type == BrooksBarType.TREND_BEAR.value
                    and (curr_ema is None or c_c < curr_ema)
                )
                outsized_bull = (
                    b_type == BrooksBarType.TREND_BULL
                    and curr_atr is not None
                    and rng >= curr_atr * Decimal("1.5")
                    and (curr_ema is None or c_c > curr_ema)
                )
                outsized_bear = (
                    b_type == BrooksBarType.TREND_BEAR
                    and curr_atr is not None
                    and rng >= curr_atr * Decimal("1.5")
                    and (curr_ema is None or c_c < curr_ema)
                )

                if consecutive_bull or outsized_bull:
                    current_state = BrooksMarketCycle.SPIKE
                    trend_dir = 1
                    trend_extreme = h_c
                    spike_bar_count = 1
                elif consecutive_bear or outsized_bear:
                    current_state = BrooksMarketCycle.SPIKE
                    trend_dir = -1
                    trend_extreme = l_c
                    spike_bar_count = 1

            elif current_state == BrooksMarketCycle.SPIKE:
                spike_bar_count += 1
                if trend_dir == 1:
                    if trend_extreme is None or h_c > trend_extreme:
                        trend_extreme = h_c
                    touched_ema = curr_ema is not None and l_c <= curr_ema
                    stalled = spike_bar_count >= 3 and ratio < Decimal("0.45")
                    if touched_ema or stalled:
                        current_state = BrooksMarketCycle.CHANNEL
                else:
                    if trend_extreme is None or l_c < trend_extreme:
                        trend_extreme = l_c
                    touched_ema = curr_ema is not None and h_c >= curr_ema
                    stalled = spike_bar_count >= 3 and ratio < Decimal("0.45")
                    if touched_ema or stalled:
                        current_state = BrooksMarketCycle.CHANNEL

            elif current_state == BrooksMarketCycle.CHANNEL:
                if trend_dir == 1:
                    if (
                        curr_ema is not None
                        and c_c < curr_ema
                        and b_type == BrooksBarType.TREND_BEAR
                    ):
                        current_state = BrooksMarketCycle.RANGE
                        trend_dir = 0
                        trend_extreme = None
                    elif trend_extreme is None or h_c > trend_extreme:
                        trend_extreme = h_c
                else:
                    if (
                        curr_ema is not None
                        and c_c > curr_ema
                        and b_type == BrooksBarType.TREND_BULL
                    ):
                        current_state = BrooksMarketCycle.RANGE
                        trend_dir = 0
                        trend_extreme = None
                    elif trend_extreme is None or l_c < trend_extreme:
                        trend_extreme = l_c

            # 2. H1/H2 and L1/L2 Pullback Counter
            if curr_ema is not None and c_c > curr_ema:
                if prev_h is not None:
                    if trend_extreme is not None and h_c >= trend_extreme:
                        h_count = 0
                        in_pullback = False
                    elif h_c < prev_h:
                        in_pullback = True
                    elif in_pullback and h_c > prev_h:
                        h_count += 1
                        in_pullback = False
                l_count = 0
            elif curr_ema is not None and c_c < curr_ema:
                if prev_l is not None:
                    if trend_extreme is not None and l_c <= trend_extreme:
                        l_count = 0
                        in_pullback = False
                    elif l_c > prev_l:
                        in_pullback = True
                    elif in_pullback and l_c < prev_l:
                        l_count += 1
                        in_pullback = False
                h_count = 0
            else:
                h_count = 0
                l_count = 0
                in_pullback = False

            cycle_out[i] = current_state.value
            is_spike_out[i] = (
                Decimal("1") if current_state == BrooksMarketCycle.SPIKE else Decimal("0")
            )
            is_channel_out[i] = (
                Decimal("1") if current_state == BrooksMarketCycle.CHANNEL else Decimal("0")
            )
            is_range_out[i] = (
                Decimal("1") if current_state == BrooksMarketCycle.RANGE else Decimal("0")
            )
            h_count_out[i] = Decimal(str(h_count))
            l_count_out[i] = Decimal(str(l_count))

    return BrooksCycleResult(
        cycle=tuple(cycle_out),
        bar_type=tuple(bar_type_out),
        body_ratio=tuple(body_ratio_out),
        h_count=tuple(h_count_out),
        l_count=tuple(l_count_out),
        is_spike=tuple(is_spike_out),
        is_channel=tuple(is_channel_out),
        is_range=tuple(is_range_out),
    )


@dataclass(frozen=True, slots=True)
class CausalFvgResult:
    """Causal FIFO Fair Value Gap buffer result with zero lookahead bias."""

    is_fvg: Series
    bullish_retest: Series
    bearish_retest: Series
    active_zones_count: Series
    nearest_ce: Series


def causal_fvg(
    highs: Sequence[Decimal | None],
    lows: Sequence[Decimal | None],
    closes: Sequence[Decimal | None],
    *,
    min_gap_pts: Decimal | int | str = Decimal("0"),
    max_zones: int = 10,
) -> CausalFvgResult:
    """Causal FIFO Fair Value Gap buffer with forward-only mitigation and zero lookahead bias."""
    high_data = coerce_series(highs)
    low_data = coerce_series(lows)
    close_data = coerce_series(closes)
    size = len(high_data)
    if not (len(high_data) == len(low_data) == len(close_data)):
        raise ValueError("high, low, close series must have identical length")

    threshold = require_decimal(min_gap_pts, field="min_gap_pts")
    cap = require_period(max_zones, name="max_zones")

    is_fvg_out: list[Decimal | None] = [Decimal("0")] * size
    bull_retest_out: list[Decimal | None] = [Decimal("0")] * size
    bear_retest_out: list[Decimal | None] = [Decimal("0")] * size
    active_count_out: list[Decimal | None] = [Decimal("0")] * size
    nearest_ce_out: list[Decimal | None] = [None] * size

    active_zones: list[dict[str, Any]] = []

    with feature_context():
        divisor = Decimal("2")
        for i in range(size):
            h_c, l_c, c_c = high_data[i], low_data[i], close_data[i]
            if h_c is None or l_c is None or c_c is None:
                continue

            retest_bull = False
            retest_bear = False
            remaining_zones: list[dict[str, Any]] = []

            for zone in active_zones:
                z_top = zone["top"]
                z_bot = zone["bottom"]
                z_type = zone["type"]

                if z_type == 1:  # Bullish FVG
                    if l_c <= z_top and c_c >= z_bot:
                        retest_bull = True
                    if c_c < z_bot or l_c < z_bot:
                        continue  # Invalidation / complete fill
                    remaining_zones.append(zone)
                else:  # Bearish FVG
                    if h_c >= z_bot and c_c <= z_top:
                        retest_bear = True
                    if c_c > z_top or h_c > z_top:
                        continue  # Invalidation / complete fill
                    remaining_zones.append(zone)

            active_zones = remaining_zones

            # Formation check on closed bar i
            if i >= 2:
                h_prev2 = high_data[i - 2]
                l_prev2 = low_data[i - 2]
                if h_prev2 is not None and l_prev2 is not None:
                    if l_c > h_prev2 and (l_c - h_prev2) >= threshold:
                        is_fvg_out[i] = Decimal("1")
                        active_zones.append(
                            {
                                "type": 1,
                                "top": l_c,
                                "bottom": h_prev2,
                                "ce": (l_c + h_prev2) / divisor,
                                "formed_idx": i,
                            }
                        )
                    elif h_c < l_prev2 and (l_prev2 - h_c) >= threshold:
                        is_fvg_out[i] = Decimal("-1")
                        active_zones.append(
                            {
                                "type": -1,
                                "top": l_prev2,
                                "bottom": h_c,
                                "ce": (h_c + l_prev2) / divisor,
                                "formed_idx": i,
                            }
                        )

            if len(active_zones) > cap:
                active_zones = active_zones[-cap:]

            if retest_bull:
                bull_retest_out[i] = Decimal("1")
            if retest_bear:
                bear_retest_out[i] = Decimal("-1")

            active_count_out[i] = Decimal(str(len(active_zones)))
            if active_zones:
                nearest_ce_out[i] = active_zones[-1]["ce"]

    return CausalFvgResult(
        is_fvg=tuple(is_fvg_out),
        bullish_retest=tuple(bull_retest_out),
        bearish_retest=tuple(bear_retest_out),
        active_zones_count=tuple(active_count_out),
        nearest_ce=tuple(nearest_ce_out),
    )


@dataclass(frozen=True, slots=True)
class CausalOrderBlockResult:
    """Causal FIFO Order Block buffer result with zero lookahead bias."""

    is_ob: Series
    bullish_retest: Series
    bearish_retest: Series
    active_ob_count: Series
    nearest_level: Series


def causal_order_block(
    opens: Sequence[Decimal | None],
    highs: Sequence[Decimal | None],
    lows: Sequence[Decimal | None],
    closes: Sequence[Decimal | None],
    *,
    displacement_mult: Decimal | int | str = Decimal("1.5"),
    max_zones: int = 10,
) -> CausalOrderBlockResult:
    """Causal FIFO Order Block buffer with forward-only mitigation and zero lookahead bias."""
    open_data = coerce_series(opens)
    high_data = coerce_series(highs)
    low_data = coerce_series(lows)
    close_data = coerce_series(closes)
    size = len(high_data)
    if not (len(open_data) == len(high_data) == len(low_data) == len(close_data)):
        raise ValueError("open, high, low, close series must have identical length")

    factor = require_decimal(displacement_mult, field="displacement_mult")
    cap = require_period(max_zones, name="max_zones")
    atr_series = atr(high_data, low_data, close_data, period=14)

    is_ob_out: list[Decimal | None] = [Decimal("0")] * size
    bull_retest_out: list[Decimal | None] = [Decimal("0")] * size
    bear_retest_out: list[Decimal | None] = [Decimal("0")] * size
    active_count_out: list[Decimal | None] = [Decimal("0")] * size
    nearest_level_out: list[Decimal | None] = [None] * size

    active_obs: list[dict[str, Any]] = []

    with feature_context():
        divisor = Decimal("2")
        for i in range(size):
            o_c, h_c, l_c, c_c = open_data[i], high_data[i], low_data[i], close_data[i]
            if o_c is None or h_c is None or l_c is None or c_c is None:
                continue

            retest_bull = False
            retest_bear = False
            remaining_obs: list[dict[str, Any]] = []

            for ob in active_obs:
                z_top = ob["top"]
                z_bot = ob["bottom"]
                z_type = ob["type"]

                if z_type == 1:
                    if l_c <= z_top and c_c >= z_bot:
                        retest_bull = True
                    if c_c < z_bot or l_c < z_bot:
                        continue
                    remaining_obs.append(ob)
                else:
                    if h_c >= z_bot and c_c <= z_top:
                        retest_bear = True
                    if c_c > z_top or h_c > z_top:
                        continue
                    remaining_obs.append(ob)

            active_obs = remaining_obs

            if i >= 1:
                o_prev, h_prev, l_prev, c_prev = (
                    open_data[i - 1],
                    high_data[i - 1],
                    low_data[i - 1],
                    close_data[i - 1],
                )
                curr_atr = atr_series[i]
                req_disp = (curr_atr * factor) if curr_atr is not None else Decimal("0")

                if (
                    o_prev is not None
                    and h_prev is not None
                    and l_prev is not None
                    and c_prev is not None
                ):
                    if c_prev < o_prev and c_c > h_prev and (c_c - o_c) >= req_disp:
                        is_ob_out[i] = Decimal("1")
                        active_obs.append(
                            {
                                "type": 1,
                                "top": h_prev,
                                "bottom": l_prev,
                                "mt": (h_prev + l_prev) / divisor,
                                "formed_idx": i,
                            }
                        )
                    elif c_prev > o_prev and c_c < l_prev and (o_c - c_c) >= req_disp:
                        is_ob_out[i] = Decimal("-1")
                        active_obs.append(
                            {
                                "type": -1,
                                "top": h_prev,
                                "bottom": l_prev,
                                "mt": (h_prev + l_prev) / divisor,
                                "formed_idx": i,
                            }
                        )

            if len(active_obs) > cap:
                active_obs = active_obs[-cap:]

            if retest_bull:
                bull_retest_out[i] = Decimal("1")
            if retest_bear:
                bear_retest_out[i] = Decimal("-1")

            active_count_out[i] = Decimal(str(len(active_obs)))
            if active_obs:
                nearest_level_out[i] = active_obs[-1]["mt"]

    return CausalOrderBlockResult(
        is_ob=tuple(is_ob_out),
        bullish_retest=tuple(bull_retest_out),
        bearish_retest=tuple(bear_retest_out),
        active_ob_count=tuple(active_count_out),
        nearest_level=tuple(nearest_level_out),
    )


def asian_range_fade(
    timestamps: Sequence[Decimal | int | None],
    highs: Sequence[Decimal | None],
    lows: Sequence[Decimal | None],
    closes: Sequence[Decimal | None],
    *,
    pip_size: Decimal | int | str = Decimal("0.1"),
    off1: Decimal | int | str = Decimal("50.0"),
    off2: Decimal | int | str = Decimal("100.0"),
    sl_pips: Decimal | int | str = Decimal("50.0"),
    rr_mult: Decimal | int | str = Decimal("2.0"),
    session_start_hour: int | str = 0,
    session_end_hour: int | str = 8,
    expiry_hours: Decimal | int | str = Decimal("12.0"),
    max_trades_per_day: int | str = 2,
) -> AsianRangeFadeResult:
    """Asian Range Limit Fade (PineScript v6 ARLF port).

    Tracks Asian session (00:00 - 08:00 UTC) high and low.
    At session close (08:00 UTC), projects 2-tier limit fade levels:
      - SELL L1 = AsianHigh + off1 * pip_size, SL = 50p, TP = 2.0 R:R
      - SELL L2 = AsianHigh + off2 * pip_size, SL = 50p, TP = 2.0 R:R
      - BUY L1 = AsianLow - off1 * pip_size, SL = 50p, TP = 2.0 R:R
      - BUY L2 = AsianLow - off2 * pip_size, SL = 50p, TP = 2.0 R:R

    Orders remain active for expiry_hours (default 12h: until 20:00 UTC).
    Limits daily executions to max_trades_per_day (default 2).
    """
    ts_data = [Decimal(str(t)) if isinstance(t, int) else t for t in timestamps]
    high_data = coerce_series(highs, field="highs")
    low_data = coerce_series(lows, field="lows")
    close_data = coerce_series(closes, field="closes")
    size = len(ts_data)
    if not (size == len(high_data) == len(low_data) == len(close_data)):
        raise ValueError("timestamps, highs, lows, and closes series must have identical length")

    pip_size_val = Decimal(str(pip_size))
    off1_val = Decimal(str(off1))
    off2_val = Decimal(str(off2))
    start_hr = int(session_start_hour)
    end_hr = int(session_end_hour)
    expiry_hrs = Decimal(str(expiry_hours))
    max_trades = int(max_trades_per_day)

    long_signal: list[Decimal | None] = [Decimal("0")] * size
    short_signal: list[Decimal | None] = [Decimal("0")] * size
    a_hi_series: list[Decimal | None] = [None] * size
    a_lo_series: list[Decimal | None] = [None] * size
    a_mid_series: list[Decimal | None] = [None] * size
    buy_l1_series: list[Decimal | None] = [None] * size
    buy_l2_series: list[Decimal | None] = [None] * size
    sell_l1_series: list[Decimal | None] = [None] * size
    sell_l2_series: list[Decimal | None] = [None] * size

    current_day: tuple[int, int, int] | None = None
    day_hi: Decimal | None = None
    day_lo: Decimal | None = None
    frozen_hi: Decimal | None = None
    frozen_lo: Decimal | None = None
    session_closed: bool = False
    daily_fills: int = 0
    l1_buy_filled: bool = False
    l2_buy_filled: bool = False
    l1_sell_filled: bool = False
    l2_sell_filled: bool = False

    with feature_context():
        for i in range(size):
            ts = ts_data[i]
            bar_high = high_data[i]
            bar_low = low_data[i]
            bar_close = close_data[i]

            if ts is None or bar_high is None or bar_low is None or bar_close is None:
                long_signal[i] = None
                short_signal[i] = None
                continue

            ts_int = int(ts)
            if ts_int > 10_000_000_000_000_000:
                sec = ts_int / 1_000_000_000
            elif ts_int > 10_000_000_000_000:
                sec = ts_int / 1_000_000
            elif ts_int > 10_000_000_000:
                sec = ts_int / 1_000
            else:
                sec = ts_int

            dt = datetime.fromtimestamp(sec, tz=UTC)
            bar_day = (dt.year, dt.month, dt.day)

            # Detect new day boundary
            if bar_day != current_day:
                current_day = bar_day
                day_hi = None
                day_lo = None
                frozen_hi = None
                frozen_lo = None
                session_closed = False
                daily_fills = 0
                l1_buy_filled = False
                l2_buy_filled = False
                l1_sell_filled = False
                l2_sell_filled = False

            hour = dt.hour
            minute = dt.minute
            mins_of_day = hour * 60 + minute
            sess_start_mins = start_hr * 60
            sess_end_mins = end_hr * 60
            expiry_mins = sess_end_mins + int(expiry_hrs * 60)

            in_asian_session = sess_start_mins <= mins_of_day < sess_end_mins

            if in_asian_session:
                day_hi = bar_high if day_hi is None else max(day_hi, bar_high)
                day_lo = bar_low if day_lo is None else min(day_lo, bar_low)
                a_hi_series[i] = day_hi
                a_lo_series[i] = day_lo
                if day_hi is not None and day_lo is not None:
                    a_mid_series[i] = (day_hi + day_lo) / Decimal("2")
            elif mins_of_day >= sess_end_mins:
                # Transition at/after session close
                if not session_closed and day_hi is not None and day_lo is not None:
                    frozen_hi = day_hi
                    frozen_lo = day_lo
                    session_closed = True

                if session_closed and frozen_hi is not None and frozen_lo is not None:
                    a_hi_series[i] = frozen_hi
                    a_lo_series[i] = frozen_lo
                    a_mid_series[i] = (frozen_hi + frozen_lo) / Decimal("2")

                    s_l1 = frozen_hi + (off1_val * pip_size_val)
                    s_l2 = frozen_hi + (off2_val * pip_size_val)
                    b_l1 = frozen_lo - (off1_val * pip_size_val)
                    b_l2 = frozen_lo - (off2_val * pip_size_val)

                    buy_l1_series[i] = b_l1
                    buy_l2_series[i] = b_l2
                    sell_l1_series[i] = s_l1
                    sell_l2_series[i] = s_l2

                    # Evaluate entry triggers if within expiry window and trade quota
                    if mins_of_day < expiry_mins and daily_fills < max_trades:
                        # SELL Limit 2: high touches or spikes into L2
                        if bar_high >= s_l2 and not l2_sell_filled:
                            short_signal[i] = Decimal("1")
                            l2_sell_filled = True
                            daily_fills += 1
                        # SELL Limit 1: high touches or spikes into L1
                        elif bar_high >= s_l1 and not l1_sell_filled:
                            short_signal[i] = Decimal("1")
                            l1_sell_filled = True
                            daily_fills += 1

                        # BUY Limit 2: low touches or drops into L2
                        if bar_low <= b_l2 and not l2_buy_filled and daily_fills < max_trades:
                            long_signal[i] = Decimal("1")
                            l2_buy_filled = True
                            daily_fills += 1
                        # BUY Limit 1: low touches or drops into L1
                        elif bar_low <= b_l1 and not l1_buy_filled and daily_fills < max_trades:
                            long_signal[i] = Decimal("1")
                            l1_buy_filled = True
                            daily_fills += 1

    return AsianRangeFadeResult(
        long_signal=tuple(long_signal),
        short_signal=tuple(short_signal),
        asian_high=tuple(a_hi_series),
        asian_low=tuple(a_lo_series),
        buy_l1=tuple(buy_l1_series),
        buy_l2=tuple(buy_l2_series),
        sell_l1=tuple(sell_l1_series),
        sell_l2=tuple(sell_l2_series),
        asian_mid=tuple(a_mid_series),
    )


def fibonacci_ote(
    highs: Sequence[Decimal | None],
    lows: Sequence[Decimal | None],
    closes: Sequence[Decimal | None],
    *,
    lookback_bars: int = 20,
) -> FibonacciOteResult:
    """Institutional Optimal Trade Entry (OTE) & Fibonacci Retracement Engine.

    Computes trailing swing highs and lows over `lookback_bars`, derives key institutional
    retracement levels (0.618, 0.705, 0.786), and flags when close price enters the
    golden retracement discount/premium zone (in_bullish_ote / in_bearish_ote).

    Strictly forward-folded with zero look-ahead bias (ADR-14).
    """
    h_seq = coerce_series(highs)
    l_seq = coerce_series(lows)
    c_seq = coerce_series(closes)
    n = len(h_seq)
    if len(l_seq) != n or len(c_seq) != n:
        raise ValueError("highs, lows, and closes must have identical lengths")

    lookback = require_period(lookback_bars, name="lookback_bars")

    sh_out: list[Decimal | None] = [None] * n
    sl_out: list[Decimal | None] = [None] * n
    o618_out: list[Decimal | None] = [None] * n
    o705_out: list[Decimal | None] = [None] * n
    o786_out: list[Decimal | None] = [None] * n
    bull_ote_out: list[Decimal | None] = [None] * n
    bear_ote_out: list[Decimal | None] = [None] * n

    f618 = Decimal("0.618")
    f705 = Decimal("0.705")
    f786 = Decimal("0.786")

    for i in range(n):
        if i < lookback - 1:
            continue

        window_h = [val for val in h_seq[i - lookback + 1 : i + 1] if val is not None]
        window_l = [val for val in l_seq[i - lookback + 1 : i + 1] if val is not None]
        curr_c = c_seq[i]

        if len(window_h) != lookback or len(window_l) != lookback or curr_c is None:
            continue

        sw_h = max(window_h)
        sw_l = min(window_l)
        rng = sw_h - sw_l

        sh_out[i] = sw_h
        sl_out[i] = sw_l

        if rng > Decimal("0"):
            ote618_level = sw_h - (rng * f618)
            ote705_level = sw_h - (rng * f705)
            ote786_level = sw_h - (rng * f786)

            o618_out[i] = ote618_level
            o705_out[i] = ote705_level
            o786_out[i] = ote786_level

            # Price inside discount OTE zone: between 0.786 and 0.618
            if ote786_level <= curr_c <= ote618_level:
                bull_ote_out[i] = Decimal("1")
            else:
                bull_ote_out[i] = Decimal("0")

            # Bearish OTE: Retracement into premium after a downward impulse
            bear_618 = sw_l + (rng * f618)
            bear_786 = sw_l + (rng * f786)
            if bear_618 <= curr_c <= bear_786:
                bear_ote_out[i] = Decimal("1")
            else:
                bear_ote_out[i] = Decimal("0")
        else:
            bull_ote_out[i] = Decimal("0")
            bear_ote_out[i] = Decimal("0")

    return FibonacciOteResult(
        swing_high=tuple(sh_out),
        swing_low=tuple(sl_out),
        ote_618=tuple(o618_out),
        ote_705=tuple(o705_out),
        ote_786=tuple(o786_out),
        in_bullish_ote=tuple(bull_ote_out),
        in_bearish_ote=tuple(bear_ote_out),
    )


@dataclass(frozen=True, slots=True)
class IntermarketSpreadZScoreResult:
    """The rolling log-ratio spread and normalized Z-score series."""

    spread: Series
    zscore: Series
    mean: Series
    std: Series


def intermarket_spread_zscore(
    primary: Sequence[Decimal | None],
    benchmark: Sequence[Decimal | None],
    *,
    period: int = 48,
) -> IntermarketSpreadZScoreResult:
    """Dynamic Rolling Z-Score Spread / Ratio (Section 2.1).

    Given primary asset prices P^A and benchmark P^B:
    S_t = ln(P^A_t) - ln(P^B_t)
    Z_t = (S_t - mu_w) / sigma_w
    """
    p_data = coerce_series(primary)
    b_data = coerce_series(benchmark)
    win_len = require_period(period, name="period")

    size = min(len(p_data), len(b_data))
    spread_out: list[Decimal | None] = [None] * size
    zscore_out: list[Decimal | None] = [None] * size
    mean_out: list[Decimal | None] = [None] * size
    std_out: list[Decimal | None] = [None] * size

    if size < win_len:
        return IntermarketSpreadZScoreResult(
            spread=tuple(spread_out),
            zscore=tuple(zscore_out),
            mean=tuple(mean_out),
            std=tuple(std_out),
        )

    with feature_context():
        # 1. Compute log ratio S_t
        for i in range(size):
            p = p_data[i]
            b = b_data[i]
            if p is not None and b is not None and p > Decimal("0") and b > Decimal("0"):
                try:
                    log_p = Decimal(str(math.log(float(p))))
                    log_b = Decimal(str(math.log(float(b))))
                    spread_out[i] = log_p - log_b
                except (ValueError, OverflowError):
                    spread_out[i] = None

        # 2. Rolling Z-Score over win_len
        for i in range(win_len - 1, size):
            window = [s for s in spread_out[i - win_len + 1 : i + 1] if s is not None]
            if len(window) < win_len:
                continue

            n = Decimal(len(window))
            mu = sum(window, Decimal("0")) / n
            variance = sum((s - mu) ** 2 for s in window) / n
            sd = Decimal(str(math.sqrt(float(variance)))) if variance > Decimal("0") else Decimal("0")

            mean_out[i] = mu
            std_out[i] = sd
            curr_s = spread_out[i]
            if curr_s is not None and sd > Decimal("1e-12"):
                zscore_out[i] = (curr_s - mu) / sd
            elif curr_s is not None:
                zscore_out[i] = Decimal("0")

    return IntermarketSpreadZScoreResult(
        spread=tuple(spread_out),
        zscore=tuple(zscore_out),
        mean=tuple(mean_out),
        std=tuple(std_out),
    )


@dataclass(frozen=True, slots=True)
class LeadLagCrossCorrResult:
    """Optimal lead-lag latency and peak cross-correlation."""

    optimal_lag: Series  # tau* where Y leads X if tau > 0, X leads Y if tau < 0
    peak_corr: Series


def lead_lag_cross_correlation(
    series_x: Sequence[Decimal | None],
    series_y: Sequence[Decimal | None],
    *,
    lookback: int = 48,
    max_lag: int = 5,
) -> LeadLagCrossCorrResult:
    """Empirical Cross-Correlation Function peak estimator (Section 2.2).

    Estimates tau* in [-max_lag, max_lag] that maximizes |Corr(X_t, Y_{t - tau})|.
    If tau* > 0: Y leads X by tau* bars.
    If tau* < 0: X leads Y by |tau*| bars.
    """
    x_data = coerce_series(series_x)
    y_data = coerce_series(series_y)
    t_len = require_period(lookback, name="lookback")
    k_lag = require_period(max_lag, name="max_lag")

    size = min(len(x_data), len(y_data))
    lag_out: list[Decimal | None] = [None] * size
    corr_out: list[Decimal | None] = [None] * size

    warmup = t_len + k_lag
    if size < warmup:
        return LeadLagCrossCorrResult(optimal_lag=tuple(lag_out), peak_corr=tuple(corr_out))

    with feature_context():
        # Compute bar-to-bar fractional returns
        ret_x: list[float | None] = [None] * size
        ret_y: list[float | None] = [None] * size
        for i in range(1, size):
            p0_x, p1_x = x_data[i - 1], x_data[i]
            p0_y, p1_y = y_data[i - 1], y_data[i]
            if p0_x and p1_x and p0_x > Decimal("0"):
                ret_x[i] = float((p1_x - p0_x) / p0_x)
            if p0_y and p1_y and p0_y > Decimal("0"):
                ret_y[i] = float((p1_y - p0_y) / p0_y)

        for i in range(warmup, size):
            best_tau = 0
            best_abs_corr = -1.0
            best_signed_corr = 0.0

            x_window = [ret_x[j] for j in range(i - t_len + 1, i + 1)]
            if any(v is None for v in x_window):
                continue
            x_vals = [v for v in x_window if v is not None]
            n_x = len(x_vals)
            if n_x < t_len:
                continue
            mean_x = sum(x_vals) / n_x
            var_x = sum((v - mean_x) ** 2 for v in x_vals) / n_x
            if var_x < 1e-14:
                continue
            std_x = math.sqrt(var_x)

            for tau in range(-k_lag, k_lag + 1):
                if (i - t_len + 1 - tau) < 0 or (i - tau) >= size:
                    continue
                y_window = [ret_y[j - tau] for j in range(i - t_len + 1, i + 1)]
                if any(v is None for v in y_window):
                    continue
                y_vals = [v for v in y_window if v is not None]
                if len(y_vals) < t_len:
                    continue
                mean_y = sum(y_vals) / len(y_vals)
                var_y = sum((v - mean_y) ** 2 for v in y_vals) / len(y_vals)
                if var_y < 1e-14:
                    continue
                std_y = math.sqrt(var_y)

                cov = sum((x_vals[m] - mean_x) * (y_vals[m] - mean_y) for m in range(n_x)) / n_x
                r = cov / (std_x * std_y)
                if abs(r) > best_abs_corr:
                    best_abs_corr = abs(r)
                    best_signed_corr = r
                    best_tau = tau

            if best_abs_corr >= 0.0:
                lag_out[i] = Decimal(str(best_tau))
                corr_out[i] = Decimal(f"{best_signed_corr:.4f}")

    return LeadLagCrossCorrResult(optimal_lag=tuple(lag_out), peak_corr=tuple(corr_out))


@dataclass(frozen=True, slots=True)
class OrnsteinUhlenbeckResult:
    """Ornstein-Uhlenbeck mean-reversion parameters and half-life."""

    theta: Series  # Mean reversion speed: -b
    equilibrium_mean: Series  # mu: a / (-b)
    half_life: Series  # t_1/2: ln(2) / theta in bars


def ornstein_uhlenbeck_half_life(
    values: Sequence[Decimal | None],
    *,
    period: int = 60,
) -> OrnsteinUhlenbeckResult:
    """Discrete OLS estimation of OU mean reversion speed and half-life (Section 2.4).

    Estimates: y_t - y_{t-1} = a + b * y_{t-1} + e_t
    theta = -b
    mu = a / (-b)
    half_life = ln(2) / theta
    """
    data = coerce_series(values)
    win_len = require_period(period, name="period")
    size = len(data)

    theta_out: list[Decimal | None] = [None] * size
    mean_out: list[Decimal | None] = [None] * size
    hl_out: list[Decimal | None] = [None] * size

    if size < win_len:
        return OrnsteinUhlenbeckResult(
            theta=tuple(theta_out),
            equilibrium_mean=tuple(mean_out),
            half_life=tuple(hl_out),
        )

    with feature_context():
        for i in range(win_len, size):
            window = [float(v) for v in data[i - win_len : i + 1] if v is not None]
            if len(window) < win_len:
                continue

            y_lag = window[:-1]
            dy = [window[k + 1] - window[k] for k in range(len(window) - 1)]
            n = len(dy)
            mean_ylag = sum(y_lag) / n
            mean_dy = sum(dy) / n

            denom = sum((yl - mean_ylag) ** 2 for yl in y_lag)
            if denom <= 1e-12:
                continue

            nom = sum((y_lag[k] - mean_ylag) * (dy[k] - mean_dy) for k in range(n))
            b = nom / denom
            a = mean_dy - (b * mean_ylag)

            theta = -b
            if theta > 0.0001:
                mu = a / theta
                half_life = math.log(2.0) / theta
                theta_out[i] = Decimal(f"{theta:.6f}")
                mean_out[i] = Decimal(f"{mu:.4f}")
                hl_out[i] = Decimal(f"{min(half_life, 500.0):.2f}")

    return OrnsteinUhlenbeckResult(
        theta=tuple(theta_out),
        equilibrium_mean=tuple(mean_out),
        half_life=tuple(hl_out),
    )


@dataclass(frozen=True, slots=True)
class Garch11Result:
    """GARCH(1,1) conditional volatility forecasting result (Bollerslev 1986)."""

    conditional_volatility: tuple[Decimal | None, ...]
    conditional_variance: tuple[Decimal | None, ...]
    long_run_variance: Decimal
    persistence: Decimal


def garch11_volatility(
    values: Sequence[Decimal | None],
    *,
    period: int = 30,
    alpha: Decimal = Decimal("0.08"),
    beta: Decimal = Decimal("0.90"),
) -> Garch11Result:
    """GARCH(1,1) conditional volatility forecaster (Section 2.8).

    sigma_t^2 = omega + alpha * eps_{t-1}^2 + beta * sigma_{t-1}^2
    where:
    - eps_t = return shock (r_t - mean_return)
    - persistence = alpha + beta (< 1.0 for covariance stationarity)
    - omega = (1 - persistence) * sample_variance
    """
    data = coerce_series(values)
    win_len = require_period(period, name="period")
    size = len(data)

    alpha_f = float(alpha)
    beta_f = float(beta)
    persistence_f = alpha_f + beta_f
    if persistence_f >= 1.0 or alpha_f < 0.0 or beta_f < 0.0:
        raise ValueError(
            f"GARCH(1,1) requires alpha >= 0, beta >= 0, alpha + beta < 1.0; got alpha={alpha}, beta={beta}"
        )

    cond_vol: list[Decimal | None] = [None] * size
    cond_var: list[Decimal | None] = [None] * size

    if size < win_len + 1:
        return Garch11Result(
            conditional_volatility=tuple(cond_vol),
            conditional_variance=tuple(cond_var),
            long_run_variance=Decimal("0.0"),
            persistence=Decimal(str(persistence_f)).quantize(Decimal("0.0001")),
        )

    # Compute continuous log returns
    returns: list[float | None] = [None] * size
    for i in range(1, size):
        prev = data[i - 1]
        curr = data[i]
        if prev is not None and curr is not None and prev > 0 and curr > 0:
            returns[i] = math.log(float(curr) / float(prev))

    with feature_context():
        # Baseline sample variance from warmup returns
        init_ret = [r for r in returns[1 : win_len + 1] if r is not None]
        if len(init_ret) < 2:
            sample_var = 1e-4
        else:
            mean_r = sum(init_ret) / len(init_ret)
            sample_var = max(1e-8, sum((r - mean_r) ** 2 for r in init_ret) / (len(init_ret) - 1))

        omega_f = (1.0 - persistence_f) * sample_var
        current_sigma2 = sample_var

        for i in range(win_len, size):
            r_curr = returns[i]
            if r_curr is None:
                continue

            # Forward recursive GARCH(1,1) update
            eps2 = r_curr**2
            current_sigma2 = omega_f + (alpha_f * eps2) + (beta_f * current_sigma2)
            current_sigma = math.sqrt(max(1e-12, current_sigma2))

            cond_var[i] = Decimal(f"{current_sigma2:.8f}")
            cond_vol[i] = Decimal(f"{current_sigma:.6f}")

    return Garch11Result(
        conditional_volatility=tuple(cond_vol),
        conditional_variance=tuple(cond_var),
        long_run_variance=Decimal(f"{sample_var:.8f}"),
        persistence=Decimal(str(persistence_f)).quantize(Decimal("0.0001")),
    )


@dataclass(frozen=True, slots=True)
class ConnorsRsiPullbackResult:
    """Connors RSI(2) pullback setup evaluation result (Section 2.17)."""

    signal: tuple[Decimal | None, ...]  # +1.0 (Buy), -1.0 (Sell), 0.0 (Neutral)
    rsi2: tuple[Decimal | None, ...]
    sma_trend: tuple[Decimal | None, ...]


def connors_rsi_pullback(
    closes: Sequence[Decimal | None],
    *,
    ma_period: int = 200,
    rsi_period: int = 2,
    oversold_threshold: Decimal = Decimal("10.0"),
    overbought_threshold: Decimal = Decimal("90.0"),
) -> ConnorsRsiPullbackResult:
    """Connors RSI(2) pullback mean-reversion setup.

    Rules:
    - Bullish Pullback: Price > SMA(200) AND RSI(2) < 10.0 -> Signal = +1.0
    - Bearish Rally: Price < SMA(200) AND RSI(2) > 90.0 -> Signal = -1.0
    - Otherwise -> Signal = 0.0
    """
    data = coerce_series(closes)
    size = len(data)

    sig_out: list[Decimal | None] = [None] * size

    rsi_series = rsi(data, period=rsi_period)
    sma_series = sma(data, period=ma_period)

    with feature_context():
        for i in range(size):
            c = data[i]
            r = rsi_series[i]
            ma = sma_series[i]

            if c is None or r is None or ma is None:
                continue

            if c > ma and r < oversold_threshold:
                sig_out[i] = Decimal("1.0")
            elif c < ma and r > overbought_threshold:
                sig_out[i] = Decimal("-1.0")
            else:
                sig_out[i] = Decimal("0.0")

    return ConnorsRsiPullbackResult(
        signal=tuple(sig_out),
        rsi2=tuple(rsi_series),
        sma_trend=tuple(sma_series),
    )


def economic_calendar_blackout(
    timestamps: Sequence[int | Decimal | None],
    event_timestamps: Sequence[int] = (),
    blackout_before_seconds: int = 900,
    blackout_after_seconds: int = 900,
) -> Series:
    """Causal economic calendar blackout indicator (ADR-14 & ADR-22 compliant).

    Emits Decimal("1.0") if timestamp is within [event_ts - before, event_ts + after],
    and Decimal("0.0") otherwise.
    Bit-for-bit identical across online Chronos streaming and offline backtest replays.
    """
    data = tuple(timestamps)
    size = len(data)
    out: list[Decimal | None] = [Decimal("0.0")] * size
    if not event_timestamps:
        return tuple(out)

    sorted_events = sorted(event_timestamps)
    with feature_context():
        for i in range(size):
            val = data[i]
            if val is None:
                out[i] = None
                continue
            t = int(val)
            in_blackout = False
            for evt in sorted_events:
                if evt - blackout_before_seconds > t:
                    break
                if (evt - blackout_before_seconds) <= t <= (evt + blackout_after_seconds):
                    in_blackout = True
                    break
            out[i] = Decimal("1.0") if in_blackout else Decimal("0.0")
    return tuple(out)


@dataclass(frozen=True, slots=True)
class SessionProfileResult:
    """Session volatility and spread profile."""

    volatility_ratio: Series
    spread_expansion_factor: Series


def session_spread_volatility(
    high: Sequence[Decimal | None],
    low: Sequence[Decimal | None],
    close: Sequence[Decimal | None],
    lookback: int = 20,
) -> SessionProfileResult:
    """Session-level spread and volatility profile (causal closed-bar, ADR-22 compliant).

    Computes trailing bar ranges and rolling volatility ratio against session lookback.
    """
    high_s = coerce_series(high)
    low_s = coerce_series(low)
    size = len(high_s)

    vol_ratio: list[Decimal | None] = [None] * size
    spread_factor: list[Decimal | None] = [None] * size

    ranges: list[Decimal | None] = [None] * size
    for i in range(size):
        hi, lo = high_s[i], low_s[i]
        if hi is not None and lo is not None:
            ranges[i] = hi - lo

    with feature_context():
        for i in range(size):
            if i < lookback - 1 or ranges[i] is None:
                continue
            window = [r for r in ranges[i - lookback + 1 : i + 1] if r is not None]
            if len(window) < lookback:
                continue
            mean_range = sum(window, Decimal("0")) / Decimal(len(window))
            if mean_range > Decimal("0"):
                curr_range = ranges[i]
                assert curr_range is not None
                curr_ratio = (curr_range / mean_range).quantize(Decimal("0.0001"))
            else:
                curr_ratio = Decimal("1.0000")
            vol_ratio[i] = curr_ratio
            if curr_ratio > Decimal("2.0"):
                factor = Decimal("1.5000")
            elif curr_ratio > Decimal("1.3"):
                factor = Decimal("1.2000")
            else:
                factor = Decimal("1.0000")
            spread_factor[i] = factor

    return SessionProfileResult(
        volatility_ratio=tuple(vol_ratio),
        spread_expansion_factor=tuple(spread_factor),
    )


@dataclass(frozen=True, slots=True)
class MacroYieldDifferentialResult:
    """Causal interface and stub for macro DXY and sovereign yield differential."""

    dxy_momentum: Series
    yield_spread_zscore: Series


def dxy_yield_differential(
    values: Sequence[Decimal | None],
    momentum_period: int = 14,
    zscore_period: int = 20,
) -> MacroYieldDifferentialResult:
    """Macro DXY and yield-differential feature interface & deterministic stub (ADR-22 compliant).

    Computes causal rolling rate of change and rolling standardized z-score on the macro input series.
    Follow-up note: Direct Chronos continuous DXY index tick provider and sovereign yield feeds (US10Y-DE10Y)
    will bind directly into this interface once live external macro ingestion is provisioned.
    """
    data = coerce_series(values)
    size = len(data)

    mom_out: list[Decimal | None] = [None] * size
    zscore_out: list[Decimal | None] = [None] * size

    with feature_context():
        for i in range(size):
            curr_val = data[i]
            if i >= momentum_period and curr_val is not None:
                past_val = data[i - momentum_period]
                if past_val is not None and past_val > Decimal("0"):
                    mom_out[i] = ((curr_val - past_val) / past_val).quantize(Decimal("0.0001"))

            if i >= zscore_period - 1:
                window = [v for v in data[i - zscore_period + 1 : i + 1] if v is not None]
                if len(window) == zscore_period:
                    n = Decimal(len(window))
                    mean = sum(window, Decimal("0")) / n
                    variance = sum(((x - mean) ** 2 for x in window), Decimal("0")) / (n - 1)
                    if variance > Decimal("0"):
                        stdev = Decimal(str(math.sqrt(float(variance))))
                        if curr_val is not None:
                            zscore_out[i] = ((curr_val - mean) / stdev).quantize(Decimal("0.0001"))
                    else:
                        zscore_out[i] = Decimal("0.0000")

    return MacroYieldDifferentialResult(
        dxy_momentum=tuple(mom_out),
        yield_spread_zscore=tuple(zscore_out),
    )
