"""Robustness models, parameter neighborhood, stress testing, and placebo suite (ADR-13)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

__all__ = [
    "CanaryCheckResult",
    "CostStressResult",
    "NeighborhoodPlateauResult",
    "PlaceboSuiteResult",
    "RobustnessReport",
    "StressMultiplier",
]


class StressMultiplier(StrEnum):
    BASE_1X = "1.0"
    STRESS_1_5X = "1.5"
    STRESS_2X = "2.0"
    STRESS_3X = "3.0"


@dataclass(frozen=True, slots=True)
class NeighborhoodPlateauResult:
    """Evaluation of parameter neighborhood stability (plateau vs cliff)."""

    parameter_name: str
    base_value: str
    tested_values: tuple[str, ...]
    neighbor_sharpes: tuple[Decimal, ...]
    is_plateau: bool  # True if performance degrades smoothly without cliffs
    cliff_drop_pct: Decimal  # Max drop between adjacent points
    reason: str | None = None  # Rejection reason: "NON_PROFITABLE_BASELINE", "INSUFFICIENT_TRADES", None if passed

    def __post_init__(self) -> None:
        if not self.tested_values:
            raise ValueError("tested_values cannot be empty")


@dataclass(frozen=True, slots=True)
class CostStressResult:
    """Performance decay under execution cost and slippage stress multipliers."""

    multiplier: Decimal
    net_pnl: Decimal
    total_return_pct: Decimal
    sharpe_ratio: Decimal
    is_profitable: bool
    expectancy: Decimal = Decimal("0")

    def __post_init__(self) -> None:
        if self.expectancy == Decimal("0") and self.net_pnl != Decimal("0"):
            object.__setattr__(self, "expectancy", self.net_pnl)


@dataclass(frozen=True, slots=True)
class PlaceboSuiteResult:
    """1,000-run Placebo test results (circular block shifts and matched random entry)."""

    num_trials: int  # Exactly 1,000
    strategy_net_expectancy: Decimal
    placebo_net_expectancies: tuple[Decimal, ...]
    percentile_rank: Decimal  # Fraction of placebo runs strategy beats
    p_value: Decimal  # 1 - percentile_rank
    passes_placebo: bool  # True if percentile_rank >= 0.95 (p_value <= 0.05)


@dataclass(frozen=True, slots=True)
class CanaryCheckResult:
    """Observable state verification across K=5 random cut-points (AM7)."""

    cut_timestamps_ns: tuple[int, ...]
    all_matched: bool
    state_divergence_details: str | None = None


@dataclass(frozen=True, slots=True)
class RobustnessReport:
    """Aggregated robustness verification report for candidate promotion."""

    strategy_id: str
    neighborhood_plateau: tuple[NeighborhoodPlateauResult, ...]
    cost_stress: tuple[CostStressResult, ...]
    placebo: PlaceboSuiteResult
    canary: CanaryCheckResult
    passes_all_robustness: bool
