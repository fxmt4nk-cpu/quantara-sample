"""Placebo test suite (Phase 5, Amendment AM6).

Tests whether a strategy's observed edge is distinguishable from luck:
1. Exactly N_placebo = 1,000 runs (or configurable count).
2. FIX 4 (AM6): Circular shift of entry signal TIMESTAMPS/CONDITIONS, NOT raw OHLCV bars.
   This preserves closed-bar causality (ADR-14), serial correlation, and breaks signal-to-price alignment.
3. Market price returns NEVER shuffled (preserves empirical volatility clustering).
4. Deterministic pseudo-random seed keyed on experiment identity.
5. Acceptance: Percentile rank >= 0.95 (p_value <= 0.05). Ties count strictly against strategy.
"""

from __future__ import annotations

import logging
import multiprocessing
import os
import random
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from decimal import Decimal
from typing import Any

from quantara.backtesting.engine import AuthoritativeSimulator, prepare_feature_cache
from quantara.market_data import InstrumentSpecification, NormalizedCandle
from quantara.strategies.dsl import evaluate_entry_rule, evaluate_exit_signal
from quantara.strategies.spec import StrategySpec
from quantara.validation.robustness_types import PlaceboSuiteResult

__all__ = ["evaluate_placebo_suite"]

logger = logging.getLogger(__name__)
_WORKER_STATE: tuple[Any, ...] | None = None


def _init_placebo_worker(
    spec: StrategySpec,
    candles: Sequence[NormalizedCandle],
    instrument: InstrumentSpecification,
    feature_cache: Any,
    entry_signals: Sequence[Any],
    exit_signals: Sequence[Any] | None,
) -> None:
    """Initialize read-only simulation state once per worker process."""
    global _WORKER_STATE
    _WORKER_STATE = (
        AuthoritativeSimulator(),
        spec,
        candles,
        instrument,
        feature_cache,
        entry_signals,
        exit_signals,
    )


def _eval_shift_chunk(chunk: Sequence[int]) -> list[Decimal]:
    """Evaluate a contiguous chunk of circular signal shifts in order."""
    assert _WORKER_STATE is not None
    sim, spec, candles, instrument, feature_cache, entry_signals, exit_signals = _WORKER_STATE
    out: list[Decimal] = []
    for k in chunk:
        placebo_res = sim.run(
            spec,
            candles,
            instrument,
            signal_shift=k,
            feature_cache=feature_cache,
            precomputed_entry_signals=entry_signals,
            precomputed_exit_signals=exit_signals,
        )
        out.append(_calc_net_expectancy(placebo_res.trade_returns))
    return out


def _calc_net_expectancy(trade_returns: tuple[Decimal, ...]) -> Decimal:
    """Calculate average net return per trade (expectancy)."""
    if not trade_returns:
        return Decimal("0")
    return sum(trade_returns, Decimal("0")) / Decimal(len(trade_returns))


def evaluate_placebo_suite(
    spec: StrategySpec,
    candles: Sequence[NormalizedCandle],
    instrument: InstrumentSpecification,
    num_trials: int = 1000,
    seed: int = 42,
) -> PlaceboSuiteResult:
    """Run circular signal-timestamp shift placebo tests (AM6 compliant).

    FIX 4: Circularly shifts entry signal TIMESTAMPS by k in [1, T-1], NOT raw OHLCV bars.
    This preserves ADR-14 closed-bar causality: decisions still occur at bar_end, fills at next bar Open.
    The shift breaks alignment between signal conditions and actual market timing while preserving
    serial correlation, trade frequency, and holding duration distributions.
    """
    total_bars = len(candles)
    if total_bars < 20:
        raise ValueError(f"Insufficient candles for placebo testing (need >= 20, got {total_bars})")

    simulator = AuthoritativeSimulator()
    # Precompute immutable feature cache & closed-bar entry/exit booleans once.
    # AM6 circularly shifts signal evaluation index without mutating OHLCV candles or features,
    # so sharing these arrays across all placebo trials is mathematically bit-exact.
    feature_cache = prepare_feature_cache(spec, candles, simulator.registry)
    entry_signals = [evaluate_entry_rule(spec.entry, feature_cache, idx) for idx in range(total_bars)]
    exit_signals = (
        [evaluate_exit_signal(spec.exit, feature_cache, idx) for idx in range(total_bars)]
        if spec.exit.signal is not None
        else None
    )

    # Baseline strategy performance
    base_res = simulator.run(
        spec,
        candles,
        instrument,
        feature_cache=feature_cache,
        precomputed_entry_signals=entry_signals,
        precomputed_exit_signals=exit_signals,
    )
    strategy_expectancy = _calc_net_expectancy(base_res.trade_returns)

    rng = random.Random(seed)
    shifts = [rng.randint(1, total_bars - 1) for _ in range(num_trials)]
    placebo_expectancies: list[Decimal] = []

    # FIX 4 (AM6): Pure signal-timing shift - simulator evaluates strategy against ORIGINAL candles,
    # with entry/exit signal rule evaluations circularly shifted by offset k in [1, total_bars - 1].
    # Market price returns and candle sequences are NEVER shuffled or mutated.
    workers = min(4, os.cpu_count() or 1)
    can_parallel = (
        workers > 1
        and num_trials >= 100
        and total_bars >= 1000
        and not multiprocessing.current_process().daemon
    )
    if can_parallel:
        try:
            chunk_size = max(1, (num_trials + workers - 1) // workers)
            chunks = [shifts[i : i + chunk_size] for i in range(0, num_trials, chunk_size)]
            mp_ctx = multiprocessing.get_context("spawn")
            with ProcessPoolExecutor(
                max_workers=workers,
                mp_context=mp_ctx,
                initializer=_init_placebo_worker,
                initargs=(spec, candles, instrument, feature_cache, entry_signals, exit_signals),
            ) as executor:
                for part in executor.map(_eval_shift_chunk, chunks):
                    placebo_expectancies.extend(part)
        except Exception as exc:
            logger.debug("Parallel placebo fallback to sequential: %s", exc)
            placebo_expectancies.clear()

    if not placebo_expectancies:
        for k in shifts:
            placebo_res = simulator.run(
                spec,
                candles,
                instrument,
                signal_shift=k,
                feature_cache=feature_cache,
                precomputed_entry_signals=entry_signals,
                precomputed_exit_signals=exit_signals,
            )
            exp = _calc_net_expectancy(placebo_res.trade_returns)
            placebo_expectancies.append(exp)

    # Acceptance rule:
    # Percentile = (1 / N) * sum(I(strategy_expectancy > placebo_expectancy))
    # Ties count strictly against strategy (strictly greater >)
    beaten_count = sum(1 for p_exp in placebo_expectancies if strategy_expectancy > p_exp)
    percentile_rank = Decimal(beaten_count) / Decimal(num_trials)
    p_value = Decimal("1") - percentile_rank
    passes = percentile_rank >= Decimal("0.95")

    return PlaceboSuiteResult(
        num_trials=num_trials,
        strategy_net_expectancy=strategy_expectancy,
        placebo_net_expectancies=tuple(placebo_expectancies),
        percentile_rank=percentile_rank,
        p_value=p_value,
        passes_placebo=passes,
    )
