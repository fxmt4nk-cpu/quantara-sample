"""Quantara Portfolio Optimization & Multi-Asset Risk Parity Module (Phase 8)."""

from quantara.portfolio.dual_momentum import (
    DualMomentumAllocationResult,
    DualMomentumAllocator,
    DualMomentumAssetScore,
)
from quantara.portfolio.risk_parity import (
    MultiAssetRiskParityEngine,
    RiskParityAllocation,
)

__all__ = [
    "DualMomentumAllocationResult",
    "DualMomentumAllocator",
    "DualMomentumAssetScore",
    "MultiAssetRiskParityEngine",
    "RiskParityAllocation",
]
