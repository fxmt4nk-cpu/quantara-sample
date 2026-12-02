"""Quantara Adaptive Kelly Criterion Subsystem (ADR-12, ADR-18).

Provides uncertainty-aware Kelly edge evaluation, fractional scaling,
empirical log-utility optimization, and broker-calibrated position sizing.
"""

from quantara.risk.kelly.calibration import (
    calculate_conservative_probability,
    calculate_laplace_smoothed_probability,
    calculate_wilson_lower_bound,
)
from quantara.risk.kelly.covariance import (
    JointKellyAllocationRequest,
    JointKellyAllocationResult,
    JointKellyEngine,
)
from quantara.risk.kelly.engine import (
    KellyEngine,
    calculate_binary_kelly,
    optimize_log_utility,
)
from quantara.risk.kelly.models import (
    KellyCalculationRequest,
    KellyCalculationResult,
    KellyConfidenceStatus,
    KellySizingModel,
    PositionSizingRequest,
    PositionSizingResult,
)
from quantara.risk.kelly.sizing import calculate_position_size

__all__ = [
    "KellyConfidenceStatus",
    "KellySizingModel",
    "KellyCalculationRequest",
    "KellyCalculationResult",
    "PositionSizingRequest",
    "PositionSizingResult",
    "JointKellyAllocationRequest",
    "JointKellyAllocationResult",
    "JointKellyEngine",
    "calculate_conservative_probability",
    "calculate_wilson_lower_bound",
    "calculate_laplace_smoothed_probability",
    "calculate_binary_kelly",
    "optimize_log_utility",
    "calculate_position_size",
    "KellyEngine",
]
