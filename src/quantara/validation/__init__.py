"""Quantara Validation subsystem (Phase 5, ADR-13)."""

from __future__ import annotations

from quantara.validation.canaries import IntegrityLeakageCanaryError, run_cut_point_canaries
from quantara.validation.cost_stress import evaluate_cost_stress
from quantara.validation.ledger import LineageMultiplicityTracker
from quantara.validation.neighborhood import evaluate_neighborhood_plateau
from quantara.validation.orchestrator import (
    WalkForwardOrchestrator,
    apply_parameters_to_spec,
)
from quantara.validation.partitioning import generate_purged_wfo_folds, slice_candles_by_range
from quantara.validation.placebo import evaluate_placebo_suite
from quantara.validation.robustness_types import (
    CanaryCheckResult,
    CostStressResult,
    NeighborhoodPlateauResult,
    PlaceboSuiteResult,
    RobustnessReport,
    StressMultiplier,
)
from quantara.validation.statistics import (
    CSCVResult,
    DSRResult,
    SQNResult,
    calculate_cscv_pbo,
    calculate_deflated_sharpe,
    calculate_dsr,
    calculate_moments,
    calculate_sharpe_confidence_lower,
    calculate_sqn,
    classify_sqn_rating,
)
from quantara.validation.types import (
    CandidateEvaluation,
    FoldPartition,
    LineageLedger,
    LineageRunRecord,
    ParameterRange,
    PartitionType,
    SearchSpace,
    ValidationPlan,
    WFOResult,
)

__all__ = [
    "CSCVResult",
    "CanaryCheckResult",
    "CandidateEvaluation",
    "CostStressResult",
    "DSRResult",
    "FoldPartition",
    "IntegrityLeakageCanaryError",
    "LineageLedger",
    "LineageMultiplicityTracker",
    "LineageRunRecord",
    "NeighborhoodPlateauResult",
    "ParameterRange",
    "PartitionType",
    "PlaceboSuiteResult",
    "RobustnessReport",
    "SQNResult",
    "SearchSpace",
    "StressMultiplier",
    "ValidationPlan",
    "WFOResult",
    "WalkForwardOrchestrator",
    "apply_parameters_to_spec",
    "calculate_cscv_pbo",
    "calculate_deflated_sharpe",
    "calculate_dsr",
    "calculate_moments",
    "calculate_sharpe_confidence_lower",
    "calculate_sqn",
    "classify_sqn_rating",
    "evaluate_cost_stress",
    "evaluate_neighborhood_plateau",
    "evaluate_placebo_suite",
    "generate_purged_wfo_folds",
    "run_cut_point_canaries",
    "slice_candles_by_range",
]
