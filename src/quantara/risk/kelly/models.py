"""Domain models and data contracts for Quantara Kelly Criterion Engine (ADR-12, ADR-18)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Sequence

from quantara.market_data import _as_decimal

__all__ = [
    "KellyConfidenceStatus",
    "KellySizingModel",
    "KellyCalculationRequest",
    "KellyCalculationResult",
    "PositionSizingRequest",
    "PositionSizingResult",
]


class KellyConfidenceStatus(StrEnum):
    """Statistical confidence assessment status for Kelly edge calculation."""

    QUALIFIED = "QUALIFIED"
    INSUFFICIENT_SAMPLE = "INSUFFICIENT_SAMPLE"
    NEGATIVE_EDGE = "NEGATIVE_EDGE"
    ZERO_ALLOCATION = "ZERO_ALLOCATION"
    POOR_CALIBRATION = "POOR_CALIBRATION"
    INVALID_PAYOFF = "INVALID_PAYOFF"


class KellySizingModel(StrEnum):
    """Mathematical formulation of Kelly allocation."""

    BINARY_KELLY = "binary_kelly"
    FRACTIONAL_KELLY = "fractional_kelly"
    EMPIRICAL_LOG_UTILITY = "empirical_log_utility"


@dataclass(frozen=True)
class KellyCalculationRequest:
    """Input parameters for theoretical and uncertainty-aware Kelly evaluation."""

    strategy_id: str
    win_probability: Decimal
    net_reward_risk: Decimal
    sample_size: int
    fractional_multiplier: Decimal = Decimal("0.25")  # Default to Quarter-Kelly
    confidence_z: Decimal = Decimal("1.96")  # 95% confidence interval
    min_effective_sample_size: int = 30
    trade_returns: Sequence[Decimal] | None = None
    setup_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "win_probability", _as_decimal(self.win_probability, field_name="win_probability")
        )
        object.__setattr__(
            self, "net_reward_risk", _as_decimal(self.net_reward_risk, field_name="net_reward_risk")
        )
        object.__setattr__(
            self,
            "fractional_multiplier",
            _as_decimal(self.fractional_multiplier, field_name="fractional_multiplier"),
        )
        object.__setattr__(
            self, "confidence_z", _as_decimal(self.confidence_z, field_name="confidence_z")
        )
        if self.sample_size < 0:
            raise ValueError("sample_size cannot be negative")
        if self.fractional_multiplier <= Decimal("0") or self.fractional_multiplier > Decimal("1.0"):
            raise ValueError("fractional_multiplier must be in interval (0.0, 1.0]")


@dataclass(frozen=True)
class KellyCalculationResult:
    """Deterministic output emitted by the Kelly Calculation Engine."""

    strategy_id: str
    has_edge: bool
    raw_kelly_fraction: Decimal
    conservative_win_probability: Decimal
    applied_fractional_multiplier: Decimal
    proposed_risk_fraction: Decimal
    confidence_status: KellyConfidenceStatus
    sample_size: int
    rejection_reason: str | None = None
    setup_id: str | None = None
    estimator_version: str = "kelly.v1.0"


@dataclass(frozen=True)
class PositionSizingRequest:
    """Broker-level translation request from risk fraction to concrete volume/lots."""

    account_equity: Decimal
    risk_fraction: Decimal
    entry_price: Decimal
    stop_loss_price: Decimal
    tick_size: Decimal
    tick_value: Decimal
    lot_step: Decimal
    min_lot: Decimal
    max_lot: Decimal
    contract_size: Decimal = Decimal("1.0")

    def __post_init__(self) -> None:
        for fld in (
            "account_equity",
            "risk_fraction",
            "entry_price",
            "stop_loss_price",
            "tick_size",
            "tick_value",
            "lot_step",
            "min_lot",
            "max_lot",
            "contract_size",
        ):
            object.__setattr__(self, fld, _as_decimal(getattr(self, fld), field_name=fld))

        if self.account_equity <= Decimal("0"):
            raise ValueError("account_equity must be strictly positive")
        if self.risk_fraction < Decimal("0"):
            raise ValueError("risk_fraction cannot be negative")
        if self.tick_size <= Decimal("0"):
            raise ValueError("tick_size must be strictly positive")
        if self.tick_value <= Decimal("0"):
            raise ValueError("tick_value must be strictly positive")
        if self.lot_step <= Decimal("0"):
            raise ValueError("lot_step must be strictly positive")
        if self.min_lot <= Decimal("0"):
            raise ValueError("min_lot must be strictly positive")
        if self.max_lot < self.min_lot:
            raise ValueError("max_lot cannot be smaller than min_lot")


@dataclass(frozen=True)
class PositionSizingResult:
    """Exact broker lot size output respecting conservative rounding down."""

    proposed_risk_amount: Decimal
    raw_quantity: Decimal
    rounded_quantity: Decimal
    effective_risk_amount: Decimal
    effective_risk_pct: Decimal
    clamped_by_max_lot: bool
    rejected_by_min_lot: bool
    rejection_reason: str | None = None
