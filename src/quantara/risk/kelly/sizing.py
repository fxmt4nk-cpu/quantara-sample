"""Broker-specific position sizing and conservative volume quantization (ADR-12, ADR-18)."""

from __future__ import annotations

from decimal import Decimal, ROUND_DOWN

from quantara.market_data import _as_decimal
from quantara.risk.kelly.models import PositionSizingRequest, PositionSizingResult

__all__ = ["calculate_position_size"]


def calculate_position_size(request: PositionSizingRequest) -> PositionSizingResult:
    """Translate risk fraction and trade geometry into exact broker lots.

    Enforces strict ROUND_DOWN quantization to guarantee actual executed dollar risk
    never exceeds the approved risk budget.
    """
    proposed_risk_amount = request.account_equity * request.risk_fraction
    price_diff = abs(request.entry_price - request.stop_loss_price)

    if price_diff <= Decimal("0.0"):
        return PositionSizingResult(
            proposed_risk_amount=proposed_risk_amount,
            raw_quantity=Decimal("0.0"),
            rounded_quantity=Decimal("0.0"),
            effective_risk_amount=Decimal("0.0"),
            effective_risk_pct=Decimal("0.0"),
            clamped_by_max_lot=False,
            rejected_by_min_lot=True,
            rejection_reason="Stop loss price cannot equal entry price (zero stop distance)",
        )

    # Calculate stop distance in terms of ticks
    stop_ticks = price_diff / request.tick_size
    risk_per_unit = stop_ticks * request.tick_value * request.contract_size

    if risk_per_unit <= Decimal("0.0"):
        return PositionSizingResult(
            proposed_risk_amount=proposed_risk_amount,
            raw_quantity=Decimal("0.0"),
            rounded_quantity=Decimal("0.0"),
            effective_risk_amount=Decimal("0.0"),
            effective_risk_pct=Decimal("0.0"),
            clamped_by_max_lot=False,
            rejected_by_min_lot=True,
            rejection_reason="Risk per unit calculated as non-positive",
        )

    raw_quantity = proposed_risk_amount / risk_per_unit

    # Conservative quantization: round DOWN to nearest permitted lot step
    # Example: raw = 0.128, step = 0.01 => 0.12 (never 0.13)
    steps = (raw_quantity / request.lot_step).quantize(Decimal("1"), rounding=ROUND_DOWN)
    rounded_quantity = steps * request.lot_step

    clamped_by_max = False
    rejected_by_min = False
    rejection_reason = None

    if rounded_quantity < request.min_lot:
        rounded_quantity = Decimal("0.0")
        rejected_by_min = True
        rejection_reason = (
            f"Calculated size {raw_quantity:.4f} is below minimum broker lot size {request.min_lot}"
        )
    elif rounded_quantity > request.max_lot:
        rounded_quantity = request.max_lot
        clamped_by_max = True

    effective_risk_amount = rounded_quantity * risk_per_unit
    effective_risk_pct = (
        effective_risk_amount / request.account_equity
        if request.account_equity > Decimal("0.0")
        else Decimal("0.0")
    )

    return PositionSizingResult(
        proposed_risk_amount=proposed_risk_amount,
        raw_quantity=raw_quantity,
        rounded_quantity=rounded_quantity,
        effective_risk_amount=effective_risk_amount,
        effective_risk_pct=effective_risk_pct,
        clamped_by_max_lot=clamped_by_max,
        rejected_by_min_lot=rejected_by_min,
        rejection_reason=rejection_reason,
    )
