"""Volatility regime detection for adaptive strategy behavior (ADR-12 compliant).

Market volatility regime classification using ATR percentile and Bollinger bandwidth
to adapt strategy parameters, position sizing, and risk exposure dynamically.

Regime thresholds:
- LOW_VOL: atr_pct < 0.30 AND bb_width_pct < 0.30
- NORMAL: 0.30 <= atr_pct <= 0.70
- HIGH_VOL: atr_pct > 0.70 AND atr_pct < 0.90
- CRISIS: atr_pct >= 0.90 OR bb_width_pct >= 0.90
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from quantara.market_data import NormalizedCandle


class MarketRegime(StrEnum):
    """Market volatility regime classification."""

    LOW_VOL = "LOW_VOL"
    NORMAL = "NORMAL"
    HIGH_VOL = "HIGH_VOL"
    CRISIS = "CRISIS"


@dataclass(frozen=True)
class RegimeSnapshot:
    """Point-in-time regime classification with metrics."""

    regime: MarketRegime
    atr_percentile: Decimal  # 0-1 scale
    bb_width_percentile: Decimal  # 0-1 scale
    lookback_bars: int
    timestamp_ns: int


class VolatilityRegimeDetector:
    """
    Classifies market volatility regime using ATR percentile and Bollinger bandwidth.

    Regime thresholds:
    - LOW_VOL: atr_pct < 0.30 AND bb_width_pct < 0.30
    - NORMAL: 0.30 <= atr_pct <= 0.70
    - HIGH_VOL: atr_pct > 0.70 AND atr_pct < 0.90
    - CRISIS: atr_pct >= 0.90 OR bb_width_pct >= 0.90
    """

    def __init__(
        self,
        short_lookback: int = 20,
        long_lookback: int = 252,
        bb_period: int = 20,
        bb_std: Decimal = Decimal("2.0"),
    ) -> None:
        """
        Args:
            short_lookback: Short-term ATR window (default 20 bars)
            long_lookback: Long-term ATR window for percentile (default 252 bars)
            bb_period: Bollinger Band period
            bb_std: Bollinger Band standard deviations
        """
        if short_lookback <= 0 or long_lookback <= 0 or bb_period <= 0:
            raise ValueError("All period parameters must be positive")
        if short_lookback > long_lookback:
            raise ValueError("short_lookback must be <= long_lookback")
        if bb_std <= Decimal("0"):
            raise ValueError("bb_std must be positive")

        self.short_lookback = short_lookback
        self.long_lookback = long_lookback
        self.bb_period = bb_period
        self.bb_std = bb_std
        self._cache: dict[tuple[int, int], RegimeSnapshot] = {}

    def detect_regime(
        self,
        candles: Sequence[NormalizedCandle],
    ) -> RegimeSnapshot:
        """
        Classify current market regime from candle history.

        Args:
            candles: Historical candle sequence (must contain at least long_lookback bars)

        Returns:
            RegimeSnapshot with classification and underlying metrics

        Raises:
            ValueError: If insufficient candle history provided
        """
        if len(candles) < self.long_lookback:
            raise ValueError(f"Need at least {self.long_lookback} candles, got {len(candles)}")

        cache_key = (candles[-1].bar_end_ns, len(candles))
        if hasattr(self, "_cache") and cache_key in self._cache:
            return self._cache[cache_key]

        # Pre-extract Decimal prices & bar true ranges once for the lookback window
        highs = [c.high if isinstance(c.high, Decimal) else Decimal(str(c.high)) for c in candles]
        lows = [c.low if isinstance(c.low, Decimal) else Decimal(str(c.low)) for c in candles]
        closes = [c.close if isinstance(c.close, Decimal) else Decimal(str(c.close)) for c in candles]
        n_bars = len(candles)
        hl_only = [highs[idx] - lows[idx] for idx in range(n_bars)]
        tr_with_prev: list[Decimal] = [hl_only[0]]
        for idx in range(1, n_bars):
            prev_c = closes[idx - 1]
            tr_with_prev.append(
                max(
                    hl_only[idx],
                    abs(highs[idx] - prev_c),
                    abs(lows[idx] - prev_c),
                )
            )

        # Compute historical ATR values for percentile ranking (exact match to _compute_atr per window)
        s_lb = self.short_lookback
        s_lb_dec = Decimal(s_lb)
        atr_history: list[Decimal] = [
            (hl_only[idx - s_lb] + sum(tr_with_prev[idx - s_lb + 1 : idx], Decimal("0"))) / s_lb_dec
            for idx in range(s_lb, n_bars + 1)
        ]
        current_atr = atr_history[-1]
        atr_percentile = self._compute_percentile(current_atr, atr_history)

        # Compute historical BB width values for percentile ranking (exact match to _compute_bb_width)
        bb_p = self.bb_period
        bb_p_dec = Decimal(bb_p)
        bb_width_history: list[Decimal] = []
        for idx in range(bb_p, n_bars + 1):
            win_closes = closes[idx - bb_p : idx]
            middle = sum(win_closes, Decimal("0")) / bb_p_dec
            if middle == Decimal("0"):
                bb_width_history.append(Decimal("0"))
            else:
                variance = sum(((c - middle) ** 2 for c in win_closes), Decimal("0")) / bb_p_dec
                std_dev = Decimal(str(float(variance) ** 0.5))
                band_offset = self.bb_std * std_dev
                upper = middle + band_offset
                lower = middle - band_offset
                bb_width_history.append((upper - lower) / middle)

        current_bb_width = bb_width_history[-1]
        bb_width_percentile = self._compute_percentile(current_bb_width, bb_width_history)

        # Classify regime based on thresholds
        regime = self._classify_regime(atr_percentile, bb_width_percentile)

        snapshot = RegimeSnapshot(
            regime=regime,
            atr_percentile=atr_percentile,
            bb_width_percentile=bb_width_percentile,
            lookback_bars=self.long_lookback,
            timestamp_ns=candles[-1].bar_end_ns,
        )
        if hasattr(self, "_cache"):
            if len(self._cache) > 25000:
                self._cache.clear()
            self._cache[cache_key] = snapshot
        return snapshot

    def _compute_atr(self, candles: Sequence[NormalizedCandle], period: int) -> Decimal:
        """Compute Average True Range over period bars using Wilder's smoothing."""
        if len(candles) < period:
            raise ValueError(f"Need at least {period} candles for ATR calculation")

        true_ranges: list[Decimal] = []

        for i, candle in enumerate(candles):
            high = Decimal(str(candle.high))
            low = Decimal(str(candle.low))

            if i == 0:
                # First bar: true range is just the bar's range
                true_ranges.append(high - low)
            else:
                prev_close = Decimal(str(candles[i - 1].close))
                true_range = max(
                    high - low,
                    abs(high - prev_close),
                    abs(low - prev_close),
                )
                true_ranges.append(true_range)

        # Wilder's smoothing: seed with simple average, then smooth
        atr = sum(true_ranges[:period], Decimal("0")) / Decimal(period)

        for i in range(period, len(true_ranges)):
            atr = (atr * Decimal(period - 1) + true_ranges[i]) / Decimal(period)

        return atr

    def _compute_bb_width(self, candles: Sequence[NormalizedCandle]) -> Decimal:
        """Compute Bollinger Band width as percentage of middle band."""
        if len(candles) < self.bb_period:
            raise ValueError(f"Need at least {self.bb_period} candles for BB width")

        closes = [Decimal(str(candle.close)) for candle in candles]

        # Compute middle band (SMA)
        middle = sum(closes, Decimal("0")) / Decimal(len(closes))

        # Compute population standard deviation
        variance = sum(((c - middle) ** 2 for c in closes), Decimal("0")) / Decimal(len(closes))
        std_dev = Decimal(str(float(variance) ** 0.5))

        # Upper and lower bands
        band_offset = self.bb_std * std_dev
        upper = middle + band_offset
        lower = middle - band_offset

        # Width as percentage of middle band
        if middle == Decimal("0"):
            return Decimal("0")

        width = (upper - lower) / middle
        return width

    def _compute_percentile(self, current: Decimal, history: Sequence[Decimal]) -> Decimal:
        """Compute percentile rank of current value in history (0.0 to 1.0)."""
        if not history:
            return Decimal("0.5")

        count_below_or_equal = sum(Decimal("1") for val in history if val <= current)
        percentile = count_below_or_equal / Decimal(len(history))

        return percentile

    def _classify_regime(self, atr_pct: Decimal, bb_width_pct: Decimal) -> MarketRegime:
        """
        Classify regime based on ATR and BB width percentiles.

        Priority order (check in sequence):
        1. CRISIS: atr_pct >= 0.90 OR bb_width_pct >= 0.90
        2. LOW_VOL: both < 0.30
        3. HIGH_VOL: atr_pct > 0.70
        4. NORMAL: default
        """
        threshold_low = Decimal("0.30")
        threshold_high = Decimal("0.70")
        threshold_crisis = Decimal("0.90")

        # Check CRISIS first
        if atr_pct >= threshold_crisis or bb_width_pct >= threshold_crisis:
            return MarketRegime.CRISIS

        # Check LOW_VOL (both must be below threshold)
        if atr_pct < threshold_low and bb_width_pct < threshold_low:
            return MarketRegime.LOW_VOL

        # Check HIGH_VOL
        if atr_pct > threshold_high:
            return MarketRegime.HIGH_VOL

        # Default to NORMAL
        return MarketRegime.NORMAL


class MacroRegime(StrEnum):
    """Intermarket cross-asset macro regime states (Discrete HMM Proxy - Section 2.3)."""

    RISK_ON = "RISK_ON"
    RISK_OFF = "RISK_OFF"
    LIQUIDITY_SHOCK = "LIQUIDITY_SHOCK"
    DEBASEMENT = "DEBASEMENT"
    NEUTRAL = "NEUTRAL"


@dataclass(frozen=True)
class MacroRegimeSnapshot:
    """Point-in-time cross-asset macro regime classification."""

    regime: MacroRegime
    equity_return_pct: Decimal  # NAS100 / US30 rolling return
    dollar_return_pct: Decimal  # DXY rolling return
    gold_return_pct: Decimal    # XAU/USD rolling return
    rationale: str


def classify_macro_regime(
    equity_ret: Decimal,
    dollar_ret: Decimal,
    gold_ret: Decimal,
    *,
    equity_shock_threshold: Decimal = Decimal("-0.035"),
    gold_shock_threshold: Decimal = Decimal("-0.020"),
    dollar_surge_threshold: Decimal = Decimal("0.015"),
) -> MacroRegimeSnapshot:
    """Classify cross-asset regime from normalized multi-asset returns.

    - LIQUIDITY_SHOCK: Severe equity selloff + gold selloff + USD surge (cash dash)
    - RISK_OFF: Equities down, gold up / resilient (safe haven flight)
    - DEBASEMENT: Gold surging, USD weakening, equities neutral or rising
    - RISK_ON: Equities up, dollar neutral / soft, risk appetite healthy
    """
    if (
        equity_ret <= equity_shock_threshold
        and gold_ret <= gold_shock_threshold
        and dollar_ret >= dollar_surge_threshold
    ):
        return MacroRegimeSnapshot(
            regime=MacroRegime.LIQUIDITY_SHOCK,
            equity_return_pct=equity_ret,
            dollar_return_pct=dollar_ret,
            gold_return_pct=gold_ret,
            rationale="Violent equity liquidation & margin call selling forcing cash dash into USD.",
        )
    if equity_ret < Decimal("-0.01") and gold_ret > Decimal("0.005"):
        return MacroRegimeSnapshot(
            regime=MacroRegime.RISK_OFF,
            equity_return_pct=equity_ret,
            dollar_return_pct=dollar_ret,
            gold_return_pct=gold_ret,
            rationale="Flight to safety: equity derisking accompanied by capital allocation into gold.",
        )
    if gold_ret > Decimal("0.015") and dollar_ret < Decimal("-0.005"):
        return MacroRegimeSnapshot(
            regime=MacroRegime.DEBASEMENT,
            equity_return_pct=equity_ret,
            dollar_return_pct=dollar_ret,
            gold_return_pct=gold_ret,
            rationale="Fiat debasement / monetary easing regime driving real-asset and gold premium.",
        )
    if equity_ret > Decimal("0.005"):
        return MacroRegimeSnapshot(
            regime=MacroRegime.RISK_ON,
            equity_return_pct=equity_ret,
            dollar_return_pct=dollar_ret,
            gold_return_pct=gold_ret,
            rationale="Global risk-seeking sentiment with equity expansion and stable dollar liquidity.",
        )
    return MacroRegimeSnapshot(
        regime=MacroRegime.NEUTRAL,
        equity_return_pct=equity_ret,
        dollar_return_pct=dollar_ret,
        gold_return_pct=gold_ret,
        rationale="Balanced cross-asset flow without pronounced macro divergence.",
    )
