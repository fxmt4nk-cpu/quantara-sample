"""Execution cost multiplier stress testing (Phase 5, Milestone M6).

Evaluates strategy resilience under adverse slippage and spread widening:
- 1.0x (baseline)
- 1.5x (moderate stress)
- 2.0x (high stress)
- 3.0x (severe illiquidity / weekend blowout)
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from quantara.backtesting.costs import SessionAwareCostProfile
from quantara.backtesting.engine import AuthoritativeSimulator, prepare_feature_cache
from quantara.market_data import InstrumentSpecification, NormalizedCandle
from quantara.strategies.spec import StrategySpec
from quantara.validation.robustness_types import CostStressResult

__all__ = ["evaluate_cost_stress"]

DEFAULT_MULTIPLIERS = (
    Decimal("1.0"),
    Decimal("1.5"),
    Decimal("2.0"),
    Decimal("3.0"),
)


def evaluate_cost_stress(
    spec: StrategySpec,
    candles: Sequence[NormalizedCandle],
    instrument: InstrumentSpecification,
    multipliers: tuple[Decimal, ...] = DEFAULT_MULTIPLIERS,
) -> tuple[CostStressResult, ...]:
    """Run backtests across cost multipliers to evaluate performance degradation."""
    results: list[CostStressResult] = []
    feature_cache = prepare_feature_cache(spec, candles) if candles else None

    for mult in multipliers:
        cost_profile = SessionAwareCostProfile(cost_multiplier=mult)
        simulator = AuthoritativeSimulator(cost_model=cost_profile)
        sim_res = simulator.run(spec, candles, instrument, feature_cache=feature_cache)

        # Compute return metrics
        net_pnl = sim_res.metrics.net_pnl
        tot_ret = sim_res.metrics.total_return_pct
        is_prof = net_pnl > Decimal("0")

        # Annualized Sharpe approximation from trade returns
        trade_rets = sim_res.trade_returns
        if len(trade_rets) >= 2:
            import math

            float_rets = [float(r) for r in trade_rets]
            mean_r = math.fsum(float_rets) / len(float_rets)
            var_r = math.fsum((x - mean_r) ** 2 for x in float_rets) / (len(float_rets) - 1)
            std_r = math.sqrt(var_r)
            if std_r > 0.0:
                sharpe = Decimal(str(round((mean_r / std_r) * math.sqrt(252), 4)))
            else:
                sharpe = Decimal("0")
        else:
            sharpe = Decimal("0")

        total_trades = sim_res.metrics.total_trades
        expectancy = (
            (net_pnl / Decimal(total_trades))
            if total_trades > 0
            else Decimal("0")
        )

        results.append(
            CostStressResult(
                multiplier=mult,
                net_pnl=net_pnl,
                total_return_pct=tot_ret,
                sharpe_ratio=sharpe,
                is_profitable=is_prof,
                expectancy=expectancy,
            )
        )

    return tuple(results)
