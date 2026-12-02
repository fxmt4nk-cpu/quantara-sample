"""Regime-adaptive strategy parameter selection (ADR-12 compliant).

Maps base strategy specifications to regime-specific parameters for:
- Position sizing adjustments
- Stop loss multipliers
- Entry threshold modifications
- Risk exposure limits
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from quantara.features.regime_detector import (
    MarketRegime,
    VolatilityRegimeDetector,
)
from quantara.market_data import NormalizedCandle
from quantara.strategies.spec import StrategySpec

__all__ = ["RegimeParameters", "RegimeParameterSelector"]


@dataclass(frozen=True)
class RegimeParameters:
    """Regime-specific parameter overrides."""

    position_size_multiplier: Decimal  # 0.5 = half size, 1.5 = 1.5x size
    stop_atr_multiplier: Decimal  # Multiplier for stop loss ATR
    entry_threshold_adjustment: Decimal  # Additive adjustment to entry thresholds
    max_concurrent_trades: int  # Maximum concurrent positions in this regime


class RegimeParameterSelector:
    """Selects strategy parameters based on detected market regime."""

    def __init__(self, detector: VolatilityRegimeDetector | None = None) -> None:
        self.detector = detector or VolatilityRegimeDetector()

    def position_size_multiplier(
        self,
        spec: StrategySpec,
        candles: Sequence[NormalizedCandle],
    ) -> Decimal:
        """Return a causal regime risk multiplier, capped to never raise base risk."""
        lookback = self.detector.long_lookback
        if len(candles) < lookback:
            return Decimal("1")
        regime = self.detector.detect_regime(candles[-lookback:]).regime
        return min(
            Decimal("1"),
            self.select_parameters(spec, regime).position_size_multiplier,
        )

    # ARLF-specific regime parameters
    ARLF_REGIME_PARAMS = {
        MarketRegime.LOW_VOL: RegimeParameters(
            position_size_multiplier=Decimal("1.2"),
            stop_atr_multiplier=Decimal("1.0"),
            entry_threshold_adjustment=Decimal("0.003"),  # Tighter 0.3% range
            max_concurrent_trades=3,
        ),
        MarketRegime.NORMAL: RegimeParameters(
            position_size_multiplier=Decimal("1.0"),
            stop_atr_multiplier=Decimal("1.5"),
            entry_threshold_adjustment=Decimal("0.005"),  # Standard 0.5%
            max_concurrent_trades=2,
        ),
        MarketRegime.HIGH_VOL: RegimeParameters(
            position_size_multiplier=Decimal("0.8"),
            stop_atr_multiplier=Decimal("2.0"),
            entry_threshold_adjustment=Decimal("0.008"),  # Wider 0.8%
            max_concurrent_trades=2,
        ),
        MarketRegime.CRISIS: RegimeParameters(
            position_size_multiplier=Decimal("0.5"),
            stop_atr_multiplier=Decimal("3.0"),
            entry_threshold_adjustment=Decimal("0.012"),  # Very wide 1.2%
            max_concurrent_trades=1,
        ),
    }

    def select_parameters(
        self,
        base_spec: StrategySpec,
        regime: MarketRegime,
    ) -> RegimeParameters:
        """
        Select regime-appropriate parameters for strategy.

        Args:
            base_spec: Base strategy specification
            regime: Detected market regime

        Returns:
            RegimeParameters with adjustments for this regime
        """
        # Check if ARLF strategy
        is_arlf = (
            "arlf" in base_spec.strategy_key.lower()
            or "asian_range_limit_fade" in base_spec.strategy_key.lower()
            or "asian" in base_spec.strategy_key.lower()
        )

        if is_arlf:
            return self.ARLF_REGIME_PARAMS[regime]

        # Default regime parameters for other strategy types
        return self._get_default_regime_params(regime)

    def _get_default_regime_params(self, regime: MarketRegime) -> RegimeParameters:
        """Default regime parameters for non-ARLF strategies."""
        if regime == MarketRegime.CRISIS:
            return RegimeParameters(
                position_size_multiplier=Decimal("0.5"),
                stop_atr_multiplier=Decimal("2.5"),
                entry_threshold_adjustment=Decimal("0"),
                max_concurrent_trades=1,
            )
        elif regime == MarketRegime.HIGH_VOL:
            return RegimeParameters(
                position_size_multiplier=Decimal("0.8"),
                stop_atr_multiplier=Decimal("1.8"),
                entry_threshold_adjustment=Decimal("0"),
                max_concurrent_trades=2,
            )
        else:
            # LOW_VOL and NORMAL use same defaults for non-ARLF
            return RegimeParameters(
                position_size_multiplier=Decimal("1.0"),
                stop_atr_multiplier=Decimal("1.5"),
                entry_threshold_adjustment=Decimal("0"),
                max_concurrent_trades=2,
            )
