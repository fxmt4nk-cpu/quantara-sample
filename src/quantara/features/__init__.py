"""Feature engine: versioned technical features in exact decimal arithmetic (TASK-011).

The engine is deliberately small and dependency-free (Python stdlib only - see
ATLAS's 2026-10-06 ruling deferring TASK-010's Polars/DuckDB dependency ADR):

* :mod:`quantara.features.series` holds the invariants - ``Decimal`` only,
  precision 50 / ``ROUND_HALF_EVEN`` in an isolated context, ``None`` for
  missing observations, forward-folded computations.
* :mod:`quantara.features.indicators` implements ``sma``, ``ema``, ``rsi``,
  ``macd``, ``atr`` and ``bollinger``.
* :mod:`quantara.features.registry` exposes them as ``name@version`` specs so
  consumers can pin a feature instead of importing a function.

Hand-computed vectors live in ``tests/test_features.py``; repeatability,
context independence and the no-look-ahead proof live in
``tests/test_features_determinism.py``.
"""

from __future__ import annotations

from quantara.features.indicators import (
    Alpha15Result,
    AsianRangeFadeResult,
    BollingerResult,
    BrooksBarType,
    BrooksCycleResult,
    BrooksMarketCycle,
    CausalFvgResult,
    CausalOrderBlockResult,
    DonchianResult,
    DualThrustResult,
    FibonacciOteResult,
    FvgResult,
    KillZoneResult,
    MacdResult,
    OrderBlockResult,
    SweepBreakResult,
    SweepResult,
    alpha15_cfd,
    asian_range_fade,
    atr,
    atr_percentile_rank,
    bollinger,
    brooks_market_cycle,
    carry_vol_skew,
    causal_fvg,
    causal_order_block,
    donchian,
    dual_thrust,
    ema,
    fibonacci_ote,
    fvg,
    kill_zone,
    liquidity_sweep,
    macd,
    mtf_bias,
    order_block,
    rsi,
    sma,
    sweep_break,
)
from quantara.features.registry import (
    BUILTIN_VERSION,
    FeatureCompute,
    FeatureRegistry,
    FeatureResult,
    FeatureSpec,
    default_registry,
)
from quantara.features.series import DECIMAL_PRECISION, Series

__all__ = [
    "Alpha15Result",
    "AsianRangeFadeResult",
    "BUILTIN_VERSION",
    "BollingerResult",
    "BrooksBarType",
    "BrooksCycleResult",
    "BrooksMarketCycle",
    "CausalFvgResult",
    "CausalOrderBlockResult",
    "DECIMAL_PRECISION",
    "DonchianResult",
    "DualThrustResult",
    "FeatureCompute",
    "FeatureRegistry",
    "FeatureResult",
    "FeatureSpec",
    "FibonacciOteResult",
    "FvgResult",
    "KillZoneResult",
    "MacdResult",
    "OrderBlockResult",
    "Series",
    "SweepBreakResult",
    "SweepResult",
    "alpha15_cfd",
    "asian_range_fade",
    "atr",
    "atr_percentile_rank",
    "bollinger",
    "brooks_market_cycle",
    "carry_vol_skew",
    "causal_fvg",
    "causal_order_block",
    "default_registry",
    "donchian",
    "dual_thrust",
    "ema",
    "fibonacci_ote",
    "fvg",
    "kill_zone",
    "liquidity_sweep",
    "macd",
    "mtf_bias",
    "order_block",
    "rsi",
    "sma",
    "sweep_break",
]
