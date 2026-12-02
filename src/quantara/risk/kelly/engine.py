"""Deterministic Kelly Calculation Engine (Phase 8, ADR-12, ADR-18).

Implements binary Kelly, fractional Kelly, uncertainty-aware discounting,
and empirical log-utility optimization for variable trade return series.
"""

from __future__ import annotations

import math
from decimal import Decimal
from typing import Sequence

from quantara.market_data import _as_decimal
from quantara.risk.kelly.calibration import (
    calculate_conservative_probability,
    calculate_wilson_lower_bound,
)
from quantara.risk.kelly.models import (
    KellyCalculationRequest,
    KellyCalculationResult,
    KellyConfidenceStatus,
)

__all__ = [
    "calculate_binary_kelly",
    "optimize_log_utility",
    "KellyEngine",
]


def calculate_binary_kelly(
    win_probability: Decimal,
    net_reward_risk: Decimal,
) -> Decimal:
    """Compute standard binary Kelly fraction: f* = p - (1 - p) / b.

    Parameters:
        win_probability: Estimated probability of a winning trade (0.0 to 1.0)
        net_reward_risk: Net payoff ratio (Avg Win $ / Avg Loss $)

    Returns:
        f*: Optimal fraction of bankroll (positive if edge exists, negative/zero otherwise)
    """
    p = _as_decimal(win_probability, field_name="win_probability")
    b = _as_decimal(net_reward_risk, field_name="net_reward_risk")

    if b <= Decimal("0.0"):
        return Decimal("0.0")
    if p <= Decimal("0.0"):
        return Decimal("0.0")
    if p >= Decimal("1.0"):
        return Decimal("1.0")

    q = Decimal("1.0") - p
    f_star = p - (q / b)
    return f_star


def optimize_log_utility(
    trade_returns: Sequence[Decimal],
    max_risk_bound: Decimal = Decimal("0.20"),
    tolerance: Decimal = Decimal("1e-6"),
) -> Decimal:
    """Numerically maximize the empirical log-growth rate: G(f) = (1/N) * sum(ln(1 + f * r_i)).

    Uses bounded golden-section search to find f in [0, f_max].
    Guarantees 1 + f * r_i > 0 for all observations.
    """
    if not trade_returns:
        return Decimal("0.0")

    # Filter out exact zero returns
    valid_returns = [r for r in trade_returns if r != Decimal("0.0")]
    if not valid_returns:
        return Decimal("0.0")

    # Find worst loss to establish theoretical mathematical ruin ceiling
    worst_loss = min(valid_returns)
    if worst_loss < Decimal("0.0"):
        # Must have 1 + f * worst_loss > 0 => f < 1 / |worst_loss|
        ruin_bound = (Decimal("0.99") / abs(worst_loss))
        upper_bound = min(max_risk_bound, ruin_bound)
    else:
        upper_bound = max_risk_bound

    if upper_bound <= Decimal("0.0"):
        return Decimal("0.0")

    # Objective function: expected log-growth rate
    def growth_rate(f_val: float) -> float:
        total = 0.0
        for r in valid_returns:
            term = 1.0 + f_val * float(r)
            if term <= 0.0:
                return -float("inf")
            total += math.log(term)
        return total / len(valid_returns)

    # Golden section search over [0.0, float(upper_bound)]
    a = 0.0
    b = float(upper_bound)
    invphi = (math.sqrt(5.0) - 1.0) / 2.0  # 0.6180339887...
    invphi2 = (3.0 - math.sqrt(5.0)) / 2.0  # 0.3819660112...

    h = b - a
    tol = float(tolerance)
    if h <= tol:
        return Decimal("0.0")

    n_iter = int(math.ceil(math.log(tol / h) / math.log(invphi)))
    c = a + invphi2 * h
    d = a + invphi * h
    yc = growth_rate(c)
    yd = growth_rate(d)

    for _ in range(n_iter):
        if yc > yd:
            b = d
            d = c
            yd = yc
            h = invphi * h
            c = a + invphi2 * h
            yc = growth_rate(c)
        else:
            a = c
            c = d
            yc = yd
            h = invphi * h
            d = a + invphi * h
            yd = growth_rate(d)

    opt_f = (a + b) / 2.0

    # If the optimal growth rate is not positive, zero edge
    if growth_rate(opt_f) <= 0.0:
        return Decimal("0.0")

    return Decimal(f"{opt_f:.6f}")


class KellyEngine:
    """Deterministic Kelly Criterion Engine providing uncertainty-discounted risk proposals."""

    def __init__(self, default_fractional_multiplier: Decimal = Decimal("0.25")) -> None:
        self.default_fractional_multiplier = _as_decimal(
            default_fractional_multiplier, field_name="default_fractional_multiplier"
        )

    def evaluate(self, request: KellyCalculationRequest) -> KellyCalculationResult:
        """Evaluate Kelly risk proposal from statistical edge metrics."""
        # 1. Validate Net Payoff
        if request.net_reward_risk <= Decimal("0.0"):
            return KellyCalculationResult(
                strategy_id=request.strategy_id,
                has_edge=False,
                raw_kelly_fraction=Decimal("0.0"),
                conservative_win_probability=Decimal("0.0"),
                applied_fractional_multiplier=request.fractional_multiplier,
                proposed_risk_fraction=Decimal("0.0"),
                confidence_status=KellyConfidenceStatus.INVALID_PAYOFF,
                sample_size=request.sample_size,
                rejection_reason="Net payoff ratio must be strictly positive",
                setup_id=request.setup_id,
            )

        # 2. Check Effective Sample Size
        if request.sample_size < request.min_effective_sample_size:
            return KellyCalculationResult(
                strategy_id=request.strategy_id,
                has_edge=False,
                raw_kelly_fraction=Decimal("0.0"),
                conservative_win_probability=Decimal("0.0"),
                applied_fractional_multiplier=request.fractional_multiplier,
                proposed_risk_fraction=Decimal("0.0"),
                confidence_status=KellyConfidenceStatus.INSUFFICIENT_SAMPLE,
                sample_size=request.sample_size,
                rejection_reason=(
                    f"Sample size {request.sample_size} below minimum threshold "
                    f"{request.min_effective_sample_size}"
                ),
                setup_id=request.setup_id,
            )

        # 3. Compute Raw Theoretical Kelly
        raw_kelly = calculate_binary_kelly(
            win_probability=request.win_probability,
            net_reward_risk=request.net_reward_risk,
        )

        if raw_kelly <= Decimal("0.0"):
            return KellyCalculationResult(
                strategy_id=request.strategy_id,
                has_edge=False,
                raw_kelly_fraction=raw_kelly,
                conservative_win_probability=request.win_probability,
                applied_fractional_multiplier=request.fractional_multiplier,
                proposed_risk_fraction=Decimal("0.0"),
                confidence_status=KellyConfidenceStatus.NEGATIVE_EDGE,
                sample_size=request.sample_size,
                rejection_reason="Raw theoretical Kelly fraction is non-positive (no statistical edge)",
                setup_id=request.setup_id,
            )

        # 4. Uncertainty Discounting (Wilson Score Lower Bound)
        conservative_p = calculate_wilson_lower_bound(
            win_probability=request.win_probability,
            sample_size=request.sample_size,
            confidence_z=request.confidence_z,
        )

        conservative_kelly = calculate_binary_kelly(
            win_probability=conservative_p,
            net_reward_risk=request.net_reward_risk,
        )

        if conservative_kelly <= Decimal("0.0"):
            return KellyCalculationResult(
                strategy_id=request.strategy_id,
                has_edge=False,
                raw_kelly_fraction=raw_kelly,
                conservative_win_probability=conservative_p,
                applied_fractional_multiplier=request.fractional_multiplier,
                proposed_risk_fraction=Decimal("0.0"),
                confidence_status=KellyConfidenceStatus.ZERO_ALLOCATION,
                sample_size=request.sample_size,
                rejection_reason=(
                    f"Conservative win probability {conservative_p:.4f} after uncertainty discount "
                    f"yields non-positive edge"
                ),
                setup_id=request.setup_id,
            )

        # 5. Apply Configured Fractional Multiplier (e.g. Quarter-Kelly)
        fractional_kelly = (conservative_kelly * request.fractional_multiplier).quantize(
            Decimal("0.000001")
        )

        return KellyCalculationResult(
            strategy_id=request.strategy_id,
            has_edge=True,
            raw_kelly_fraction=raw_kelly.quantize(Decimal("0.000001")),
            conservative_win_probability=conservative_p.quantize(Decimal("0.000001")),
            applied_fractional_multiplier=request.fractional_multiplier,
            proposed_risk_fraction=fractional_kelly,
            confidence_status=KellyConfidenceStatus.QUALIFIED,
            sample_size=request.sample_size,
            rejection_reason=None,
            setup_id=request.setup_id,
        )
