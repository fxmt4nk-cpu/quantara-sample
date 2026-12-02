"""Parameter neighborhood plateau testing (Phase 5, Milestone M6).

Tests whether an optimal strategy sits on a stable parameter plateau
or a brittle overfit spike/cliff:
1. Perturbs key parameter values by +/- delta (e.g. fast/slow period +/- 1, 2).
2. Runs backtest across neighborhood points.
3. Checks if performance degrades smoothly (plateau) or collapses abruptly (cliff).
"""

from __future__ import annotations

import contextlib
import math
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from quantara.backtesting.engine import AuthoritativeSimulator
from quantara.market_data import InstrumentSpecification, NormalizedCandle
from quantara.strategies.spec import StrategySpec
from quantara.validation.orchestrator import apply_parameters_to_spec
from quantara.validation.robustness_types import NeighborhoodPlateauResult

__all__ = ["evaluate_neighborhood_plateau", "evaluate_multi_parameter_plateau"]


def _calc_sharpe(returns: tuple[Decimal, ...]) -> Decimal:
    if len(returns) < 2:
        return Decimal("0")
    float_rets = [float(r) for r in returns]
    n = len(float_rets)
    mean_r = math.fsum(float_rets) / n
    var_r = math.fsum((x - mean_r) ** 2 for x in float_rets) / (n - 1)
    std_r = math.sqrt(var_r)
    if std_r == 0.0:
        return Decimal("0")
    return Decimal(str(round((mean_r / std_r) * math.sqrt(252), 4)))


def evaluate_neighborhood_plateau(
    spec: StrategySpec,
    candles: Sequence[NormalizedCandle],
    instrument: InstrumentSpecification,
    parameter_name: str = "period",
    deltas: tuple[int, ...] = (-2, -1, 0, 1, 2),
    max_cliff_drop_pct: Decimal = Decimal("0.5"),  # 50% max drop between adjacent neighbors
    simulator: AuthoritativeSimulator | None = None,
) -> NeighborhoodPlateauResult:
    """Evaluate parameter perturbation stability across adjacent integer or Decimal neighbors.

    FIX 1: Gate D plateau check now requires:
    - Baseline (delta=0) Sharpe > 0
    - Total trades across all deltas >= 5
    Returns is_plateau=False with NON_PROFITABLE_BASELINE if baseline nonpositive.
    """
    raw_val: object | None = None

    # Check inputs first for backwards compatibility (exact key or <input_id>_<key>)
    for inp in spec.inputs:
        if parameter_name in inp.params:
            raw_val = inp.params[parameter_name]
            break
        if parameter_name.startswith(f"{inp.id}_"):
            sub_k = parameter_name[len(inp.id) + 1 :]
            if sub_k in inp.params:
                raw_val = inp.params[sub_k]
                break

    # If not in inputs, check top-level parameters
    if raw_val is None and parameter_name in spec.parameters:
        raw_val = spec.parameters[parameter_name]

    base_val_int: int | None = None
    base_val_dec: Decimal | None = None
    if raw_val is not None and not isinstance(raw_val, bool):
        with contextlib.suppress(ValueError, TypeError):
            base_val_int = int(raw_val) if isinstance(raw_val, (int, float)) else int(str(raw_val))
        if base_val_int is None:
            with contextlib.suppress(Exception):
                dec = Decimal(str(raw_val))
                if dec.is_finite() and dec > Decimal("0"):
                    base_val_dec = dec

    if base_val_int is None and base_val_dec is None:
        raise ValueError(
            f"Parameter '{parameter_name}' not found in any StrategySpec feature inputs or parameters"
        )

    sim = simulator or AuthoritativeSimulator()
    tested_values: list[str] = []
    neighbor_sharpes: list[Decimal] = []
    total_trades = 0
    baseline_idx: int | None = None

    if base_val_int is not None:
        candidate_vals: list[tuple[int | Decimal, bool]] = []
        for delta in deltas:
            cand_int = base_val_int + delta
            if cand_int > 0:
                candidate_vals.append((cand_int, delta == 0))
    else:
        assert base_val_dec is not None
        multipliers = (Decimal("0.8"), Decimal("0.9"), Decimal("1.0"), Decimal("1.1"), Decimal("1.2"))
        candidate_vals = [
            ((base_val_dec * m).quantize(Decimal("0.0001")).normalize(), m == Decimal("1.0"))
            for m in multipliers
        ]

    for new_val, is_base in candidate_vals:
        perturbed_spec = apply_parameters_to_spec(spec, {parameter_name: new_val})
        sim_res = sim.run(perturbed_spec, candles, instrument)
        sharpe = _calc_sharpe(sim_res.trade_returns)
        if is_base:
            baseline_idx = len(tested_values)
        tested_values.append(str(new_val))
        neighbor_sharpes.append(sharpe)
        total_trades += len(sim_res.trade_returns)

    base_value_str = str(base_val_int if base_val_int is not None else base_val_dec)
    baseline_sharpe = neighbor_sharpes[baseline_idx] if baseline_idx is not None else Decimal("0")

    # Reject if baseline is nonpositive or insufficient trades (before checking neighbor count)
    if baseline_sharpe <= Decimal("0"):
        return NeighborhoodPlateauResult(
            parameter_name=parameter_name,
            base_value=base_value_str,
            tested_values=tuple(tested_values),
            neighbor_sharpes=tuple(neighbor_sharpes),
            is_plateau=False,
            cliff_drop_pct=Decimal("999"),
            reason="NON_PROFITABLE_BASELINE",
        )

    if total_trades < 5:
        return NeighborhoodPlateauResult(
            parameter_name=parameter_name,
            base_value=base_value_str,
            tested_values=tuple(tested_values),
            neighbor_sharpes=tuple(neighbor_sharpes),
            is_plateau=False,
            cliff_drop_pct=Decimal("999"),
            reason="INSUFFICIENT_TRADES",
        )

    # If we have <2 neighbors after baseline check, still require the above guards passed
    if len(neighbor_sharpes) < 2:
        return NeighborhoodPlateauResult(
            parameter_name=parameter_name,
            base_value=base_value_str,
            tested_values=tuple(tested_values),
            neighbor_sharpes=tuple(neighbor_sharpes),
            is_plateau=True,  # Single valid baseline with positive Sharpe and >=5 trades
            cliff_drop_pct=Decimal("0"),
            reason=None,
        )

    # Calculate max drop between adjacent tested neighbors
    max_drop = Decimal("0")
    for i in range(len(neighbor_sharpes) - 1):
        s1 = neighbor_sharpes[i]
        s2 = neighbor_sharpes[i + 1]
        if s1 > Decimal("0"):
            drop = (s1 - s2) / s1 if s2 < s1 else Decimal("0")
            if drop > max_drop:
                max_drop = drop

    is_plateau = max_drop <= max_cliff_drop_pct

    return NeighborhoodPlateauResult(
        parameter_name=parameter_name,
        base_value=base_value_str,
        tested_values=tuple(tested_values),
        neighbor_sharpes=tuple(neighbor_sharpes),
        is_plateau=is_plateau,
        cliff_drop_pct=max_drop,
        reason=None,
    )


def _spec_effective_signature(spec: StrategySpec) -> tuple[Any, ...]:
    """Capture structural/execution parts of StrategySpec excluding metadata parameters."""
    return (
        tuple((inp.id, inp.feature, inp.series, tuple(sorted(inp.params.items()))) for inp in spec.inputs),
        spec.exit.time_stop_bars,
        spec.exit.target_r,
        (
            spec.exit.stop.type,
            spec.exit.stop.k,
            spec.exit.stop.breakeven_at_r,
        )
        if spec.exit.stop
        else None,
        (
            spec.exit.trailing_stop.type,
            spec.exit.trailing_stop.k,
            spec.exit.trailing_stop.activation_r,
        )
        if spec.exit.trailing_stop
        else None,
    )


def evaluate_multi_parameter_plateau(
    spec: StrategySpec,
    candles: Sequence[NormalizedCandle],
    instrument: InstrumentSpecification,
    max_cliff_drop_pct: Decimal = Decimal("0.5"),
) -> tuple[NeighborhoodPlateauResult, ...]:
    """Discover effective integer/Decimal parameters and evaluate parameter neighborhood stability."""
    param_names: set[str] = set(spec.parameters.keys())
    input_key_counts: dict[str, int] = {}
    for inp in spec.inputs:
        for k in inp.params:
            input_key_counts[k] = input_key_counts.get(k, 0) + 1
    for inp in spec.inputs:
        for k in inp.params:
            if input_key_counts[k] == 1 or k in spec.parameters:
                param_names.add(k)
            else:
                param_names.add(f"{inp.id}_{k}")

    base_sig = _spec_effective_signature(spec)
    effective_params: list[str] = []
    for p in sorted(param_names):
        val = spec.parameters.get(p)
        if val is None:
            for inp in spec.inputs:
                if p in inp.params:
                    val = inp.params[p]
                    break
                if p.startswith(f"{inp.id}_") and p[len(inp.id) + 1 :] in inp.params:
                    val = inp.params[p[len(inp.id) + 1 :]]
                    break
        if val is None or isinstance(val, bool):
            continue
        probe: int | Decimal | None = None
        with contextlib.suppress(ValueError, TypeError):
            probe = (int(val) if isinstance(val, (int, float)) else int(str(val))) + 1
        if probe is None:
            with contextlib.suppress(Exception):
                dec = Decimal(str(val))
                if dec.is_finite() and dec > Decimal("0"):
                    probe = (dec * Decimal("1.1")).quantize(Decimal("0.0001"))
        if probe is None:
            continue
        if _spec_effective_signature(apply_parameters_to_spec(spec, {p: probe})) != base_sig:
            effective_params.append(p)

    if not effective_params:
        return (
            NeighborhoodPlateauResult(
                parameter_name="none",
                base_value="0",
                tested_values=("0",),
                neighbor_sharpes=(Decimal("0"),),
                is_plateau=True,
                cliff_drop_pct=Decimal("0"),
                reason=None,
            ),
        )

    sim = AuthoritativeSimulator()
    results: list[NeighborhoodPlateauResult] = []
    for p in effective_params:
        res = evaluate_neighborhood_plateau(
            spec=spec,
            candles=candles,
            instrument=instrument,
            parameter_name=p,
            deltas=(-2, -1, 0, 1, 2),
            max_cliff_drop_pct=max_cliff_drop_pct,
            simulator=sim,
        )
        results.append(res)
    return tuple(results)
