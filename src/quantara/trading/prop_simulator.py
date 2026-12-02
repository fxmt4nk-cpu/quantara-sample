"""Contractual Prop Firm Evaluation Simulator (Quantara v2.1).

Simulates exact evaluation challenge conditions:
- Static vs. Trailing drawdown boundaries
- Daily starting equity reset boundaries
- Minimum trading days requirement
- Spread and adverse slippage sensitivity
- Probabilistic pass/fail scenarios and duration estimates
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Sequence

from quantara.accounts.models import DrawdownType
from quantara.market_data import _as_decimal

logger = logging.getLogger("quantara.trading.prop_simulator")

__all__ = [
    "SimulatedTrade",
    "PropSimulationConfig",
    "PropSimulationResult",
    "PropEvaluationSimulator",
]


@dataclass(frozen=True)
class SimulatedTrade:
    """A historical or forward-soak closed trade event for replay evaluation."""

    trade_id: str
    strategy_id: str
    symbol: str
    pnl: Decimal
    entry_time: datetime
    exit_time: datetime
    slippage_cost: Decimal = Decimal("0.0")

    def __post_init__(self) -> None:
        object.__setattr__(self, "pnl", _as_decimal(self.pnl, field_name="pnl"))
        object.__setattr__(self, "slippage_cost", _as_decimal(self.slippage_cost, field_name="slippage_cost"))


@dataclass(frozen=True)
class PropSimulationConfig:
    """Contractual rules and constraints of a prop firm evaluation challenge."""

    nominal_balance: Decimal = Decimal("5000.00")
    profit_target_pct: Decimal = Decimal("0.08")        # 8% ($400.00)
    contractual_daily_loss_pct: Decimal = Decimal("0.05") # 5% ($250.00)
    contractual_max_dd_pct: Decimal = Decimal("0.10")     # 10% ($500.00)
    internal_daily_loss_pct: Decimal = Decimal("0.025")   # 2.5% ($125.00 safety buffer)
    internal_max_dd_pct: Decimal = Decimal("0.050")       # 5.0% ($250.00 safety buffer)
    drawdown_type: DrawdownType = DrawdownType.STATIC
    minimum_trading_days: int = 5
    max_evaluation_days: int = 60
    spread_multiplier: Decimal = Decimal("1.0")

    def __post_init__(self) -> None:
        for attr in (
            "nominal_balance",
            "profit_target_pct",
            "contractual_daily_loss_pct",
            "contractual_max_dd_pct",
            "internal_daily_loss_pct",
            "internal_max_dd_pct",
            "spread_multiplier",
        ):
            object.__setattr__(self, attr, _as_decimal(getattr(self, attr), field_name=attr))
        object.__setattr__(self, "drawdown_type", DrawdownType(self.drawdown_type))

    @property
    def profit_target_amount(self) -> Decimal:
        return self.nominal_balance * self.profit_target_pct

    @property
    def contractual_daily_loss_amount(self) -> Decimal:
        return self.nominal_balance * self.contractual_daily_loss_pct

    @property
    def contractual_max_dd_amount(self) -> Decimal:
        return self.nominal_balance * self.contractual_max_dd_pct

    @property
    def internal_daily_loss_amount(self) -> Decimal:
        return self.nominal_balance * self.internal_daily_loss_pct

    @property
    def internal_max_dd_amount(self) -> Decimal:
        return self.nominal_balance * self.internal_max_dd_pct


@dataclass(frozen=True)
class PropSimulationResult:
    """Outcome report of a simulated prop evaluation challenge."""

    passed: bool
    breached: bool
    breach_reason: str | None
    internal_safety_triggered: bool
    days_taken: int
    final_equity: Decimal
    net_profit: Decimal
    max_daily_loss_observed: Decimal
    max_drawdown_observed: Decimal
    total_trades: int
    winning_trades: int
    losing_trades: int
    profit_factor: Decimal
    equity_curve: tuple[Decimal, ...]


class PropEvaluationSimulator:
    """Evaluates strategy trade series against prop firm rules."""

    def __init__(self, config: PropSimulationConfig | None = None) -> None:
        self.config = config or PropSimulationConfig()

    def simulate(self, trades: Sequence[SimulatedTrade]) -> PropSimulationResult:
        """Replay trades deterministically and evaluate challenge outcome."""
        if not trades:
            return PropSimulationResult(
                passed=False,
                breached=False,
                breach_reason="No trades provided for simulation",
                internal_safety_triggered=False,
                days_taken=0,
                final_equity=self.config.nominal_balance,
                net_profit=Decimal("0.0"),
                max_daily_loss_observed=Decimal("0.0"),
                max_drawdown_observed=Decimal("0.0"),
                total_trades=0,
                winning_trades=0,
                losing_trades=0,
                profit_factor=Decimal("0.0"),
                equity_curve=(self.config.nominal_balance,),
            )

        # Sort trades by exit time
        sorted_trades = sorted(trades, key=lambda t: t.exit_time)
        equity = self.config.nominal_balance
        peak_equity = equity
        daily_starting_equity = equity

        max_daily_loss = Decimal("0.0")
        max_drawdown = Decimal("0.0")
        equity_curve: list[Decimal] = [equity]

        current_day: str | None = None
        trading_days_set: set[str] = set()

        winning_trades = 0
        losing_trades = 0
        gross_profit = Decimal("0.0")
        gross_loss = Decimal("0.0")

        breached = False
        breach_reason: str | None = None
        internal_safety = False
        passed = False

        for trade in sorted_trades:
            trade_day_str = trade.exit_time.strftime("%Y-%m-%d")
            trading_days_set.add(trade_day_str)

            # Daily boundary reset
            if current_day != trade_day_str:
                current_day = trade_day_str
                daily_starting_equity = equity

            # Apply net PnL after spread/slippage stress
            net_trade_pnl = trade.pnl - (trade.slippage_cost * self.config.spread_multiplier)
            equity += net_trade_pnl
            equity_curve.append(equity)

            if net_trade_pnl > 0:
                winning_trades += 1
                gross_profit += net_trade_pnl
            elif net_trade_pnl < 0:
                losing_trades += 1
                gross_loss += abs(net_trade_pnl)

            # Update peak equity
            if equity > peak_equity:
                peak_equity = equity

            # Track daily loss
            daily_loss = max(Decimal("0.0"), daily_starting_equity - equity)
            if daily_loss > max_daily_loss:
                max_daily_loss = daily_loss

            # Track max drawdown (Static vs Trailing)
            if self.config.drawdown_type == DrawdownType.STATIC:
                current_dd = max(Decimal("0.0"), self.config.nominal_balance - equity)
            else:
                current_dd = max(Decimal("0.0"), peak_equity - equity)

            if current_dd > max_drawdown:
                max_drawdown = current_dd

            # Check Hard Contractual Breach
            if daily_loss >= self.config.contractual_daily_loss_amount:
                breached = True
                breach_reason = f"Contractual Daily Loss Breached: ${daily_loss:.2f} >= ${self.config.contractual_daily_loss_amount:.2f}"
                break

            if current_dd >= self.config.contractual_max_dd_amount:
                breached = True
                breach_reason = f"Contractual Max Drawdown Breached: ${current_dd:.2f} >= ${self.config.contractual_max_dd_amount:.2f}"
                break

            # Check Internal Safety Buffer
            if daily_loss >= self.config.internal_daily_loss_amount or current_dd >= self.config.internal_max_dd_amount:
                internal_safety = True

            # Check Profit Target Achievement
            net_profit_so_far = equity - self.config.nominal_balance
            if (
                net_profit_so_far >= self.config.profit_target_amount
                and len(trading_days_set) >= self.config.minimum_trading_days
            ):
                passed = True
                break

        total_trades = winning_trades + losing_trades
        profit_factor = (
            gross_profit / gross_loss
            if gross_loss > 0
            else (Decimal("99.9") if gross_profit > 0 else Decimal("0.0"))
        )
        days_taken = len(trading_days_set)

        return PropSimulationResult(
            passed=passed and not breached,
            breached=breached,
            breach_reason=breach_reason,
            internal_safety_triggered=internal_safety,
            days_taken=days_taken,
            final_equity=equity,
            net_profit=equity - self.config.nominal_balance,
            max_daily_loss_observed=max_daily_loss,
            max_drawdown_observed=max_drawdown,
            total_trades=total_trades,
            winning_trades=winning_trades,
            losing_trades=losing_trades,
            profit_factor=profit_factor,
            equity_curve=tuple(equity_curve),
        )
