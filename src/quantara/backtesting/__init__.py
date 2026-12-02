"""Backtesting package exports (Milestone M2 & M3)."""

from __future__ import annotations

from quantara.backtesting.calendar import (
    MarketSessionType,
    SessionSchedule,
    TradingSessionEvaluator,
)
from quantara.backtesting.costs import (
    FinancingCostModel,
    SessionAwareCostProfile,
    TieredCommissionCostProfile,
)
from quantara.backtesting.engine import (
    AuthoritativeSimulator,
    BacktestEngine,
    compute_metrics,
    prepare_feature_cache,
)
from quantara.backtesting.sizing import (
    FixedFractionalSizingModel,
    FixedNotionalSizingModel,
    RiskConstraints,
    RiskConstraintViolation,
    SizingModel,
    VolatilityTargetedSizingModel,
)
from quantara.backtesting.types import (
    CostModel,
    ExecutionCost,
    FillEvent,
    IntrabarPolicy,
    OrderSide,
    OrderType,
    PositionSide,
    PositionState,
    SimulationAccount,
    SimulationMetrics,
    SimulationResult,
    StaticCostProfile,
)

__all__ = [
    "AuthoritativeSimulator",
    "BacktestEngine",
    "CostModel",
    "ExecutionCost",
    "FillEvent",
    "FinancingCostModel",
    "FixedFractionalSizingModel",
    "FixedNotionalSizingModel",
    "IntrabarPolicy",
    "MarketSessionType",
    "OrderSide",
    "OrderType",
    "PositionSide",
    "PositionState",
    "RiskConstraintViolation",
    "RiskConstraints",
    "SessionAwareCostProfile",
    "SessionSchedule",
    "SimulationAccount",
    "SimulationMetrics",
    "SimulationResult",
    "SizingModel",
    "StaticCostProfile",
    "TieredCommissionCostProfile",
    "TradingSessionEvaluator",
    "VolatilityTargetedSizingModel",
    "compute_metrics",
    "prepare_feature_cache",
]
