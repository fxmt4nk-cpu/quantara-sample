"""Advanced execution cost models, spread expansion, and financing (Phase 5, ADR-14)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from quantara.backtesting.calendar import TradingSessionEvaluator
from quantara.backtesting.types import (
    CostModel,
    ExecutionCost,
    OrderSide,
    _instrument_commission,
)
from quantara.market_data import InstrumentSpecification, NormalizedCandle

__all__ = [
    "FinancingCostModel",
    "SessionAwareCostProfile",
    "TieredCommissionCostProfile",
]


@dataclass(frozen=True, slots=True)
class SessionAwareCostProfile(CostModel):
    """Cost profile that widens spreads during session rollover or illiquid periods."""

    profile_version: str = "session_aware@1.0.0"
    base_spread_bps: Decimal = Decimal("5.0")
    base_slippage_bps: Decimal = Decimal("2.0")
    gamma_bps: Decimal = Decimal("50.0")
    commission_bps: Decimal = Decimal("10.0")
    min_commission: Decimal = Decimal("0.0")
    cost_multiplier: Decimal = Decimal("1.0")  # Used for stress testing (e.g. 1.5x, 2.0x, 3.0x)
    adaptive_by_asset: bool = True

    def calculate_costs(
        self,
        order_side: OrderSide,
        order_qty: Decimal,
        open_price: Decimal,
        signal_bar: NormalizedCandle,
        instrument: InstrumentSpecification,
        signal_atr: Decimal | None = None,
        evaluator: TradingSessionEvaluator | None = None,
    ) -> ExecutionCost:
        """Calculate costs applying session spread expansion and stress multiplier."""
        if self.adaptive_by_asset and hasattr(instrument, "product_type"):
            from quantara.market_data import ProductType

            base_upper = getattr(instrument, "base", "").upper()
            prod_type = getattr(instrument, "product_type", None)

            if prod_type == ProductType.FOREX or prod_type == "forex":
                if base_upper in ("XAU", "GOLD"):
                    base_spread = Decimal("0.8")
                    base_slippage = Decimal("0.4")
                    base_comm = Decimal("0.3")
                else:
                    base_spread = Decimal("0.5")
                    base_slippage = Decimal("0.3")
                    base_comm = Decimal("0.3")
            elif prod_type == ProductType.CRYPTO or prod_type == "crypto":
                base_spread = Decimal("2.5")
                base_slippage = Decimal("1.5")
                base_comm = Decimal("5.0")
            else:
                base_spread = self.base_spread_bps
                base_slippage = self.base_slippage_bps
                base_comm = self.commission_bps
        else:
            base_spread = self.base_spread_bps
            base_slippage = self.base_slippage_bps
            base_comm = self.commission_bps

        bar_dt = datetime.fromtimestamp(signal_bar.bar_start_ns / 1e9, tz=UTC)
        spread_mult = evaluator.spread_multiplier(bar_dt) if evaluator else Decimal("1.0")

        effective_spread_bps = base_spread * spread_mult * self.cost_multiplier
        spread_price = open_price * effective_spread_bps / Decimal("10000")

        # Volatility ratio: BarATR / P_ref_close
        ref_close = Decimal(str(signal_bar.close))
        if signal_atr is not None and signal_atr > Decimal(0) and ref_close > Decimal(0):
            r_vol = signal_atr / ref_close
            slippage_bps = (base_slippage + self.gamma_bps * r_vol) * self.cost_multiplier
        else:
            slippage_bps = base_slippage * self.cost_multiplier

        slippage_price = open_price * slippage_bps / Decimal("10000")

        notional = open_price * order_qty
        comm = _instrument_commission(
            order_qty, notional, instrument, multiplier=self.cost_multiplier
        )
        if comm is None:
            comm = notional * (base_comm * self.cost_multiplier) / Decimal("10000")

        if comm < (self.min_commission * self.cost_multiplier):
            comm = self.min_commission * self.cost_multiplier

        return ExecutionCost(
            spread_bps=effective_spread_bps,
            spread_price=spread_price,
            slippage_bps=slippage_bps,
            slippage_price=slippage_price,
            commission=comm,
        )


@dataclass(frozen=True, slots=True)
class TieredCommissionCostProfile(CostModel):
    """Cost profile with volume/notional-tiered commission schedules."""

    profile_version: str = "tiered@1.0.0"
    base_spread_bps: Decimal = Decimal("3.0")
    base_slippage_bps: Decimal = Decimal("1.5")
    gamma_bps: Decimal = Decimal("40.0")
    min_commission: Decimal = Decimal("1.0")
    cost_multiplier: Decimal = Decimal("1.0")

    def _tier_bps(self, notional: Decimal) -> Decimal:
        if notional > Decimal("100000"):
            return Decimal("4.0")
        if notional > Decimal("25000"):
            return Decimal("6.0")
        return Decimal("10.0")

    def calculate_costs(
        self,
        order_side: OrderSide,
        order_qty: Decimal,
        open_price: Decimal,
        signal_bar: NormalizedCandle,
        instrument: InstrumentSpecification,
        signal_atr: Decimal | None = None,
    ) -> ExecutionCost:
        spread_bps = self.base_spread_bps * self.cost_multiplier
        spread_price = open_price * spread_bps / Decimal("10000")

        ref_close = Decimal(str(signal_bar.close))
        if signal_atr is not None and signal_atr > Decimal(0) and ref_close > Decimal(0):
            r_vol = signal_atr / ref_close
            slippage_bps = (self.base_slippage_bps + self.gamma_bps * r_vol) * self.cost_multiplier
        else:
            slippage_bps = self.base_slippage_bps * self.cost_multiplier

        slippage_price = open_price * slippage_bps / Decimal("10000")

        notional = open_price * order_qty
        rate_bps = self._tier_bps(notional) * self.cost_multiplier
        comm = notional * rate_bps / Decimal("10000")
        if comm < (self.min_commission * self.cost_multiplier):
            comm = self.min_commission * self.cost_multiplier

        return ExecutionCost(
            spread_bps=spread_bps,
            spread_price=spread_price,
            slippage_bps=slippage_bps,
            slippage_price=slippage_price,
            commission=comm,
        )


class FinancingCostModel:
    """Overnight swap/borrow fee calculator for leveraged or spot-margin positions."""

    def __init__(self, annual_rate_pct: Decimal = Decimal("8.0")) -> None:
        self.annual_rate_pct = annual_rate_pct

    def daily_financing_fee(self, position_notional: Decimal) -> Decimal:
        """Calculate 1-day interest carry cost."""
        return (position_notional * (self.annual_rate_pct / Decimal("100"))) / Decimal("365")
