"""Backtesting data models, types, and events (Phase 5, ADR-12, ADR-14)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from quantara.market_data import InstrumentSpecification, NormalizedCandle

__all__ = [
    "CostModel",
    "ExecutionCost",
    "FillEvent",
    "IntrabarPolicy",
    "OrderSide",
    "OrderType",
    "PositionSide",
    "PositionState",
    "SimulationAccount",
    "SimulationMetrics",
    "SimulationResult",
    "StaticCostProfile",
]


class OrderSide(StrEnum):
    BUY = "buy"
    SELL = "sell"


class OrderType(StrEnum):
    MARKET = "market"
    LIMIT = "limit"


class PositionSide(StrEnum):
    LONG = "long"
    SHORT = "short"
    FLAT = "flat"


class IntrabarPolicy(StrEnum):
    PESSIMISTIC = "pessimistic"


@dataclass(frozen=True, slots=True)
class ExecutionCost:
    """Exact Decimal transaction costs and price adjustments for a fill."""

    spread_bps: Decimal
    spread_price: Decimal
    slippage_bps: Decimal
    slippage_price: Decimal
    commission: Decimal

    def __post_init__(self) -> None:
        for attr in ("spread_bps", "spread_price", "slippage_bps", "slippage_price", "commission"):
            val = getattr(self, attr)
            if not isinstance(val, Decimal) or not val.is_finite() or val < Decimal(0):
                raise ValueError(f"ExecutionCost.{attr} must be non-negative finite Decimal")


class CostModel(Protocol):
    """Protocol for execution cost evaluation (ADR-14)."""

    def calculate_costs(
        self,
        order_side: OrderSide,
        order_qty: Decimal,
        open_price: Decimal,
        signal_bar: NormalizedCandle,
        instrument: InstrumentSpecification,
        signal_atr: Decimal | None = None,
    ) -> ExecutionCost:
        """Calculate spread, adverse slippage, and brokerage commissions."""
        ...


def _instrument_commission(
    order_qty: Decimal,
    notional: Decimal,
    instrument: InstrumentSpecification,
    multiplier: Decimal = Decimal("1"),
) -> Decimal | None:
    """Return configured per-side commission, or None when no explicit rate is set."""
    if instrument.commission_type not in {"PER_LOT", "PERCENTAGE"}:
        raise ValueError(f"Unsupported commission_type: {instrument.commission_type}")
    rate = Decimal(instrument.commission_per_lot)
    if rate <= Decimal("0"):
        return None
    if instrument.commission_type == "PER_LOT":
        contract_units = Decimal(instrument.contract_multiplier)
        if contract_units <= Decimal("0"):
            raise ValueError("instrument.contract_multiplier must be positive for per-lot fees")
        # commission_per_lot is a round-trip rate; each fill charges one side.
        return (order_qty / contract_units) * rate / Decimal("2") * multiplier
    return notional * rate * multiplier


@dataclass(frozen=True, slots=True)
class StaticCostProfile:
    """Versioned static cost profile (Phase 5 baseline)."""

    profile_version: str = "static@1.0.0"
    base_spread_bps: Decimal = Decimal("5.0")
    base_slippage_bps: Decimal = Decimal("2.0")
    gamma_bps: Decimal = Decimal("50.0")
    commission_bps: Decimal = Decimal("10.0")
    min_commission: Decimal = Decimal("0.0")
    adaptive_by_asset: bool = True

    def __post_init__(self) -> None:
        for attr in (
            "base_spread_bps",
            "base_slippage_bps",
            "gamma_bps",
            "commission_bps",
            "min_commission",
        ):
            val = getattr(self, attr)
            if not isinstance(val, Decimal) or not val.is_finite() or val < Decimal(0):
                raise ValueError(f"StaticCostProfile.{attr} must be non-negative finite Decimal")

    def calculate_costs(
        self,
        order_side: OrderSide,
        order_qty: Decimal,
        open_price: Decimal,
        signal_bar: NormalizedCandle,
        instrument: InstrumentSpecification,
        signal_atr: Decimal | None = None,
    ) -> ExecutionCost:
        """Calculate spread, adverse slippage, and brokerage commissions."""
        # Institutional asset-calibrated costs when using standard defaults
        if self.adaptive_by_asset and hasattr(instrument, "product_type"):
            from quantara.market_data import ProductType

            base_upper = getattr(instrument, "base", "").upper()
            prod_type = getattr(instrument, "product_type", None)

            if prod_type == ProductType.FOREX or prod_type == "forex":
                if base_upper in ("XAU", "GOLD"):
                    eff_spread_bps = Decimal("0.8")
                    eff_slippage_bps = Decimal("0.4")
                    eff_comm_bps = Decimal("0.3")
                else:
                    eff_spread_bps = Decimal("0.5")
                    eff_slippage_bps = Decimal("0.3")
                    eff_comm_bps = Decimal("0.3")
            elif prod_type == ProductType.CRYPTO or prod_type == "crypto":
                eff_spread_bps = Decimal("2.5")
                eff_slippage_bps = Decimal("1.5")
                eff_comm_bps = Decimal("5.0")
            else:
                eff_spread_bps = self.base_spread_bps
                eff_slippage_bps = self.base_slippage_bps
                eff_comm_bps = self.commission_bps
        else:
            eff_spread_bps = self.base_spread_bps
            eff_slippage_bps = self.base_slippage_bps
            eff_comm_bps = self.commission_bps

        spread_bps = eff_spread_bps
        spread_price = open_price * spread_bps / Decimal("10000")

        # Volatility ratio: BarATR / P_ref_close (dimensionless)
        ref_close = Decimal(str(signal_bar.close))
        if signal_atr is not None and signal_atr > Decimal(0) and ref_close > Decimal(0):
            r_vol = signal_atr / ref_close
            slippage_bps = eff_slippage_bps + self.gamma_bps * r_vol
        else:
            slippage_bps = eff_slippage_bps

        slippage_price = open_price * slippage_bps / Decimal("10000")

        notional = open_price * order_qty
        comm = _instrument_commission(order_qty, notional, instrument)
        if comm is None:
            comm = notional * eff_comm_bps / Decimal("10000")

        if comm < self.min_commission:
            comm = self.min_commission

        return ExecutionCost(
            spread_bps=spread_bps,
            spread_price=spread_price,
            slippage_bps=slippage_bps,
            slippage_price=slippage_price,
            commission=comm,
        )


@dataclass(frozen=True, slots=True)
class FillEvent:
    """Authoritative execution fill record (exact Decimal)."""

    fill_id: UUID
    bar_index: int
    timestamp_ns: int
    side: OrderSide
    order_type: OrderType
    price: Decimal
    qty: Decimal
    cost: ExecutionCost
    reason: (
        str  # "entry", "exit_signal", "stop_loss", "trailing_stop", "time_stop", "data_gap_exit"
    )


@dataclass(frozen=True, slots=True)
class PositionState:
    """Active open position state at a given bar."""

    side: PositionSide = PositionSide.FLAT
    qty: Decimal = Decimal("0")
    entry_price: Decimal = Decimal("0")
    entry_bar_index: int = -1
    entry_timestamp_ns: int = 0
    stop_price: Decimal | None = None
    trailing_stop_price: Decimal | None = None
    highest_high_since_entry: Decimal = Decimal("0")
    lowest_low_since_entry: Decimal = Decimal("0")
    initial_risk: Decimal | None = None
    breakeven_triggered: bool = False


@dataclass(frozen=True, slots=True)
class SimulationAccount:
    """Deterministic financial ledger state."""

    cash: Decimal
    equity: Decimal
    realized_pnl: Decimal
    total_commission: Decimal
    position: PositionState


@dataclass(frozen=True, slots=True)
class SimulationMetrics:
    """Summary metrics of a completed backtest run (exact Decimal for monetary, float for ratio)."""

    initial_cash: Decimal
    final_cash: Decimal
    net_pnl: Decimal
    total_return_pct: Decimal
    total_commission: Decimal
    total_trades: int
    winning_trades: int
    losing_trades: int
    win_rate: Decimal
    profit_factor: Decimal | None
    max_drawdown_cash: Decimal
    max_drawdown_pct: Decimal


@dataclass(frozen=True, slots=True)
class SimulationResult:
    """Immutable output from the backtesting engine."""

    strategy_id: str
    account: SimulationAccount
    fills: tuple[FillEvent, ...]
    metrics: SimulationMetrics
    equity_curve: tuple[tuple[int, Decimal], ...]  # (bar_end_ns, equity)
    trade_returns: tuple[Decimal, ...]  # Fractional return per round-trip trade
