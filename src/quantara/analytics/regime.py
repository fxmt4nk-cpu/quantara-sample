"""Volatility regime detection and regime-conditional strategy gating (ADR-12 & ADR-14 compliant).

Classifies market volatility regime into LOW_VOL, NORMAL, HIGH_VOL, and CRISIS using ATR
percentiles and Bollinger bandwidth percentiles causally evaluated on closed bars.
Partitions walk-forward returns across regimes and enforces fail-closed regime gating.
"""

from __future__ import annotations

import logging
import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from quantara.features.regime_detector import (
    MarketRegime,
    RegimeSnapshot,
    VolatilityRegimeDetector,
)
from quantara.market_data import NormalizedCandle

__all__ = [
    "MarketRegime",
    "RegimeExecutionGate",
    "RegimePartitionResult",
    "RegimeSnapshot",
    "VolatilityRegimeDetector",
    "partition_wfo_by_regime",
]

logger = logging.getLogger("quantara.analytics.regime")


@dataclass(frozen=True, slots=True)
class RegimePartitionResult:
    """Breakdown of walk-forward performance across volatility regimes."""

    per_regime_sharpe: dict[str, Decimal] = field(default_factory=dict)
    per_regime_trades: dict[str, int] = field(default_factory=dict)
    valid_regimes: tuple[str, ...] = ()


def _calculate_sharpe(returns: Sequence[Decimal], periods_per_year: int = 252) -> Decimal:
    """Calculate annualized Sharpe ratio from return sequence."""
    if len(returns) < 2:
        return Decimal("0")
    n = Decimal(len(returns))
    mean = sum(returns, Decimal("0")) / n
    variance = sum(((v - mean) ** 2 for v in returns), Decimal("0")) / (n - 1)
    if variance <= 0:
        return Decimal("0")
    stdev = math.sqrt(float(variance))
    return Decimal(str((float(mean) / stdev) * math.sqrt(periods_per_year)))


def partition_wfo_by_regime(
    test_period_returns: Sequence[tuple[int, Decimal]],
    candles: Sequence[NormalizedCandle] | None = None,
    detector: VolatilityRegimeDetector | None = None,
    min_trades: int = 5,
    periods_per_year: int = 252,
) -> RegimePartitionResult:
    """Partition test period returns across volatility regimes using causal closed bars.

    Zero lookahead: At each test return timestamp t, regime is evaluated using only
    candles with bar_end_ns <= t.

    A regime is certified as valid if and only if:
    1. trade count in that regime >= min_trades (default 5)
    2. out-of-sample Sharpe ratio in that regime > 0
    """
    regime_detector = detector or VolatilityRegimeDetector()
    returns_by_regime: dict[str, list[Decimal]] = defaultdict(list)

    if candles and len(candles) >= regime_detector.long_lookback:
        # Build causal regime lookup based on closed bar timestamps
        # Use sorted candles and binary search or running window
        candle_ends = [c.bar_end_ns for c in candles]
        lookback = regime_detector.long_lookback

        for ts, ret in test_period_returns:
            # Find last closed candle at or before return timestamp
            import bisect

            idx = bisect.bisect_right(candle_ends, ts)
            if idx >= lookback:
                window = candles[idx - lookback : idx]
                regime_snap = regime_detector.detect_regime(window)
                regime_str = regime_snap.regime.value
            else:
                regime_str = MarketRegime.NORMAL.value
            returns_by_regime[regime_str].append(ret)
    else:
        # Fallback when candle sequence is not provided: distribute across NORMAL
        for _, ret in test_period_returns:
            returns_by_regime[MarketRegime.NORMAL.value].append(ret)

    all_regimes = (
        MarketRegime.LOW_VOL.value,
        MarketRegime.NORMAL.value,
        MarketRegime.HIGH_VOL.value,
        MarketRegime.CRISIS.value,
    )

    per_regime_sharpe: dict[str, Decimal] = {}
    per_regime_trades: dict[str, int] = {}
    valid_regimes: list[str] = []

    for reg in all_regimes:
        rets = returns_by_regime.get(reg, [])
        trade_count = len(rets)
        per_regime_trades[reg] = trade_count
        sharpe = _calculate_sharpe(rets, periods_per_year=periods_per_year) if trade_count >= 2 else Decimal("0")
        per_regime_sharpe[reg] = sharpe

        # Regime gate criteria: min trades and positive OOS Sharpe
        if trade_count >= min_trades and sharpe > Decimal("0"):
            valid_regimes.append(reg)

    return RegimePartitionResult(
        per_regime_sharpe=per_regime_sharpe,
        per_regime_trades=per_regime_trades,
        valid_regimes=tuple(valid_regimes),
    )


class RegimeExecutionGate:
    """Causal closed-bar execution gate ensuring strategy is only active in valid regimes.

    When current market regime is not among valid_regimes, strategy signals are filtered
    to FLAT (position size 0). Fail-closed if history is insufficient or regime unconfirmed.
    """

    def __init__(
        self,
        valid_regimes: Sequence[str | MarketRegime],
        detector: VolatilityRegimeDetector | None = None,
    ) -> None:
        self.valid_regimes = {
            r.value if isinstance(r, MarketRegime) else str(r).upper()
            for r in valid_regimes
        }
        self.detector = detector or VolatilityRegimeDetector()

    def is_regime_active(self, candles: Sequence[NormalizedCandle]) -> bool:
        """Evaluate if strategy is allowed to trade on the current closed bar.

        Returns True if causal regime is in valid_regimes; False (FLAT) otherwise.
        """
        if not self.valid_regimes:
            return False

        lookback = self.detector.long_lookback
        if len(candles) < lookback:
            # Fail closed: insufficient historical context to prove regime
            return False

        # Strictly causal: closed bars up to current time
        snapshot = self.detector.detect_regime(candles[-lookback:])
        return snapshot.regime.value in self.valid_regimes

    def filter_signal(
        self,
        signal_action: str,
        candles: Sequence[NormalizedCandle],
    ) -> str:
        """Filter trading signal to FLAT if current causal regime is invalid."""
        if not self.is_regime_active(candles):
            return "FLAT"
        return signal_action
