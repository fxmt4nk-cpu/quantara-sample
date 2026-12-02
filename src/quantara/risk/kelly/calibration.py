"""Statistical calibration and uncertainty-aware estimators for Kelly Criterion (ADR-12)."""

from __future__ import annotations

from decimal import Decimal

from quantara.market_data import _as_decimal

__all__ = [
    "calculate_conservative_probability",
    "calculate_wilson_lower_bound",
    "calculate_laplace_smoothed_probability",
]


def calculate_conservative_probability(
    win_probability: Decimal,
    sample_size: int,
    confidence_z: Decimal = Decimal("1.96"),
) -> Decimal:
    """Calculate lower-bound probability penalized by standard binomial error.

    p_conservative = max(0, p - z * sqrt(p * (1 - p) / N))
    """
    p = _as_decimal(win_probability, field_name="win_probability")
    z = _as_decimal(confidence_z, field_name="confidence_z")

    if sample_size <= 0:
        return Decimal("0.0")

    if p <= Decimal("0.0"):
        return Decimal("0.0")
    if p >= Decimal("1.0"):
        return Decimal("1.0")

    n_dec = Decimal(str(sample_size))
    variance = (p * (Decimal("1.0") - p)) / n_dec
    std_error = variance.sqrt()
    discount = z * std_error
    conservative_p = p - discount

    return max(Decimal("0.0"), min(p, conservative_p))


def calculate_wilson_lower_bound(
    win_probability: Decimal,
    sample_size: int,
    confidence_z: Decimal = Decimal("1.96"),
) -> Decimal:
    """Calculate the Wilson score interval lower bound.

    Provides asymmetric, mathematically grounded uncertainty discounting for small and moderate N.
    """
    p = _as_decimal(win_probability, field_name="win_probability")
    z = _as_decimal(confidence_z, field_name="confidence_z")

    if sample_size <= 0:
        return Decimal("0.0")

    if p <= Decimal("0.0"):
        return Decimal("0.0")
    if p >= Decimal("1.0"):
        return Decimal("1.0")

    n = Decimal(str(sample_size))
    z2 = z * z
    denom = Decimal("1.0") + (z2 / n)

    center = p + (z2 / (Decimal("2.0") * n))
    radicand = ((p * (Decimal("1.0") - p)) / n) + (z2 / (Decimal("4.0") * (n * n)))
    spread = z * radicand.sqrt()

    lower = (center - spread) / denom
    return max(Decimal("0.0"), min(p, lower))


def calculate_laplace_smoothed_probability(
    wins: int,
    total_trades: int,
) -> Decimal:
    """Apply Laplace (rule of succession) smoothing to pull sparse samples toward a 50% prior."""
    if total_trades < 0 or wins < 0 or wins > total_trades:
        raise ValueError("Invalid wins or total_trades counts")

    w_dec = Decimal(str(wins)) + Decimal("1.0")
    n_dec = Decimal(str(total_trades)) + Decimal("2.0")
    return w_dec / n_dec
