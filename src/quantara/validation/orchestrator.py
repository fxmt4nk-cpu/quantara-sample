"""Purged walk-forward validation orchestrator (Phase 5, ADR-13).

Runs walk-forward optimization/validation across folds:
1. Slices data strictly per fold using purged and embargoed boundaries.
2. In-sample optimization/evaluation vs Out-of-sample forward verification.
3. Computes fold-level metrics and aggregate WFO efficiency ratio.
4. Enforces anti-leakage temporal ordering.
"""

from __future__ import annotations

import logging
import math
import os
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from quantara.analytics.regime import partition_wfo_by_regime
from quantara.backtesting.engine import BacktestEngine
from quantara.market_data import InstrumentSpecification, NormalizedCandle
from quantara.risk.kelly import calculate_binary_kelly, optimize_log_utility
from quantara.strategies.spec import (
    ExitRuleSpec,
    FeatureInputSpec,
    StopLossSpec,
    StrategySpec,
    TrailingStopSpec,
)
from quantara.validation.partitioning import generate_purged_wfo_folds, slice_candles_by_range
from quantara.validation.statistics import (
    aggregate_daily_period_returns,
    calculate_pooled_oos_bootstrap_ci,
    calculate_sqn,
    classify_sqn_rating,
)
from quantara.validation.types import CandidateEvaluation, ValidationPlan, WFOResult

__all__ = ["WalkForwardOrchestrator", "apply_parameters_to_spec"]

logger = logging.getLogger("quantara.validation.orchestrator")


_PARAM_INPUT_ALIASES: dict[str, tuple[tuple[str, str], ...]] = {
    "fast_period": (("ema_fast", "period"), ("mtf_bias", "fast_period")),
    "ema_fast_period": (("ema_fast", "period"),),
    "slow_period": (("ema_slow", "period"), ("mtf_bias", "slow_period")),
    "ema_slow_period": (("ema_slow", "period"),),
    "atr_fast_period": (("atr_fast", "period"),),
    "atr_slow_period": (("atr_slow", "period"),),
    "sma_fast_period": (("sma_fast", "period"),),
    "sma_slow_period": (("sma_slow", "period"),),
    "rsi_fast_period": (("rsi_fast", "period"),),
    "rsi_slow_period": (("rsi_slow", "period"),),
    "rsi_period": (("rsi", "period"),),
    "atr_period": (
        ("atr", "period"),
        ("atr_val", "period"),
        ("atr_percentile_rank", "period"),
        ("sweep_break", "atr_period"),
    ),
    "atr_rank_window": (("atr_percentile_rank", "window"),),
    "donchian_period": (("donchian", "period"),),
    "bollinger_period": (("bollinger", "period"),),
    "bollinger_k": (("bollinger", "k"),),
    "std_dev": (("bollinger", "k"),),
    "sweep_lookback": (("liquidity_sweep", "lookback"),),
    "sweep_hold_bars": (("liquidity_sweep", "hold_bars"),),
    "ob_displacement": (("order_block", "displacement_mult"),),
    "ob_hold_bars": (("order_block", "hold_bars"),),
    "atr_min_mult": (("sweep_break", "atr_min_mult"),),
    "body_pct": (("sweep_break", "body_pct"),),
    "int_len": (("sweep_break", "int_len"),),
}


def apply_parameters_to_spec(spec: StrategySpec, params: Mapping[str, Any]) -> StrategySpec:
    """Derive a candidate StrategySpec with overridden parameters and updated indicator inputs."""
    if not params:
        return spec
    new_params = dict(spec.parameters)
    for k, v in params.items():
        new_params[k] = str(v) if isinstance(v, (int, float, Decimal)) else str(v)

    new_inputs = []
    for inp in spec.inputs:
        inp_params = dict(inp.params)
        for k, v in params.items():
            if k in inp_params:
                inp_params[k] = str(v)
            elif k.startswith(f"{inp.id}_") and k[len(inp.id) + 1 :] in inp_params:
                inp_params[k[len(inp.id) + 1 :]] = str(v)
            elif k in _PARAM_INPUT_ALIASES:
                for target_id, target_param in _PARAM_INPUT_ALIASES[k]:
                    if inp.id == target_id and target_param in inp_params:
                        inp_params[target_param] = str(v)
        new_inputs.append(
            FeatureInputSpec(
                id=inp.id,
                feature=inp.feature,
                series=inp.series,
                params=inp_params,
            )
        )

    new_stop = spec.exit.stop
    be_r = (
        Decimal(str(params["breakeven_at_r"]))
        if "breakeven_at_r" in params
        else (new_stop.breakeven_at_r if new_stop else None)
    )
    if new_stop and "stop_atr_k" in params:
        new_stop = StopLossSpec(
            type=new_stop.type,
            k=Decimal(str(params["stop_atr_k"])),
            atr_id=new_stop.atr_id,
            lookback_bars=new_stop.lookback_bars,
            buffer_ticks=new_stop.buffer_ticks,
            breakeven_at_r=be_r,
        )
    elif new_stop and "atr_k" in params and new_stop.type == "atr_multiple":
        new_stop = StopLossSpec(
            type=new_stop.type,
            k=Decimal(str(params["atr_k"])),
            atr_id=new_stop.atr_id,
            lookback_bars=new_stop.lookback_bars,
            buffer_ticks=new_stop.buffer_ticks,
            breakeven_at_r=be_r,
        )
    elif new_stop and "atr_multiplier" in params and new_stop.type == "atr_multiple":
        new_stop = StopLossSpec(
            type=new_stop.type,
            k=Decimal(str(params["atr_multiplier"])),
            atr_id=new_stop.atr_id,
            lookback_bars=new_stop.lookback_bars,
            buffer_ticks=new_stop.buffer_ticks,
            breakeven_at_r=be_r,
        )
    elif new_stop and "stop_loss_pct" in params and new_stop.type == "fixed_pct":
        new_stop = StopLossSpec(
            type=new_stop.type,
            k=Decimal(str(params["stop_loss_pct"])),
            atr_id=new_stop.atr_id,
            lookback_bars=new_stop.lookback_bars,
            buffer_ticks=new_stop.buffer_ticks,
            breakeven_at_r=be_r,
        )
    elif new_stop and be_r is not None:
        new_stop = StopLossSpec(
            type=new_stop.type,
            k=new_stop.k,
            atr_id=new_stop.atr_id,
            lookback_bars=new_stop.lookback_bars,
            buffer_ticks=new_stop.buffer_ticks,
            breakeven_at_r=be_r,
        )

    new_trailing = spec.exit.trailing_stop
    if new_trailing and "trail_atr_k" in params:
        new_trailing = TrailingStopSpec(
            type=new_trailing.type,
            k=Decimal(str(params["trail_atr_k"])),
            activation_r=new_trailing.activation_r,
            atr_id=new_trailing.atr_id,
        )

    new_target_r = spec.exit.target_r
    if "target_r" in params and params["target_r"] is not None:
        new_target_r = Decimal(str(params["target_r"]))
    elif "rr_mult" in params and params["rr_mult"] is not None:
        new_target_r = Decimal(str(params["rr_mult"]))

    new_time_stop = spec.exit.time_stop_bars
    if "time_stop_bars" in params and params["time_stop_bars"] is not None:
        parsed_ts = int(params["time_stop_bars"])
        if parsed_ts > 0:
            new_time_stop = parsed_ts

    new_exit = ExitRuleSpec(
        signal=spec.exit.signal,
        stop=new_stop,
        trailing_stop=new_trailing,
        time_stop_bars=new_time_stop,
        target_r=new_target_r,
    )

    return StrategySpec(
        schema_version=spec.schema_version,
        strategy_key=spec.strategy_key,
        hypothesis_id=spec.hypothesis_id,
        hypothesis_lineage_id=spec.hypothesis_lineage_id,
        universe=spec.universe,
        inputs=tuple(new_inputs),
        entry=spec.entry,
        exit=new_exit,
        execution=spec.execution,
        risk_and_sizing=spec.risk_and_sizing,
        parameters=new_params,
        context=spec.context,
    )


def _annualized_sharpe(returns: tuple[Decimal, ...], periods_per_year: int = 252) -> Decimal:
    """Calculate annualized Sharpe ratio from periodic returns. Zero tolerance on zero volatility (ADR-12)."""
    if len(returns) < 2:
        return Decimal("0")
    n = Decimal(len(returns))
    mean_ret = sum(returns, Decimal("0")) / n
    variance = sum((r - mean_ret) ** 2 for r in returns) / (n - Decimal("1"))
    if variance <= Decimal("0"):
        return Decimal("0")
    std_dev = variance.sqrt()
    if std_dev == Decimal("0"):
        return Decimal("0")
    ann_factor = Decimal(str(round(math.sqrt(periods_per_year), 8)))
    sharpe = (mean_ret / std_dev) * ann_factor
    return Decimal(str(round(float(sharpe), 6)))


def _calculate_equity_sharpe(
    equity_curve: Sequence[tuple[int, Decimal]], initial_cash: Decimal
) -> tuple[Decimal, list[Decimal]]:
    """Aggregate MTM equity curve to daily closing returns and calculate annualized Sharpe (ADR-12, ADR-14)."""
    daily_equity: dict[str, Decimal] = {}
    for timestamp_ns, equity in equity_curve:
        day_key = datetime.fromtimestamp(timestamp_ns / 1_000_000_000, tz=UTC).strftime(
            "%Y-%m-%d"
        )
        daily_equity[day_key] = equity

    daily_vals = [daily_equity[k] for k in sorted(daily_equity.keys())]
    daily_returns: list[Decimal] = []
    prev_day_eq = initial_cash
    for eq in daily_vals:
        if prev_day_eq > Decimal("0"):
            daily_returns.append((eq - prev_day_eq) / prev_day_eq)
        prev_day_eq = eq

    if len(daily_returns) >= 2:
        return _annualized_sharpe(tuple(daily_returns), periods_per_year=252), daily_returns

    period_returns: list[Decimal] = []
    prev_eq = initial_cash
    for _, equity in equity_curve:
        if prev_eq > Decimal("0"):
            period_returns.append((equity - prev_eq) / prev_eq)
        prev_eq = equity

    if period_returns:
        return _annualized_sharpe(tuple(period_returns), periods_per_year=252), period_returns
    return Decimal("0"), []


_aggregate_daily_returns = aggregate_daily_period_returns


class WalkForwardOrchestrator:
    """Orchestrator for Purged Walk-Forward Optimization across folds."""

    def __init__(
        self,
        engine: BacktestEngine | None = None,
        fitness_metric: str = "sharpe",
        pooled_oos_enabled: bool | None = None,
    ) -> None:
        self.engine = engine or BacktestEngine()
        self.fitness_metric = fitness_metric
        self.pooled_oos_enabled = (
            (os.getenv("QUANTARA_POOLED_OOS_ENABLED", "0") == "1")
            if pooled_oos_enabled is None
            else bool(pooled_oos_enabled)
        )

    def evaluate_strategy(
        self,
        spec: StrategySpec,
        candles: Sequence[NormalizedCandle],
        instrument: InstrumentSpecification,
        plan: ValidationPlan,
    ) -> WFOResult:
        """Execute purged walk-forward validation for a strategy spec across plan folds."""
        folds = generate_purged_wfo_folds(
            candles=candles,
            num_folds=plan.num_folds,
            purge_pct=plan.purge_pct,
            embargo_pct=plan.embargo_pct,
        )

        candidates = plan.search_space.generate_candidates()
        fold_evaluations: list[CandidateEvaluation] = []
        train_sharpes: list[Decimal] = []
        test_sharpes: list[Decimal] = []
        test_returns: list[Decimal] = []
        test_period_returns: dict[int, Decimal] = {}
        candidate_matrix: list[list[Decimal]] = []

        for fold in folds:
            train_candles = slice_candles_by_range(candles, fold.train_start_ns, fold.train_end_ns)
            test_candles = slice_candles_by_range(candles, fold.test_start_ns, fold.test_end_ns)

            best_spec = spec
            best_params: dict[str, Any] = {}
            best_train_score = Decimal("-999999")
            best_train_sharpe = Decimal("-999999")
            best_train_return = Decimal("0")
            fold_candidate_scores: list[Decimal] = []

            for cand_params in candidates:
                cand_spec = apply_parameters_to_spec(spec, cand_params)
                try:
                    train_result = self.engine.run(cand_spec, train_candles, instrument)
                    cand_sharpe, _ = _calculate_equity_sharpe(train_result.equity_curve, self.engine.initial_cash)
                    if self.fitness_metric == "geometric_growth":
                        cand_score = optimize_log_utility(train_result.trade_returns)
                    elif self.fitness_metric == "composite":
                        growth = optimize_log_utility(train_result.trade_returns)
                        cand_score = cand_sharpe * Decimal("0.5") + (growth * Decimal("10.0"))
                    else:
                        cand_score = cand_sharpe
                except Exception as exc:
                    logger.debug("Skipping invalid candidate parameter set %s: %s", cand_params, exc)
                    cand_sharpe = Decimal("-999999")
                    cand_score = Decimal("-999999")
                fold_candidate_scores.append(cand_score)

                if cand_score > best_train_score:
                    best_train_score = cand_score
                    best_train_sharpe = cand_sharpe
                    best_train_return = train_result.metrics.total_return_pct
                    best_spec = cand_spec
                    best_params = dict(cand_params)

            candidate_matrix.append(fold_candidate_scores)
            train_sharpes.append(best_train_sharpe)

            # FIX 2: Freeze winning training spec, evaluate on out-of-sample test fold
            # Engine already closes/marks positions at final bar per ADR-14
            frozen_spec = best_spec
            test_result = self.engine.run(frozen_spec, test_candles, instrument)

            # FIX 2: Calculate test Sharpe from equity-curve daily MTM returns (Decimal arithmetic)
            test_equity_returns: list[Decimal] = []
            previous_equity = self.engine.initial_cash
            for timestamp_ns, equity in test_result.equity_curve:
                if previous_equity > Decimal("0"):
                    period_ret = (equity - previous_equity) / previous_equity
                    test_period_returns[timestamp_ns] = period_ret
                    test_equity_returns.append(period_ret)
                previous_equity = equity

            test_sharpe, _ = _calculate_equity_sharpe(test_result.equity_curve, self.engine.initial_cash)
            test_sharpes.append(test_sharpe)
            test_returns.append(test_result.metrics.total_return_pct)

            # Compute Out-of-Sample Kelly fraction
            pos_trades = [r for r in test_result.trade_returns if r > Decimal("0")]
            neg_trades = [abs(r) for r in test_result.trade_returns if r < Decimal("0")]
            if pos_trades and neg_trades:
                win_p = Decimal(len(pos_trades)) / Decimal(len(test_result.trade_returns))
                avg_win = sum(pos_trades, Decimal("0")) / Decimal(len(pos_trades))
                avg_loss = sum(neg_trades, Decimal("0")) / Decimal(len(neg_trades))
                payoff_b = avg_win / avg_loss if avg_loss > Decimal("0") else Decimal("0")
                test_kelly = calculate_binary_kelly(win_p, payoff_b).quantize(Decimal("0.0001"))
            else:
                test_kelly = Decimal("0")

            # Compute Out-of-Sample Empirical Geometric Growth %
            if test_result.trade_returns:
                log_sum = Decimal("0")
                for r in test_result.trade_returns:
                    val = Decimal("1.0") + r
                    if val > Decimal("0"):
                        log_sum += Decimal(str(round(math.log(float(val)), 8)))
                test_growth = (log_sum / Decimal(len(test_result.trade_returns))) * Decimal("100")
            else:
                test_growth = Decimal("0")

            # Compute Out-of-Sample Van Tharp System Quality Number (SQN)
            sqn_res = calculate_sqn(test_result.trade_returns)

            eval_item = CandidateEvaluation(
                fold_index=fold.fold_index,
                train_return_pct=best_train_return,
                train_sharpe=best_train_sharpe,
                test_return_pct=test_result.metrics.total_return_pct,
                test_sharpe=test_sharpe,
                test_max_drawdown_pct=test_result.metrics.max_drawdown_pct,
                test_trades=test_result.metrics.total_trades,
                selected_parameters=best_params,
                test_wins=test_result.metrics.winning_trades,
                test_losses=test_result.metrics.losing_trades,
                test_expectancy=(
                    sum(test_result.trade_returns, Decimal("0"))
                    / Decimal(len(test_result.trade_returns))
                    if test_result.trade_returns
                    else Decimal("0")
                ),
                test_kelly_fraction=test_kelly,
                test_geometric_growth_pct=test_growth,
                test_sqn=sqn_res.sqn_value,
            )
            fold_evaluations.append(eval_item)

        num_f = len(fold_evaluations)
        if num_f == 0:
            raise ValueError("No folds evaluated successfully")

        # FIX 2: Gate B minimum 10 aggregate test trades before WFO efficiency calculation
        overall_winning_params = (
            dict(fold_evaluations[0].selected_parameters)
            if fold_evaluations and fold_evaluations[0].selected_parameters
            else {}
        )
        regime_partition = partition_wfo_by_regime(
            test_period_returns=tuple(sorted(test_period_returns.items())),
            candles=candles,
        )

        total_test_trades = sum(fold.test_trades for fold in fold_evaluations)
        if total_test_trades < 10:
            # TRADE_COUNT_DEFICIT: return failing WFO result
            return WFOResult(
                strategy_id=spec.strategy_id,
                hypothesis_lineage_id=plan.hypothesis_lineage_id,
                num_folds=num_f,
                fold_evaluations=tuple(fold_evaluations),
                mean_test_sharpe=Decimal("0"),
                mean_test_return_pct=Decimal("0"),
                wfo_efficiency_ratio=Decimal("0"),
                passes_walk_forward=False,
                candidate_matrix=tuple(tuple(r) for r in candidate_matrix),
                test_period_returns=tuple(sorted(test_period_returns.items())),
                winning_parameters=overall_winning_params,
                mean_test_kelly=Decimal("0"),
                mean_geometric_growth_pct=Decimal("0"),
                mean_test_sqn=Decimal("0"),
                sqn_rating="POOR",
                per_regime_sharpe=regime_partition.per_regime_sharpe,
                per_regime_trades=regime_partition.per_regime_trades,
                valid_regimes=regime_partition.valid_regimes,
            )

        mean_train_sharpe = sum(train_sharpes, Decimal("0")) / Decimal(num_f)
        mean_test_sharpe = sum(test_sharpes, Decimal("0")) / Decimal(num_f)
        mean_test_return = sum(test_returns, Decimal("0")) / Decimal(num_f)
        mean_test_kelly = sum((f.test_kelly_fraction for f in fold_evaluations), Decimal("0")) / Decimal(num_f)
        mean_test_growth = sum((f.test_geometric_growth_pct for f in fold_evaluations), Decimal("0")) / Decimal(num_f)
        mean_test_sqn = sum((f.test_sqn for f in fold_evaluations), Decimal("0")) / Decimal(num_f)
        overall_sqn_rating = classify_sqn_rating(mean_test_sqn)

        # WFO Efficiency Ratio = Mean Test Sharpe / Mean Train Sharpe (clipped if train <= 0)
        if mean_train_sharpe > Decimal("0"):
            efficiency_ratio = mean_test_sharpe / mean_train_sharpe
        else:
            efficiency_ratio = Decimal("0")

        fold_mean_test_sharpe = mean_test_sharpe
        underpowered_fold_count = sum(1 for f in fold_evaluations if f.test_trades < 15)
        daily_oos = _aggregate_daily_returns(test_period_returns)
        pooled_oos_sharpe, pooled_oos_ci_lower = calculate_pooled_oos_bootstrap_ci(daily_oos)
        pooled_efficiency = (
            pooled_oos_sharpe / mean_train_sharpe if mean_train_sharpe > Decimal("0") else Decimal("0")
        )

        # Default (flagged OFF): strict per-fold mean Sharpe > 0 and efficiency >= 0.5
        passes = (mean_test_sharpe > Decimal("0")) and (efficiency_ratio >= Decimal("0.5"))
        pooled_oos_used = False

        if self.pooled_oos_enabled:
            if underpowered_fold_count == 0:
                passes = passes and (pooled_oos_ci_lower >= Decimal("0"))
            else:
                pooled_oos_used = True
                mean_test_sharpe = pooled_oos_sharpe
                efficiency_ratio = pooled_efficiency
                passes = (
                    (total_test_trades >= 30)
                    and (pooled_oos_sharpe > Decimal("0"))
                    and (pooled_efficiency >= Decimal("0.5"))
                    and (pooled_oos_ci_lower > Decimal("0"))
                )

        # FIX 2: Return winning optimized spec candidate for downstream robustness
        return WFOResult(
            strategy_id=spec.strategy_id,
            hypothesis_lineage_id=plan.hypothesis_lineage_id,
            num_folds=num_f,
            fold_evaluations=tuple(fold_evaluations),
            mean_test_sharpe=mean_test_sharpe,
            mean_test_return_pct=mean_test_return,
            wfo_efficiency_ratio=efficiency_ratio,
            passes_walk_forward=passes,
            candidate_matrix=tuple(tuple(r) for r in candidate_matrix),
            test_period_returns=tuple(sorted(test_period_returns.items())),
            winning_parameters=overall_winning_params,
            mean_test_kelly=mean_test_kelly,
            mean_geometric_growth_pct=mean_test_growth,
            mean_test_sqn=mean_test_sqn.quantize(Decimal("0.01")),
            sqn_rating=overall_sqn_rating,
            per_regime_sharpe=regime_partition.per_regime_sharpe,
            per_regime_trades=regime_partition.per_regime_trades,
            valid_regimes=regime_partition.valid_regimes,
            pooled_oos_used=pooled_oos_used,
            pooled_oos_sharpe=pooled_oos_sharpe,
            pooled_oos_ci_lower=pooled_oos_ci_lower,
            pooled_oos_efficiency_ratio=pooled_efficiency,
            fold_mean_test_sharpe=fold_mean_test_sharpe,
            underpowered_fold_count=underpowered_fold_count,
        )
