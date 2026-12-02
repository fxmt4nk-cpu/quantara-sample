"""Authoritative pure-Python Event-Driven Backtesting Simulator (ADR-11, ADR-12, ADR-14)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_UP, Decimal
from typing import Any
from uuid import uuid4

from quantara.backtesting.types import (
    CostModel,
    ExecutionCost,
    FillEvent,
    OrderSide,
    OrderType,
    PositionSide,
    PositionState,
    SimulationAccount,
    SimulationMetrics,
    SimulationResult,
    StaticCostProfile,
)
from quantara.features.cache import prepare_feature_cache
from quantara.features.registry import FeatureRegistry, default_registry
from quantara.features.series import Series, feature_context
from quantara.market_data import InstrumentSpecification, NormalizedCandle, VolumeUnit
from quantara.strategies.context import (
    HistoricalNewsEvaluator,
    SessionEvaluator,
    evaluate_bar_context,
)
from quantara.strategies.dsl import evaluate_entry_rule, evaluate_exit_signal
from quantara.strategies.regime_parameters import RegimeParameterSelector
from quantara.strategies.spec import StrategySpec

__all__ = [
    "AlphaQualityResult",
    "AuthoritativeSimulator",
    "BacktestEngine",
    "compute_metrics",
    "prepare_feature_cache",
]


def _quantize_price(price: Decimal, tick_size: Decimal, side: OrderSide) -> Decimal:
    """Quantize fill price to tick_size with adverse rounding."""
    if tick_size <= Decimal("0"):
        return price
    rounding = ROUND_UP if side == OrderSide.BUY else ROUND_DOWN
    num_ticks = (price / tick_size).to_integral_value(rounding=rounding)
    return num_ticks * tick_size


def _quantize_qty(qty: Decimal, step_size: Decimal) -> Decimal:
    """Quantize order quantity to step_size using ROUND_DOWN to prevent risk expansion."""
    if step_size <= Decimal("0"):
        return qty
    num_steps = (qty / step_size).to_integral_value(rounding=ROUND_DOWN)
    return num_steps * step_size


def compute_metrics(
    initial_cash: Decimal,
    final_cash: Decimal,
    total_commission: Decimal,
    fills: Sequence[FillEvent],
    equity_curve: Sequence[tuple[int, Decimal]],
    trade_returns: Sequence[Decimal],
) -> SimulationMetrics:
    """Calculate summary backtest statistics (exact Decimal for monetary, float for ratio)."""
    with feature_context():
        net_pnl = final_cash - initial_cash
        total_return_pct = (
            (net_pnl / initial_cash) * Decimal("100")
            if initial_cash > Decimal("0")
            else Decimal("0")
        )

        total_trades = len(trade_returns)
        winning_trades = sum(1 for r in trade_returns if r > Decimal("0"))
        losing_trades = sum(1 for r in trade_returns if r < Decimal("0"))

        win_rate = (
            Decimal(winning_trades) / Decimal(total_trades) if total_trades > 0 else Decimal("0")
        )

        gross_profit = sum((r for r in trade_returns if r > Decimal("0")), Decimal("0"))
        gross_loss = abs(sum((r for r in trade_returns if r < Decimal("0")), Decimal("0")))
        if gross_loss > Decimal("0"):
            profit_factor = gross_profit / gross_loss
        elif gross_profit > Decimal("0"):
            profit_factor = Decimal("999999")  # Infinite / undefined capped sentinel
        else:
            profit_factor = None

        # Max drawdown
        peak = initial_cash
        max_dd_cash = Decimal("0")
        max_dd_pct = Decimal("0")

        for _, eq in equity_curve:
            if eq > peak:
                peak = eq
            dd_cash = peak - eq
            if dd_cash > max_dd_cash:
                max_dd_cash = dd_cash
            if peak > Decimal("0"):
                dd_pct = (dd_cash / peak) * Decimal("100")
                if dd_pct > max_dd_pct:
                    max_dd_pct = dd_pct

        return SimulationMetrics(
            initial_cash=initial_cash,
            final_cash=final_cash,
            net_pnl=net_pnl,
            total_return_pct=total_return_pct,
            total_commission=total_commission,
            total_trades=total_trades,
            winning_trades=winning_trades,
            losing_trades=losing_trades,
            win_rate=win_rate,
            profit_factor=profit_factor,
            max_drawdown_cash=max_dd_cash,
            max_drawdown_pct=max_dd_pct,
        )


@dataclass(frozen=True, slots=True)
class AlphaQualityResult:
    """Stage A: Raw unscaled alpha quality metrics evaluated with 1-unit fixed size."""

    strategy_id: str
    total_trades: int
    winning_trades: int
    losing_trades: int
    win_rate: Decimal
    raw_expectancy: Decimal
    raw_sharpe: Decimal
    raw_total_return_pct: Decimal
    passes_alpha_quality: bool


def _annualized_sharpe_ratio(returns: Sequence[Decimal], periods_per_year: int = 252) -> Decimal:
    """Calculate annualized Sharpe ratio from trade returns with zero tolerance on zero vol."""
    import math

    if len(returns) < 2:
        return Decimal("0")
    float_returns = [float(r) for r in returns]
    n = len(float_returns)
    mean_ret = math.fsum(float_returns) / n
    variance = math.fsum((x - mean_ret) ** 2 for x in float_returns) / (n - 1)
    std_dev = math.sqrt(variance)
    if std_dev == 0.0:
        return Decimal("0")
    sharpe = (mean_ret / std_dev) * math.sqrt(periods_per_year)
    return Decimal(str(round(sharpe, 6)))


class AuthoritativeSimulator:
    """Authoritative Event-Driven Decimal Engine (Milestone M2).

    Invariants:
    1. Decision at bar close (t_dec = bar_end). Slicing provides indices 0..current_bar.
    2. Fill at next bar's Open (t_fill = next_bar_start). Same-bar execution is impossible.
    3. Fill pricing with adverse spread + volatility slippage.
    4. Intrabar ambiguity resolution: pessimistic.
       If both stop and target/exit trigger, stop hits first.
    5. Fills quantized to tick size with adverse rounding; quantities quantized via ROUND_DOWN.
    6. Volume participation cap enforced against compatible volume units.
    """

    def __init__(
        self,
        cost_model: CostModel | None = None,
        initial_cash: Decimal = Decimal("100000"),
        registry: FeatureRegistry | None = None,
        sizing_model: Any = None,
        risk_constraints: Any = None,
        session_evaluator: Any = None,
        news_evaluator: HistoricalNewsEvaluator | None = None,
        enforce_news_blackout: bool = False,
    ) -> None:
        self.cost_model: CostModel = cost_model or StaticCostProfile()
        self.initial_cash = initial_cash
        self.registry = registry or default_registry()
        self.sizing_model = sizing_model
        self.risk_constraints = risk_constraints
        self.session_evaluator = session_evaluator
        self.news_evaluator: HistoricalNewsEvaluator | None = None
        if news_evaluator is None and enforce_news_blackout:
            from quantara.strategies.context import create_historical_news_evaluator

            self.news_evaluator = create_historical_news_evaluator(enforce_all=True)
        else:
            if news_evaluator is not None and enforce_news_blackout:
                news_evaluator.enforce_all = True
            self.news_evaluator = news_evaluator
        self.regime_selector = RegimeParameterSelector()

    def run(
        self,
        spec: StrategySpec,
        candles: Sequence[NormalizedCandle],
        instrument: InstrumentSpecification,
        alpha_fixed_unit: bool = False,
        signal_shift: int = 0,
        feature_cache: Mapping[str, Series] | None = None,
        precomputed_entry_signals: Sequence[bool] | None = None,
        precomputed_exit_signals: Sequence[bool] | None = None,
    ) -> SimulationResult:
        """Run backtest over candles using spec and instrument configuration."""
        if not candles:
            empty_acc = SimulationAccount(
                cash=self.initial_cash,
                equity=self.initial_cash,
                realized_pnl=Decimal("0"),
                total_commission=Decimal("0"),
                position=PositionState(),
            )
            empty_metrics = compute_metrics(
                initial_cash=self.initial_cash,
                final_cash=self.initial_cash,
                total_commission=Decimal("0"),
                fills=(),
                equity_curve=(),
                trade_returns=(),
            )
            return SimulationResult(
                strategy_id=spec.strategy_id,
                account=empty_acc,
                fills=(),
                metrics=empty_metrics,
                equity_curve=(),
                trade_returns=(),
            )

        # Precompute features under feature_context (or reuse caller-provided immutable cache)
        resolved_features = (
            feature_cache
            if feature_cache is not None
            else prepare_feature_cache(spec, candles, self.registry)
        )

        tick_size = Decimal(str(instrument.tick_size))
        # Contract step size: default to tick_size, 0.0001 for crypto, or 0.01 for forex/metals
        step_size = getattr(instrument, "step_size", None) or (
            Decimal("0.0001") if instrument.product_type == "crypto" else Decimal("0.01")
        )
        base_ccy = getattr(instrument, "base", "")
        quote_ccy = getattr(instrument, "quote", "")
        instrument_ccys = tuple(c for c in (base_ccy, quote_ccy) if c)
        total_candles = len(candles)

        with feature_context():
            cash = self.initial_cash
            position = PositionState()
            fills: list[FillEvent] = []
            equity_curve: list[tuple[int, Decimal]] = []
            trade_returns: list[Decimal] = []
            total_comm = Decimal("0")

            pending_order: dict[str, Any] | None = None

            atr_series = resolved_features.get(
                spec.exit.stop.atr_id if spec.exit.stop and spec.exit.stop.atr_id else "atr_val"
            )

            for i, bar in enumerate(candles):
                bar_open = bar.open if isinstance(bar.open, Decimal) else Decimal(str(bar.open))
                bar_high = bar.high if isinstance(bar.high, Decimal) else Decimal(str(bar.high))
                bar_low = bar.low if isinstance(bar.low, Decimal) else Decimal(str(bar.low))
                bar_close = bar.close if isinstance(bar.close, Decimal) else Decimal(str(bar.close))
                if bar.volume is None:
                    bar_volume = Decimal("0")
                elif isinstance(bar.volume, Decimal):
                    bar_volume = bar.volume
                else:
                    bar_volume = Decimal(str(bar.volume))

                # 1. Process pending orders at bar OPEN
                if pending_order is not None:
                    side = pending_order["side"]
                    order_qty = pending_order["qty"]
                    reason = pending_order["reason"]
                    signal_bar = pending_order["signal_bar"]
                    signal_atr = pending_order["signal_atr"]

                    # Enforce Volume Participation Cap
                    if not alpha_fixed_unit:
                        max_part_pct = spec.risk_and_sizing.max_volume_participation_pct
                        if instrument.volume_unit == VolumeUnit.BASE and bar_volume > Decimal("0"):
                            max_allowed_qty = bar_volume * max_part_pct
                            if order_qty > max_allowed_qty:
                                order_qty = max_allowed_qty

                        order_qty = _quantize_qty(order_qty, step_size)
                    else:
                        order_qty = Decimal("1")

                    if order_qty > Decimal("0"):
                        # Calculate costs
                        if alpha_fixed_unit:
                            costs = ExecutionCost(
                                spread_bps=Decimal("0"),
                                spread_price=Decimal("0"),
                                slippage_bps=Decimal("0"),
                                slippage_price=Decimal("0"),
                                commission=Decimal("0"),
                            )
                            fill_price = bar_open
                        else:
                            costs = self.cost_model.calculate_costs(
                                order_side=side,
                                order_qty=order_qty,
                                open_price=bar_open,
                                signal_bar=signal_bar,
                                instrument=instrument,
                                signal_atr=signal_atr,
                            )

                            # Adverse fill pricing
                            if side == OrderSide.BUY:
                                fill_price = (
                                    bar_open
                                    + (costs.spread_price / Decimal("2"))
                                    + costs.slippage_price
                                )
                            else:
                                fill_price = (
                                    bar_open
                                    - (costs.spread_price / Decimal("2"))
                                    - costs.slippage_price
                                )

                        fill_price = _quantize_price(fill_price, tick_size, side)

                        fill_event = FillEvent(
                            fill_id=uuid4(),
                            bar_index=i,
                            timestamp_ns=bar.bar_start_ns,
                            side=side,
                            order_type=OrderType.MARKET,
                            price=fill_price,
                            qty=order_qty,
                            cost=costs,
                            reason=reason,
                        )
                        fills.append(fill_event)
                        total_comm += costs.commission

                        if reason == "entry":
                            if side == OrderSide.BUY:
                                cash -= (fill_price * order_qty) + costs.commission
                                # Compute protective stop and initial risk R
                                stop_px: Decimal | None = None
                                if spec.exit.stop is not None:
                                    if spec.exit.stop.type == "atr_multiple" and signal_atr:
                                        stop_px = fill_price - (spec.exit.stop.k * signal_atr)
                                    elif spec.exit.stop.type == "fixed_pct":
                                        stop_px = fill_price * (Decimal("1") - spec.exit.stop.k)
                                    elif spec.exit.stop.type == "swing_extreme":
                                        lb = spec.exit.stop.lookback_bars
                                        start_idx = max(0, i - lb)
                                        prior_lows = [
                                            Decimal(str(candles[idx].low))
                                            for idx in range(start_idx, i)
                                        ]
                                        if prior_lows:
                                            lowest_wick = min(prior_lows)
                                            buf = Decimal(spec.exit.stop.buffer_ticks) * tick_size
                                            spread_buf = (
                                                costs.spread_price
                                                if costs.spread_price > Decimal("0")
                                                else (tick_size * Decimal("2"))
                                            )
                                            stop_candidate = lowest_wick - buf - spread_buf
                                            if stop_candidate < fill_price:
                                                stop_px = stop_candidate
                                            else:
                                                stop_px = fill_price - (tick_size * Decimal("5"))
                                        elif signal_atr:
                                            stop_px = fill_price - (spec.exit.stop.k * signal_atr)
                                        else:
                                            stop_px = fill_price * Decimal("0.99")
                                    if stop_px is not None:
                                        stop_px = _quantize_price(
                                            stop_px, tick_size, OrderSide.SELL
                                        )

                                init_risk: Decimal | None = None
                                if stop_px is not None:
                                    init_risk = fill_price - stop_px
                                elif spec.exit.trailing_stop is not None and signal_atr:
                                    init_risk = spec.exit.trailing_stop.k * signal_atr

                                position = PositionState(
                                    side=PositionSide.LONG,
                                    qty=order_qty,
                                    entry_price=fill_price,
                                    entry_bar_index=i,
                                    entry_timestamp_ns=bar.bar_start_ns,
                                    stop_price=stop_px,
                                    trailing_stop_price=None,
                                    highest_high_since_entry=bar_high,
                                    lowest_low_since_entry=bar_low,
                                    initial_risk=init_risk,
                                    breakeven_triggered=False,
                                )
                            elif side == OrderSide.SELL:
                                cash += (fill_price * order_qty) - costs.commission
                                # Compute protective stop (ABOVE fill_price) and initial risk R
                                stop_px = None
                                if "sl_pips" in spec.parameters and "pip_size" in spec.parameters:
                                    sl_dist = Decimal(str(spec.parameters["sl_pips"])) * Decimal(
                                        str(spec.parameters["pip_size"])
                                    )
                                    stop_px = fill_price + sl_dist
                                elif spec.exit.stop is not None:
                                    if spec.exit.stop.type == "atr_multiple" and signal_atr:
                                        stop_px = fill_price + (spec.exit.stop.k * signal_atr)
                                    elif spec.exit.stop.type == "swing_extreme":
                                        lb = spec.exit.stop.lookback_bars
                                        start_idx = max(0, i - lb)
                                        prior_highs = [
                                            Decimal(str(candles[idx].high))
                                            for idx in range(start_idx, i)
                                        ]
                                        if prior_highs:
                                            highest_wick = max(prior_highs)
                                            buf = Decimal(spec.exit.stop.buffer_ticks) * tick_size
                                            stop_candidate = highest_wick + buf
                                            if stop_candidate > fill_price:
                                                stop_px = stop_candidate
                                    if stop_px is None:
                                        stop_px = fill_price + (tick_size * Decimal("10"))
                                if stop_px is not None:
                                    stop_px = _quantize_price(stop_px, tick_size, OrderSide.BUY)

                                init_risk = stop_px - fill_price if stop_px else None
                                position = PositionState(
                                    side=PositionSide.SHORT,
                                    qty=order_qty,
                                    entry_price=fill_price,
                                    entry_bar_index=i,
                                    entry_timestamp_ns=bar.bar_start_ns,
                                    stop_price=stop_px,
                                    trailing_stop_price=None,
                                    highest_high_since_entry=bar_high,
                                    lowest_low_since_entry=bar_low,
                                    initial_risk=init_risk,
                                    breakeven_triggered=False,
                                )
                        else:
                            # Closing an existing position
                            if position.side == PositionSide.LONG and side == OrderSide.SELL:
                                cash += (fill_price * order_qty) - costs.commission
                                if position.entry_price > Decimal("0"):
                                    pnl = (
                                        fill_price - position.entry_price
                                    ) * order_qty - costs.commission
                                    ret = pnl / (position.entry_price * order_qty)
                                    trade_returns.append(ret)
                                position = PositionState()
                            elif position.side == PositionSide.SHORT and side == OrderSide.BUY:
                                cash -= (fill_price * order_qty) + costs.commission
                                if position.entry_price > Decimal("0"):
                                    pnl = (
                                        position.entry_price - fill_price
                                    ) * order_qty - costs.commission
                                    ret = pnl / (position.entry_price * order_qty)
                                    trade_returns.append(ret)
                                position = PositionState()

                    pending_order = None

                # 2. Intrabar position checks (Pessimistic policy)
                if position.side == PositionSide.LONG:
                    # Check stop breaches using stop level established prior to this bar
                    effective_stop = position.stop_price
                    exit_reason: str | None = None
                    if position.trailing_stop_price is not None:
                        if effective_stop is None or position.trailing_stop_price > effective_stop:
                            effective_stop = position.trailing_stop_price
                            exit_reason = "trailing_stop"
                        else:
                            exit_reason = (
                                "breakeven" if position.breakeven_triggered else "stop_loss"
                            )
                    elif effective_stop is not None:
                        exit_reason = "breakeven" if position.breakeven_triggered else "stop_loss"

                    # Take-profit target R
                    tp_price: Decimal | None = None
                    if (
                        spec.exit.target_r is not None
                        and position.initial_risk is not None
                        and position.initial_risk > Decimal("0")
                    ):
                        tp_price = position.entry_price + (
                            spec.exit.target_r * position.initial_risk
                        )

                    stop_triggered = effective_stop is not None and bar_low <= effective_stop
                    tp_triggered = tp_price is not None and bar_high >= tp_price

                    if stop_triggered and effective_stop is not None:
                        # Intrabar stop triggered (pessimistic: stop checked before tp)
                        # Gap-through rule: if bar_open < effective_stop, fill at bar_open
                        exit_price = bar_open if bar_open < effective_stop else effective_stop
                        order_qty = position.qty

                        if alpha_fixed_unit:
                            costs = ExecutionCost(
                                spread_bps=Decimal("0"),
                                spread_price=Decimal("0"),
                                slippage_bps=Decimal("0"),
                                slippage_price=Decimal("0"),
                                commission=Decimal("0"),
                            )
                            fill_price = exit_price
                        else:
                            costs = self.cost_model.calculate_costs(
                                order_side=OrderSide.SELL,
                                order_qty=order_qty,
                                open_price=exit_price,
                                signal_bar=bar,
                                instrument=instrument,
                                signal_atr=atr_series[i] if atr_series else None,
                            )
                            fill_price = (
                                exit_price
                                - (costs.spread_price / Decimal("2"))
                                - costs.slippage_price
                            )
                        fill_price = _quantize_price(fill_price, tick_size, OrderSide.SELL)

                        fill_event = FillEvent(
                            fill_id=uuid4(),
                            bar_index=i,
                            timestamp_ns=bar.bar_end_ns,
                            side=OrderSide.SELL,
                            order_type=OrderType.MARKET,
                            price=fill_price,
                            qty=order_qty,
                            cost=costs,
                            reason=exit_reason or "stop_loss",
                        )
                        fills.append(fill_event)
                        total_comm += costs.commission
                        cash += (fill_price * order_qty) - costs.commission

                        pnl = (fill_price - position.entry_price) * order_qty - costs.commission
                        ret = pnl / (position.entry_price * order_qty)
                        trade_returns.append(ret)

                        position = PositionState()

                    elif tp_triggered and tp_price is not None:
                        # Intrabar take-profit triggered
                        # Gap-through rule: if bar_open > tp_price, fill at bar_open
                        exit_price = bar_open if bar_open > tp_price else tp_price
                        order_qty = position.qty

                        if alpha_fixed_unit:
                            costs = ExecutionCost(
                                spread_bps=Decimal("0"),
                                spread_price=Decimal("0"),
                                slippage_bps=Decimal("0"),
                                slippage_price=Decimal("0"),
                                commission=Decimal("0"),
                            )
                            fill_price = exit_price
                        else:
                            costs = self.cost_model.calculate_costs(
                                order_side=OrderSide.SELL,
                                order_qty=order_qty,
                                open_price=exit_price,
                                signal_bar=bar,
                                instrument=instrument,
                                signal_atr=atr_series[i] if atr_series else None,
                            )
                            fill_price = (
                                exit_price
                                - (costs.spread_price / Decimal("2"))
                                - costs.slippage_price
                            )
                        fill_price = _quantize_price(fill_price, tick_size, OrderSide.SELL)

                        fill_event = FillEvent(
                            fill_id=uuid4(),
                            bar_index=i,
                            timestamp_ns=bar.bar_end_ns,
                            side=OrderSide.SELL,
                            order_type=OrderType.LIMIT,
                            price=fill_price,
                            qty=order_qty,
                            cost=costs,
                            reason="take_profit",
                        )
                        fills.append(fill_event)
                        total_comm += costs.commission
                        cash += (fill_price * order_qty) - costs.commission

                        pnl = (fill_price - position.entry_price) * order_qty - costs.commission
                        ret = pnl / (position.entry_price * order_qty)
                        trade_returns.append(ret)

                        position = PositionState()

                    else:
                        # Position survived intrabar: update high, breakeven, and trailing stop
                        if bar_high > position.highest_high_since_entry:
                            new_high = bar_high
                        else:
                            new_high = position.highest_high_since_entry

                        curr_stop = position.stop_price
                        be_triggered = position.breakeven_triggered

                        # Breakeven check: ratchet stop to entry price when 1R achieved
                        if (
                            spec.exit.stop is not None
                            and spec.exit.stop.breakeven_at_r is not None
                            and not be_triggered
                            and position.initial_risk is not None
                            and position.initial_risk > Decimal("0")
                        ):
                            be_threshold = position.entry_price + (
                                spec.exit.stop.breakeven_at_r * position.initial_risk
                            )
                            if new_high >= be_threshold:
                                be_triggered = True
                                if curr_stop is None or position.entry_price > curr_stop:
                                    curr_stop = position.entry_price

                        curr_trail = position.trailing_stop_price
                        if spec.exit.trailing_stop is not None:
                            risk_r = position.initial_risk
                            act_r = spec.exit.trailing_stop.activation_r
                            activation_threshold = (
                                position.entry_price + (act_r * risk_r)
                                if risk_r is not None
                                else position.entry_price
                            )

                            current_atr = (
                                atr_series[i] if atr_series and i < len(atr_series) else None
                            )
                            if curr_trail is not None or new_high >= activation_threshold:
                                if current_atr is not None:
                                    trail_k = spec.exit.trailing_stop.k
                                    raw_candidate = new_high - (trail_k * current_atr)
                                    trail_candidate = max(position.entry_price, raw_candidate)
                                    if curr_trail is None or trail_candidate > curr_trail:
                                        curr_trail = trail_candidate
                                elif curr_trail is None:
                                    curr_trail = position.entry_price

                        position = PositionState(
                            side=position.side,
                            qty=position.qty,
                            entry_price=position.entry_price,
                            entry_bar_index=position.entry_bar_index,
                            entry_timestamp_ns=position.entry_timestamp_ns,
                            stop_price=curr_stop,
                            trailing_stop_price=curr_trail,
                            highest_high_since_entry=new_high,
                            lowest_low_since_entry=position.lowest_low_since_entry,
                            initial_risk=position.initial_risk,
                            breakeven_triggered=be_triggered,
                        )

                        # Time-stop check
                        if (
                            spec.exit.time_stop_bars is not None
                            and (i - position.entry_bar_index) >= spec.exit.time_stop_bars
                        ):
                            current_atr = (
                                atr_series[i] if atr_series and i < len(atr_series) else None
                            )
                            pending_order = {
                                "side": OrderSide.SELL,
                                "qty": position.qty,
                                "reason": "time_stop",
                                "signal_bar": bar,
                                "signal_atr": current_atr,
                            }

                elif position.side == PositionSide.SHORT:
                    # Check stop breaches using stop level established prior to this bar
                    effective_stop = position.stop_price
                    exit_reason = None
                    if position.trailing_stop_price is not None:
                        if effective_stop is None or position.trailing_stop_price < effective_stop:
                            effective_stop = position.trailing_stop_price
                            exit_reason = "trailing_stop"
                        else:
                            exit_reason = (
                                "breakeven" if position.breakeven_triggered else "stop_loss"
                            )
                    elif effective_stop is not None:
                        exit_reason = "breakeven" if position.breakeven_triggered else "stop_loss"

                    # Take-profit target R for Short
                    tp_price = None
                    if (
                        spec.exit.target_r is not None
                        and position.initial_risk is not None
                        and position.initial_risk > Decimal("0")
                    ):
                        tp_price = position.entry_price - (
                            spec.exit.target_r * position.initial_risk
                        )

                    stop_triggered = effective_stop is not None and bar_high >= effective_stop
                    tp_triggered = tp_price is not None and bar_low <= tp_price

                    if stop_triggered and effective_stop is not None:
                        # Intrabar stop triggered on Short (gap-through: bar_open > effective_stop)
                        exit_price = bar_open if bar_open > effective_stop else effective_stop
                        order_qty = position.qty

                        if alpha_fixed_unit:
                            costs = ExecutionCost(
                                spread_bps=Decimal("0"),
                                spread_price=Decimal("0"),
                                slippage_bps=Decimal("0"),
                                slippage_price=Decimal("0"),
                                commission=Decimal("0"),
                            )
                            fill_price = exit_price
                        else:
                            costs = self.cost_model.calculate_costs(
                                order_side=OrderSide.BUY,
                                order_qty=order_qty,
                                open_price=exit_price,
                                signal_bar=bar,
                                instrument=instrument,
                                signal_atr=atr_series[i] if atr_series else None,
                            )
                            fill_price = (
                                exit_price
                                + (costs.spread_price / Decimal("2"))
                                + costs.slippage_price
                            )
                        fill_price = _quantize_price(fill_price, tick_size, OrderSide.BUY)

                        fill_event = FillEvent(
                            fill_id=uuid4(),
                            bar_index=i,
                            timestamp_ns=bar.bar_end_ns,
                            side=OrderSide.BUY,
                            order_type=OrderType.MARKET,
                            price=fill_price,
                            qty=order_qty,
                            cost=costs,
                            reason=exit_reason or "stop_loss",
                        )
                        fills.append(fill_event)
                        total_comm += costs.commission
                        cash -= (fill_price * order_qty) + costs.commission

                        pnl = (position.entry_price - fill_price) * order_qty - costs.commission
                        ret = pnl / (position.entry_price * order_qty)
                        trade_returns.append(ret)

                        position = PositionState()

                    elif tp_triggered and tp_price is not None:
                        # Intrabar take-profit triggered on Short (gap-through: bar_open < tp_price)
                        exit_price = bar_open if bar_open < tp_price else tp_price
                        order_qty = position.qty

                        if alpha_fixed_unit:
                            costs = ExecutionCost(
                                spread_bps=Decimal("0"),
                                spread_price=Decimal("0"),
                                slippage_bps=Decimal("0"),
                                slippage_price=Decimal("0"),
                                commission=Decimal("0"),
                            )
                            fill_price = exit_price
                        else:
                            costs = self.cost_model.calculate_costs(
                                order_side=OrderSide.BUY,
                                order_qty=order_qty,
                                open_price=exit_price,
                                signal_bar=bar,
                                instrument=instrument,
                                signal_atr=atr_series[i] if atr_series else None,
                            )
                            fill_price = (
                                exit_price
                                + (costs.spread_price / Decimal("2"))
                                + costs.slippage_price
                            )
                        fill_price = _quantize_price(fill_price, tick_size, OrderSide.BUY)

                        fill_event = FillEvent(
                            fill_id=uuid4(),
                            bar_index=i,
                            timestamp_ns=bar.bar_end_ns,
                            side=OrderSide.BUY,
                            order_type=OrderType.LIMIT,
                            price=fill_price,
                            qty=order_qty,
                            cost=costs,
                            reason="take_profit",
                        )
                        fills.append(fill_event)
                        total_comm += costs.commission
                        cash -= (fill_price * order_qty) + costs.commission

                        pnl = (position.entry_price - fill_price) * order_qty - costs.commission
                        ret = pnl / (position.entry_price * order_qty)
                        trade_returns.append(ret)

                        position = PositionState()

                    else:
                        # Position survived intrabar: update low, breakeven, trailing stop
                        if bar_low < position.lowest_low_since_entry:
                            new_low = bar_low
                        else:
                            new_low = position.lowest_low_since_entry

                        curr_stop = position.stop_price
                        be_triggered = position.breakeven_triggered

                        # Short breakeven: ratchet stop down to entry price when 1R reached
                        if (
                            spec.exit.stop is not None
                            and spec.exit.stop.breakeven_at_r is not None
                            and not be_triggered
                            and position.initial_risk is not None
                            and position.initial_risk > Decimal("0")
                        ):
                            be_threshold = position.entry_price - (
                                spec.exit.stop.breakeven_at_r * position.initial_risk
                            )
                            if new_low <= be_threshold:
                                be_triggered = True
                                if curr_stop is None or position.entry_price < curr_stop:
                                    curr_stop = position.entry_price

                        curr_trail = position.trailing_stop_price
                        if spec.exit.trailing_stop is not None:
                            risk_r = position.initial_risk
                            act_r = spec.exit.trailing_stop.activation_r
                            activation_threshold = (
                                position.entry_price - (act_r * risk_r)
                                if risk_r is not None
                                else position.entry_price
                            )

                            current_atr = (
                                atr_series[i] if atr_series and i < len(atr_series) else None
                            )
                            if curr_trail is not None or new_low <= activation_threshold:
                                if current_atr is not None:
                                    trail_k = spec.exit.trailing_stop.k
                                    raw_candidate = new_low + (trail_k * current_atr)
                                    trail_candidate = min(position.entry_price, raw_candidate)
                                    if curr_trail is None or trail_candidate < curr_trail:
                                        curr_trail = trail_candidate
                                elif curr_trail is None:
                                    curr_trail = position.entry_price

                        position = PositionState(
                            side=position.side,
                            qty=position.qty,
                            entry_price=position.entry_price,
                            entry_bar_index=position.entry_bar_index,
                            entry_timestamp_ns=position.entry_timestamp_ns,
                            stop_price=curr_stop,
                            trailing_stop_price=curr_trail,
                            highest_high_since_entry=position.highest_high_since_entry,
                            lowest_low_since_entry=new_low,
                            initial_risk=position.initial_risk,
                            breakeven_triggered=be_triggered,
                        )

                        # Time-stop check for Short
                        if (
                            spec.exit.time_stop_bars is not None
                            and (i - position.entry_bar_index) >= spec.exit.time_stop_bars
                        ):
                            current_atr = (
                                atr_series[i] if atr_series and i < len(atr_series) else None
                            )
                            pending_order = {
                                "side": OrderSide.BUY,
                                "qty": position.qty,
                                "reason": "time_stop",
                                "signal_bar": bar,
                                "signal_atr": current_atr,
                            }

                # 3. Bar-Close Signal Generation (t_dec = bar_end)
                bar_dt = bar.availability_time

                if position.side == PositionSide.LONG and pending_order is None:
                    # Check session-close exit
                    if spec.context and SessionEvaluator.is_session_close(
                        bar_dt, spec.context.session
                    ):
                        current_atr = atr_series[i] if atr_series and i < len(atr_series) else None
                        pending_order = {
                            "side": OrderSide.SELL,
                            "qty": position.qty,
                            "reason": "session_close",
                            "signal_bar": bar,
                            "signal_atr": current_atr,
                        }
                    # Evaluate exit condition at closed bar index i (or signal-shifted index)
                    elif spec.exit.signal is not None:
                        eval_idx = (i - signal_shift) % total_candles if signal_shift else i
                        should_exit = (
                            precomputed_exit_signals[eval_idx]
                            if precomputed_exit_signals is not None
                            else evaluate_exit_signal(spec.exit, resolved_features, eval_idx)
                        )
                        if should_exit:
                            current_atr = (
                                atr_series[i] if atr_series and i < len(atr_series) else None
                            )
                            pending_order = {
                                "side": OrderSide.SELL,
                                "qty": position.qty,
                                "reason": "exit_signal",
                                "signal_bar": bar,
                                "signal_atr": current_atr,
                            }

                elif position.side == PositionSide.SHORT and pending_order is None:
                    # Check session-close exit for Short
                    if spec.context and SessionEvaluator.is_session_close(
                        bar_dt, spec.context.session
                    ):
                        current_atr = atr_series[i] if atr_series and i < len(atr_series) else None
                        pending_order = {
                            "side": OrderSide.BUY,
                            "qty": position.qty,
                            "reason": "session_close",
                            "signal_bar": bar,
                            "signal_atr": current_atr,
                        }
                    # Evaluate exit condition at closed bar index i for Short
                    elif spec.exit.signal is not None:
                        eval_idx = (i - signal_shift) % total_candles if signal_shift else i
                        should_exit = (
                            precomputed_exit_signals[eval_idx]
                            if precomputed_exit_signals is not None
                            else evaluate_exit_signal(spec.exit, resolved_features, eval_idx)
                        )
                        if should_exit:
                            current_atr = (
                                atr_series[i] if atr_series and i < len(atr_series) else None
                            )
                            pending_order = {
                                "side": OrderSide.BUY,
                                "qty": position.qty,
                                "reason": "exit_signal",
                                "signal_bar": bar,
                                "signal_atr": current_atr,
                            }

                elif position.side == PositionSide.FLAT and pending_order is None:
                    context_permitted = evaluate_bar_context(
                        dt_utc=bar_dt,
                        context=spec.context,
                        news_evaluator=self.news_evaluator,
                        instrument_currencies=instrument_ccys,
                    )
                    if context_permitted:
                        # Evaluate entry condition at closed bar index i (or signal-shifted index)
                        eval_idx = (i - signal_shift) % total_candles if signal_shift else i
                        should_enter = (
                            precomputed_entry_signals[eval_idx]
                            if precomputed_entry_signals is not None
                            else evaluate_entry_rule(spec.entry, resolved_features, eval_idx)
                        )
                        if should_enter:
                            current_atr = (
                                atr_series[i] if atr_series and i < len(atr_series) else None
                            )
                            # Position sizing: check custom sizing model or default fixed fractional
                            if alpha_fixed_unit:
                                target_qty = Decimal("1")
                            elif self.sizing_model is not None:
                                target_qty = self.sizing_model.calculate_qty(
                                    equity=cash,
                                    close_price=bar_close,
                                    step_size=step_size,
                                    atr=current_atr,
                                )
                            else:
                                risk_frac = spec.risk_and_sizing.risk_fraction
                                risk_capital = cash * risk_frac
                                # Calculate stop distance for volatility/risk-adjusted sizing
                                stop_dist: Decimal | None = None
                                if "sl_pips" in spec.parameters and "pip_size" in spec.parameters:
                                    stop_dist = Decimal(str(spec.parameters["sl_pips"])) * Decimal(
                                        str(spec.parameters["pip_size"])
                                    )
                                elif (
                                    spec.exit.stop
                                    and spec.exit.stop.type == "atr_multiple"
                                    and current_atr
                                ):
                                    stop_dist = spec.exit.stop.k * current_atr

                                if stop_dist is not None and stop_dist > Decimal("0"):
                                    raw_qty = risk_capital / stop_dist
                                    max_lev = (
                                        Decimal("5.0")
                                        if instrument.product_type == "crypto"
                                        else Decimal("20.0")
                                    )
                                    max_qty = (
                                        (cash * max_lev) / bar_close
                                        if bar_close > Decimal("0")
                                        else Decimal("0")
                                    )
                                    target_qty = min(raw_qty, max_qty)
                                else:
                                    target_qty = (
                                        risk_capital / bar_close
                                        if bar_close > Decimal("0")
                                        else Decimal("0")
                                    )
                                target_qty = _quantize_qty(target_qty, step_size)

                            if not alpha_fixed_unit:
                                regime_scale = self.regime_selector.position_size_multiplier(
                                    spec, candles[: i + 1]
                                )
                                target_qty = _quantize_qty(target_qty * regime_scale, step_size)

                            # Enforce risk constraints circuit breaker if configured
                            if not alpha_fixed_unit and self.risk_constraints is not None:
                                proposed_notional = target_qty * bar_close
                                peak_eq = max(
                                    (eq for _, eq in equity_curve), default=self.initial_cash
                                )
                                permitted = self.risk_constraints.validate_new_order(
                                    current_equity=cash,
                                    peak_equity=peak_eq,
                                    daily_start_equity=cash,
                                    proposed_notional=proposed_notional,
                                )
                                if not permitted:
                                    target_qty = Decimal("0")

                            if target_qty > Decimal("0"):
                                is_short = bool(
                                    spec.universe.allowed_sides
                                    and "short" in spec.universe.allowed_sides
                                    and "long" not in spec.universe.allowed_sides
                                )
                                entry_side = OrderSide.SELL if is_short else OrderSide.BUY
                                pending_order = {
                                    "side": entry_side,
                                    "qty": target_qty,
                                    "reason": "entry",
                                    "signal_bar": bar,
                                    "signal_atr": current_atr,
                                }

                # 4. Mark to market equity at bar close
                if position.side == PositionSide.LONG:
                    pos_val = position.qty * bar_close
                    equity = cash + pos_val
                elif position.side == PositionSide.SHORT:
                    liability = position.qty * bar_close
                    equity = cash - liability
                else:
                    equity = cash
                equity_curve.append((bar.bar_end_ns, equity))

            final_account = SimulationAccount(
                cash=cash,
                equity=equity_curve[-1][1] if equity_curve else cash,
                realized_pnl=cash - self.initial_cash,
                total_commission=total_comm,
                position=position,
            )

            metrics = compute_metrics(
                initial_cash=self.initial_cash,
                final_cash=final_account.equity,
                total_commission=total_comm,
                fills=fills,
                equity_curve=equity_curve,
                trade_returns=trade_returns,
            )

            return SimulationResult(
                strategy_id=spec.strategy_id,
                account=final_account,
                fills=tuple(fills),
                metrics=metrics,
                equity_curve=tuple(equity_curve),
                trade_returns=tuple(trade_returns),
            )

    def evaluate_alpha_quality(
        self,
        spec: StrategySpec,
        candles: Sequence[NormalizedCandle],
        instrument: InstrumentSpecification,
    ) -> AlphaQualityResult:
        """Stage A: Raw unscaled alpha quality metrics evaluated with 1-unit fixed size."""
        sim_res = self.run(spec, candles, instrument, alpha_fixed_unit=True)
        trades = sim_res.metrics.total_trades
        wins = sim_res.metrics.winning_trades
        losses = sim_res.metrics.losing_trades
        win_rate = sim_res.metrics.win_rate
        expectancy = (
            sum(sim_res.trade_returns, Decimal("0")) / Decimal(len(sim_res.trade_returns))
            if sim_res.trade_returns
            else Decimal("0")
        )
        sharpe = _annualized_sharpe_ratio(sim_res.trade_returns)
        passes = (trades >= 1) and (expectancy > Decimal("0")) and (sharpe > Decimal("0"))
        return AlphaQualityResult(
            strategy_id=spec.strategy_id,
            total_trades=trades,
            winning_trades=wins,
            losing_trades=losses,
            win_rate=win_rate,
            raw_expectancy=expectancy,
            raw_sharpe=sharpe,
            raw_total_return_pct=sim_res.metrics.total_return_pct,
            passes_alpha_quality=passes,
        )

    def run_two_stage(
        self,
        spec: StrategySpec,
        candles: Sequence[NormalizedCandle],
        instrument: InstrumentSpecification,
    ) -> tuple[AlphaQualityResult, SimulationResult | None]:
        """Two-stage validation: Stage A (Alpha Quality) -> Stage B (Portfolio).

        If Stage A fails, Stage B is aborted with None. Sizing never rescues failed alpha.
        """
        alpha_res = self.evaluate_alpha_quality(spec, candles, instrument)
        if not alpha_res.passes_alpha_quality:
            return alpha_res, None
        portfolio_res = self.run(spec, candles, instrument, alpha_fixed_unit=False)
        return alpha_res, portfolio_res


BacktestEngine = AuthoritativeSimulator
