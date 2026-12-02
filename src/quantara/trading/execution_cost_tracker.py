"""Execution Cost Tracker and Empirical Fill Feedback Engine (Phase 9, Point 4).

Tracks:
1. Expected vs. Actual Fill Price (Slippage drift).
2. Observed spread at execution time vs. model estimate.
3. Feedback into Dynamic Slippage & Cost Model (ADR-14).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from quantara.market_data import _as_decimal

logger = logging.getLogger("quantara.trading.execution_cost")

__all__ = [
    "ExecutionCostRecord",
    "ExecutionCostTracker",
]


@dataclass(frozen=True)
class ExecutionCostRecord:
    """Record of execution cost metrics for an individual trade fill."""

    strategy_id: str
    symbol: str
    order_id: str
    side: str
    expected_price: Decimal
    actual_fill_price: Decimal
    observed_spread: Decimal
    nominal_quantity: Decimal
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __post_init__(self) -> None:
        object.__setattr__(self, "expected_price", _as_decimal(self.expected_price, field_name="expected_price"))
        object.__setattr__(self, "actual_fill_price", _as_decimal(self.actual_fill_price, field_name="actual_fill_price"))
        object.__setattr__(self, "observed_spread", _as_decimal(self.observed_spread, field_name="observed_spread"))
        object.__setattr__(self, "nominal_quantity", _as_decimal(self.nominal_quantity, field_name="nominal_quantity"))

    @property
    def realized_slippage(self) -> Decimal:
        """Slippage in price units (positive = adverse, negative = favorable)."""
        if self.side.upper() in ("BUY", "LONG"):
            return self.actual_fill_price - self.expected_price
        else:
            return self.expected_price - self.actual_fill_price

    @property
    def slippage_cost_cash(self) -> Decimal:
        """Adverse slippage cash cost."""
        slip = self.realized_slippage
        return (slip * self.nominal_quantity) if slip > Decimal("0") else Decimal("0")


class ExecutionCostTracker:
    """Tracks and aggregates actual vs simulated fill costs per strategy and instrument."""

    def __init__(self) -> None:
        self._records: list[ExecutionCostRecord] = []

    def record_fill(
        self,
        strategy_id: str,
        symbol: str,
        order_id: str,
        side: str,
        expected_price: Decimal,
        actual_fill_price: Decimal,
        observed_spread: Decimal,
        nominal_quantity: Decimal,
    ) -> ExecutionCostRecord:
        rec = ExecutionCostRecord(
            strategy_id=strategy_id,
            symbol=symbol,
            order_id=order_id,
            side=side,
            expected_price=expected_price,
            actual_fill_price=actual_fill_price,
            observed_spread=observed_spread,
            nominal_quantity=nominal_quantity,
        )
        self._records.append(rec)
        logger.info(
            "Execution cost recorded for %s on %s: slippage=%s, spread=%s",
            strategy_id,
            symbol,
            rec.realized_slippage,
            rec.observed_spread,
        )
        return rec

    def get_strategy_cost_summary(self, strategy_id: str) -> dict[str, Any]:
        strat_recs = [r for r in self._records if r.strategy_id == strategy_id]
        if not strat_recs:
            return {
                "strategy_id": strategy_id,
                "total_fills": 0,
                "mean_slippage": Decimal("0.0"),
                "mean_spread": Decimal("0.0"),
                "total_slippage_cash": Decimal("0.0"),
            }

        n = Decimal(str(len(strat_recs)))
        mean_slip = sum((r.realized_slippage for r in strat_recs), Decimal("0")) / n
        mean_sprd = sum((r.observed_spread for r in strat_recs), Decimal("0")) / n
        tot_slip_cash = sum((r.slippage_cost_cash for r in strat_recs), Decimal("0"))

        return {
            "strategy_id": strategy_id,
            "total_fills": len(strat_recs),
            "mean_slippage": mean_slip,
            "mean_spread": mean_sprd,
            "total_slippage_cash": tot_slip_cash,
        }

    def get_feedback_spread_multiplier(self, strategy_id: str, default_multiplier: Decimal = Decimal("1.0")) -> Decimal:
        """Calculate empirical cost model feedback multiplier based on realized slippage drift."""
        summary = self.get_strategy_cost_summary(strategy_id)
        if summary["total_fills"] < 5:
            return default_multiplier

        # If mean adverse slippage > 0, expand cost stress multiplier proportionally
        if summary["mean_slippage"] > Decimal("0"):
            return default_multiplier * Decimal("1.25")
        return default_multiplier
