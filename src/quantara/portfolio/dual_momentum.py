"""Dual Momentum Multi-Asset Capital Allocator (Phase 8 / Antonacci Framework).

Combines:
1. Relative Momentum (cross-sectional ranking across eligible multi-asset universe).
2. Absolute Momentum (time-series hurdle against risk-free / cash benchmark).
3. Defensive capital preservation: shifts capital to cash when momentum is negative.
4. Non-negotiable asset constraint: strictly prohibits SOL/USD and SOLUSDT.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Mapping, Sequence

logger = logging.getLogger("quantara.portfolio.dual_momentum")

__all__ = [
    "DualMomentumAllocationResult",
    "DualMomentumAssetScore",
    "DualMomentumAllocator",
    "validate_asset_allowed",
    "PROHIBITED_SYMBOLS",
]

PROHIBITED_SYMBOLS = frozenset({"SOL/USD", "SOLUSDT", "SOL_USD", "SOLUSD"})


def validate_asset_allowed(symbol: str) -> None:
    """Strictly assert asset is permitted in Quantara (prohibiting SOL)."""
    norm = symbol.upper().replace("-", "").strip()
    if norm in PROHIBITED_SYMBOLS or "SOL" in norm:
        raise ValueError(f"CRITICAL: Symbol '{symbol}' is strictly prohibited in Quantara.")


@dataclass(frozen=True, slots=True)
class DualMomentumAssetScore:
    """Evaluation score for a single instrument under Dual Momentum."""

    symbol: str
    trailing_return: Decimal
    hurdle_rate: Decimal
    passes_absolute_momentum: bool  # trailing_return > hurdle_rate
    rank: int                       # 1 = best performer


@dataclass(frozen=True, slots=True)
class DualMomentumAllocationResult:
    """Optimal portfolio weight distribution derived from Dual Momentum."""

    asset_scores: tuple[DualMomentumAssetScore, ...]
    weights: Mapping[str, Decimal]       # Normalised weights summing to 1.0
    cash_weight: Decimal                # Defensive cash portion
    active_assets_count: int


class DualMomentumAllocator:
    """Gary Antonacci Dual Momentum Portfolio Allocator."""

    def __init__(
        self,
        hurdle_rate: Decimal = Decimal("0.0"),
        top_k: int = 3,
        cash_symbol: str = "USD_CASH",
    ) -> None:
        if top_k <= 0:
            raise ValueError("top_k must be a positive integer")
        self.hurdle_rate = hurdle_rate
        self.top_k = top_k
        self.cash_symbol = cash_symbol

    def allocate(
        self,
        asset_returns: Mapping[str, Decimal | float | str],
    ) -> DualMomentumAllocationResult:
        """Calculate dual momentum rankings and target capital weights.

        Args:
            asset_returns: Mapping of symbol to trailing return (e.g. 30d/90d return).

        Returns:
            DualMomentumAllocationResult with normalized weights and defensive cash allocation.
        """
        if not asset_returns:
            return DualMomentumAllocationResult(
                asset_scores=(),
                weights={self.cash_symbol: Decimal("1.0000")},
                cash_weight=Decimal("1.0000"),
                active_assets_count=0,
            )

        # 1. Validate universe and parse returns
        parsed: dict[str, Decimal] = {}
        for sym, ret in asset_returns.items():
            validate_asset_allowed(sym)
            parsed[sym] = Decimal(str(ret))

        # 2. Sort by relative momentum (descending returns)
        sorted_assets = sorted(parsed.items(), key=lambda item: item[1], reverse=True)

        # 3. Evaluate absolute momentum hurdle & assign ranks
        scores: list[DualMomentumAssetScore] = []
        qualified: list[str] = []

        for rank, (sym, ret) in enumerate(sorted_assets, start=1):
            passes_abs = ret > self.hurdle_rate
            scores.append(
                DualMomentumAssetScore(
                    symbol=sym,
                    trailing_return=ret,
                    hurdle_rate=self.hurdle_rate,
                    passes_absolute_momentum=passes_abs,
                    rank=rank,
                )
            )
            if passes_abs and len(qualified) < self.top_k:
                qualified.append(sym)

        # 4. Allocate weights among qualified top-k assets
        weights: dict[str, Decimal] = {}
        if qualified:
            # Equal-weight the qualified top-k survivors, or assign relative proportion
            weight_per_asset = (Decimal("1.0") / Decimal(len(qualified))).quantize(Decimal("0.0001"))
            # If fewer than top_k pass absolute momentum, remaining goes to cash
            allocated_total = Decimal("0")
            for sym in qualified:
                weights[sym] = weight_per_asset
                allocated_total += weight_per_asset

            cash_allocation = max(Decimal("0.0"), Decimal("1.0") - allocated_total)
            weights[self.cash_symbol] = cash_allocation.quantize(Decimal("0.0001"))
        else:
            # Complete risk-off: 100% defensive cash allocation
            weights[self.cash_symbol] = Decimal("1.0000")

        return DualMomentumAllocationResult(
            asset_scores=tuple(scores),
            weights=weights,
            cash_weight=weights.get(self.cash_symbol, Decimal("0.0")),
            active_assets_count=len(qualified),
        )
