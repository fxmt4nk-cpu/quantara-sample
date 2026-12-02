"""Multi-Strategy Joint Kelly Covariance Allocator (ADR-12, ADR-18, ADR-31).

Implements continuous multi-asset Kelly optimization:
    F* = Σ^(-1) * (μ - r_f)
with:
1. Fractional Kelly scaling: F = λ * F* (typically λ = 0.25).
2. Ridge covariance regularization to guarantee numerical stability:
   Σ_reg = (1 - δ) * Σ + δ * diag(Σ).
3. Individual strategy allocation ceilings (e.g. max 20% capital per strategy).
4. Gross leverage constraints (e.g. total sum(f_i) <= 1.0).
5. Strict exclusion of prohibited instruments (SOL/USD strictly excluded).
6. Bit-exact Decimal output quantization (ADR-12 compliant).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN
from typing import Any

import numpy as np

from quantara.market_data import _as_decimal

logger = logging.getLogger("quantara.risk.kelly.covariance")

__all__ = [
    "JointKellyAllocationRequest",
    "JointKellyAllocationResult",
    "JointKellyEngine",
]

FORBIDDEN_ASSETS: frozenset[str] = frozenset({"SOLUSD", "SOLUSDT", "SOL/USD", "SOL/USDT", "SOL"})


def _validate_allowed(strategy_id: str) -> None:
    norm = strategy_id.upper().replace("/", "").replace("-", "").replace("_", "")
    for kw in FORBIDDEN_ASSETS:
        clean_kw = kw.replace("/", "")
        if clean_kw in norm:
            raise ValueError(f"Strategy '{strategy_id}' references prohibited asset '{kw}'. Strictly excluded.")


@dataclass(frozen=True)
class JointKellyAllocationRequest:
    """Inputs for joint continuous multi-strategy Kelly allocation."""

    strategy_ids: tuple[str, ...]
    expected_returns: tuple[Decimal, ...]
    covariance_matrix: tuple[tuple[Decimal, ...], ...]
    fractional_multiplier: Decimal = Decimal("0.25")
    max_individual_allocation: Decimal = Decimal("0.20")
    max_gross_leverage: Decimal = Decimal("1.00")
    shrinkage_factor: Decimal = Decimal("0.10")
    risk_free_rate: Decimal = Decimal("0.00")

    def __post_init__(self) -> None:
        k = len(self.strategy_ids)
        if k == 0:
            raise ValueError("strategy_ids cannot be empty")
        if len(self.expected_returns) != k:
            raise ValueError(f"expected_returns length ({len(self.expected_returns)}) != strategy_ids ({k})")
        if len(self.covariance_matrix) != k:
            raise ValueError(f"covariance_matrix rows ({len(self.covariance_matrix)}) != strategy_ids ({k})")

        for i, row in enumerate(self.covariance_matrix):
            if len(row) != k:
                raise ValueError(f"covariance_matrix row {i} length ({len(row)}) != strategy_ids ({k})")
            for strategy_id in self.strategy_ids:
                _validate_allowed(strategy_id)

        # Ensure all Decimals are sanitized
        for attr in (
            "fractional_multiplier",
            "max_individual_allocation",
            "max_gross_leverage",
            "shrinkage_factor",
            "risk_free_rate",
        ):
            object.__setattr__(self, attr, _as_decimal(getattr(self, attr), field_name=attr))


@dataclass(frozen=True)
class JointKellyAllocationResult:
    """Deterministic output of joint multi-strategy Kelly allocation."""

    strategy_allocations: dict[str, Decimal]
    unconstrained_kelly: dict[str, Decimal]
    gross_leverage: Decimal
    condition_number: Decimal
    shrinkage_applied: Decimal


class JointKellyEngine:
    """Continuous multi-asset Kelly covariance optimizer."""

    def calculate_joint_allocation(
        self,
        request: JointKellyAllocationRequest,
    ) -> JointKellyAllocationResult:
        """Calculate continuous joint fractional Kelly allocations across strategies."""
        k = len(request.strategy_ids)

        for s in request.strategy_ids:
            _validate_allowed(s)

        # Convert to numpy arrays for linear algebra
        mu = np.array([float(r) for r in request.expected_returns], dtype=np.float64)
        rf = float(request.risk_free_rate)
        excess_mu = mu - rf

        sigma = np.zeros((k, k), dtype=np.float64)
        for i in range(k):
            for j in range(k):
                sigma[i, j] = float(request.covariance_matrix[i][j])

        # 1. Ridge Shrinkage Regularization
        # Σ_reg = (1 - δ) * Σ + δ * diag(Σ)
        delta = float(request.shrinkage_factor)
        diag_sigma = np.diag(np.diag(sigma))
        # Fallback to identity scaling if variance is zero
        for i in range(k):
            if diag_sigma[i, i] <= 1e-12:
                diag_sigma[i, i] = 1e-4

        sigma_reg = (1.0 - delta) * sigma + delta * diag_sigma

        # Ensure symmetry
        sigma_reg = 0.5 * (sigma_reg + sigma_reg.T)

        # Add small jitter to diagonal if ill-conditioned
        cond_num = np.linalg.cond(sigma_reg)
        if cond_num > 1e6 or np.isnan(cond_num):
            sigma_reg += 1e-5 * np.eye(k)
            cond_num = np.linalg.cond(sigma_reg)

        # 2. Solve unconstrained continuous Kelly: F* = Σ_reg^(-1) * excess_mu
        try:
            f_unconstrained = np.linalg.solve(sigma_reg, excess_mu)
        except np.linalg.LinAlgError:
            # SVD pseudoinverse fallback for singular matrices
            f_unconstrained = np.linalg.pinv(sigma_reg) @ excess_mu

        frac = float(request.fractional_multiplier)
        f_scaled = frac * f_unconstrained

        # 3. Post-Processing & Boundary Clamping
        # Strategy long-only floor: f_i >= 0
        f_clamped = np.maximum(0.0, f_scaled)

        # Individual ceiling: f_i <= max_individual
        max_ind = float(request.max_individual_allocation)
        f_clamped = np.minimum(f_clamped, max_ind)

        # Gross leverage ceiling: sum(f_i) <= max_gross_leverage
        gross_sum = float(np.sum(f_clamped))
        max_gross = float(request.max_gross_leverage)
        if gross_sum > max_gross and gross_sum > 1e-8:
            scale_ratio = max_gross / gross_sum
            f_clamped *= scale_ratio

        # 4. Convert to bit-exact Decimals (ADR-12)
        allocations: dict[str, Decimal] = {}
        unconstrained: dict[str, Decimal] = {}

        quant_step = Decimal("0.0001")
        total_dec = Decimal("0")

        for idx, sid in enumerate(request.strategy_ids):
            # Quantize downward for risk safety
            raw_val = Decimal(str(round(float(f_clamped[idx]), 6)))
            quant_val = raw_val.quantize(quant_step, rounding=ROUND_DOWN)
            allocations[sid] = max(Decimal("0.0000"), quant_val)
            total_dec += allocations[sid]

            uncons_val = Decimal(str(round(float(f_unconstrained[idx]), 4)))
            unconstrained[sid] = uncons_val

        return JointKellyAllocationResult(
            strategy_allocations=allocations,
            unconstrained_kelly=unconstrained,
            gross_leverage=total_dec,
            condition_number=Decimal(str(round(float(cond_num), 2))),
            shrinkage_applied=request.shrinkage_factor,
        )

    def estimate_covariance_matrix(
        self,
        returns_history: Sequence[Sequence[Decimal | float | str]],
    ) -> tuple[tuple[Decimal, ...], ...]:
        """Compute sample covariance matrix from T x K returns series."""
        t_samples = len(returns_history)
        if t_samples < 2:
            raise ValueError(f"Need at least 2 return observations to compute covariance (got {t_samples})")

        k_assets = len(returns_history[0])
        raw_mat = np.zeros((t_samples, k_assets), dtype=np.float64)

        for t_idx, row in enumerate(returns_history):
            if len(row) != k_assets:
                raise ValueError(f"Row {t_idx} length mismatch: expected {k_assets}, got {len(row)}")
            for a_idx, val in enumerate(row):
                raw_mat[t_idx, a_idx] = float(val)

        cov_np = np.cov(raw_mat, rowvar=False)
        if k_assets == 1:
            cov_np = np.array([[float(cov_np)]])

        result: list[tuple[Decimal, ...]] = []
        for i in range(k_assets):
            row_decs = []
            for j in range(k_assets):
                dec_val = Decimal(str(round(float(cov_np[i, j]), 8)))
                row_decs.append(dec_val)
            result.append(tuple(row_decs))

        return tuple(result)
