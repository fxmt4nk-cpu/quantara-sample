"""Position sizing models and portfolio risk constraint protocols (Phase 5, ADR-14)."""

from __future__ import annotations

from decimal import ROUND_DOWN, Decimal
from typing import Protocol

__all__ = [
    "FixedFractionalSizingModel",
    "FixedNotionalSizingModel",
    "RiskConstraintViolation",
    "RiskConstraints",
    "SizingModel",
    "VolatilityTargetedSizingModel",
]


class RiskConstraintViolation(Exception):
    """Raised when portfolio risk limit or circuit breaker is breached."""


class SizingModel(Protocol):
    """Protocol for calculating order quantity based on account equity and market volatility."""

    def calculate_qty(
        self,
        equity: Decimal,
        close_price: Decimal,
        step_size: Decimal,
        atr: Decimal | None = None,
    ) -> Decimal: ...


class FixedFractionalSizingModel(SizingModel):
    """Risk a fixed fraction of total account equity per position."""

    def __init__(self, risk_fraction: Decimal = Decimal("0.01")) -> None:
        if risk_fraction <= Decimal("0") or risk_fraction > Decimal("0.2"):
            raise ValueError("risk_fraction must be between 0 and 0.2 (max 20%)")
        self.risk_fraction = risk_fraction

    def calculate_qty(
        self,
        equity: Decimal,
        close_price: Decimal,
        step_size: Decimal,
        atr: Decimal | None = None,
    ) -> Decimal:
        if close_price <= Decimal("0") or equity <= Decimal("0"):
            return Decimal("0")
        target_notional = equity * self.risk_fraction
        raw_qty = target_notional / close_price
        if step_size > Decimal("0"):
            return (raw_qty / step_size).to_integral_value(rounding=ROUND_DOWN) * step_size
        return raw_qty


class FixedNotionalSizingModel(SizingModel):
    """Allocate a fixed dollar/quote amount per position."""

    def __init__(self, fixed_notional: Decimal = Decimal("1000.0")) -> None:
        if fixed_notional <= Decimal("0"):
            raise ValueError("fixed_notional must be positive")
        self.fixed_notional = fixed_notional

    def calculate_qty(
        self,
        equity: Decimal,
        close_price: Decimal,
        step_size: Decimal,
        atr: Decimal | None = None,
    ) -> Decimal:
        if close_price <= Decimal("0") or equity < self.fixed_notional:
            return Decimal("0")
        raw_qty = self.fixed_notional / close_price
        if step_size > Decimal("0"):
            return (raw_qty / step_size).to_integral_value(rounding=ROUND_DOWN) * step_size
        return raw_qty


class VolatilityTargetedSizingModel(SizingModel):
    """Size position such that 1x ATR move equals target dollar risk."""

    def __init__(
        self,
        target_risk_fraction: Decimal = Decimal("0.01"),
        atr_multiplier: Decimal = Decimal("2.0"),
    ) -> None:
        if target_risk_fraction <= Decimal("0") or target_risk_fraction > Decimal("0.05"):
            raise ValueError("target_risk_fraction must be between 0 and 0.05")
        if atr_multiplier <= Decimal("0"):
            raise ValueError("atr_multiplier must be positive")
        self.target_risk_fraction = target_risk_fraction
        self.atr_multiplier = atr_multiplier

    def calculate_qty(
        self,
        equity: Decimal,
        close_price: Decimal,
        step_size: Decimal,
        atr: Decimal | None = None,
    ) -> Decimal:
        if (
            close_price <= Decimal("0")
            or equity <= Decimal("0")
            or atr is None
            or atr <= Decimal("0")
        ):
            return Decimal("0")

        risk_dollars = equity * self.target_risk_fraction
        risk_per_unit = atr * self.atr_multiplier
        if risk_per_unit <= Decimal("0"):
            return Decimal("0")

        raw_qty = risk_dollars / risk_per_unit
        # Safety cap: Notional cannot exceed 100% of equity
        max_qty = equity / close_price
        if raw_qty > max_qty:
            raw_qty = max_qty

        if step_size > Decimal("0"):
            return (raw_qty / step_size).to_integral_value(rounding=ROUND_DOWN) * step_size
        return raw_qty


class RiskConstraints:
    """Enforces deterministic portfolio risk limits and STOP NEW RISK circuit breakers."""

    def __init__(
        self,
        max_drawdown_pct: Decimal = Decimal("15.0"),
        daily_loss_limit_pct: Decimal = Decimal("3.0"),
        max_leverage: Decimal = Decimal("2.0"),
    ) -> None:
        self.max_drawdown_pct = max_drawdown_pct
        self.daily_loss_limit_pct = daily_loss_limit_pct
        self.max_leverage = max_leverage

    def validate_new_order(
        self,
        current_equity: Decimal,
        peak_equity: Decimal,
        daily_start_equity: Decimal,
        proposed_notional: Decimal,
    ) -> bool:
        """Validate if new risk is permitted. Return False to STOP NEW RISK."""
        if peak_equity > Decimal("0"):
            current_dd_pct = ((peak_equity - current_equity) / peak_equity) * Decimal("100")
            if current_dd_pct >= self.max_drawdown_pct:
                return False  # Max drawdown circuit breaker tripped

        if daily_start_equity > Decimal("0"):
            daily_loss_pct = ((daily_start_equity - current_equity) / daily_start_equity) * Decimal(
                "100"
            )
            if daily_loss_pct >= self.daily_loss_limit_pct:
                return False  # Daily loss circuit breaker tripped

        return not (
            current_equity > Decimal("0")
            and (proposed_notional / current_equity) > self.max_leverage
        )
