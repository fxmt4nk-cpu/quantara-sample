"""Versioned feature registry (TASK-011).

Strategies and research code address a feature as ``name@version`` instead of
importing an indicator directly. That keeps historical results reproducible:
changing the maths means registering a new version, never silently rewriting
what an old experiment computed.

Registration is explicit, duplicate-free and sorted - the registry itself is
deterministic state, so iterating it cannot depend on insertion order.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from quantara.features.indicators import (
    Alpha15Result,
    AsianRangeFadeResult,
    BollingerResult,
    BrooksCycleResult,
    CausalFvgResult,
    CausalOrderBlockResult,
    ConnorsRsiPullbackResult,
    DonchianResult,
    DualThrustResult,
    FibonacciOteResult,
    FvgResult,
    Garch11Result,
    IntermarketSpreadZScoreResult,
    KillZoneResult,
    LeadLagCrossCorrResult,
    MacdResult,
    MacroYieldDifferentialResult,
    MtfConsensusResult,
    OrderBlockResult,
    OrnsteinUhlenbeckResult,
    SessionProfileResult,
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
    connors_rsi_pullback,
    donchian,
    dual_thrust,
    dxy_yield_differential,
    economic_calendar_blackout,
    ema,
    fibonacci_ote,
    fvg,
    garch11_volatility,
    intermarket_spread_zscore,
    kill_zone,
    lead_lag_cross_correlation,
    liquidity_sweep,
    macd,
    mtf_bias,
    mtf_consensus,
    order_block,
    ornstein_uhlenbeck_half_life,
    rsi,
    session_spread_volatility,
    sma,
    sweep_break,
)
from quantara.features.series import Series

__all__ = [
    "BUILTIN_VERSION",
    "FeatureCompute",
    "FeatureRegistry",
    "FeatureResult",
    "FeatureSpec",
    "default_registry",
]

#: Version carried by every built-in feature spec until the maths changes.
BUILTIN_VERSION = "1.0.0"

#: What a feature may return: one series, or a named bundle of aligned series.
FeatureResult = (
    Series
    | Alpha15Result
    | AsianRangeFadeResult
    | BollingerResult
    | BrooksCycleResult
    | CausalFvgResult
    | CausalOrderBlockResult
    | ConnorsRsiPullbackResult
    | DonchianResult
    | DualThrustResult
    | FibonacciOteResult
    | FvgResult
    | Garch11Result
    | IntermarketSpreadZScoreResult
    | SweepResult
    | SweepBreakResult
    | OrderBlockResult
    | OrnsteinUhlenbeckResult
    | KillZoneResult
    | LeadLagCrossCorrResult
    | MacdResult
    | MacroYieldDifferentialResult
    | MtfConsensusResult
    | SessionProfileResult
)

#: Compute signature: keyword arguments are the declared series inputs plus the
#: declared parameters, e.g. ``sma(values=..., period=3)``.
FeatureCompute = Callable[..., FeatureResult]


@dataclass(frozen=True, slots=True)
class FeatureSpec:
    """Immutable description of one version of one feature."""

    name: str
    version: str
    summary: str
    parameters: Mapping[str, str]
    series_inputs: tuple[str, ...]
    compute: FeatureCompute

    @property
    def reference(self) -> str:
        """``name@version`` - the pin a consumer should store."""
        return f"{self.name}@{self.version}"

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("feature name cannot be empty")
        if not self.version.strip():
            raise ValueError(f"feature {self.name!r} needs a version")
        if not self.summary.strip():
            raise ValueError(f"feature {self.name!r} needs a summary")
        if not self.series_inputs:
            raise ValueError(f"feature {self.name!r} needs at least one input series")
        object.__setattr__(self, "parameters", MappingProxyType(dict(self.parameters)))


class FeatureRegistry:
    """Lookup of features by name and by ``name@version``."""

    def __init__(self, specs: Iterable[FeatureSpec] = ()) -> None:
        self._specs: dict[str, FeatureSpec] = {}
        for spec in specs:
            self.register(spec)

    def register(self, spec: FeatureSpec) -> None:
        """Add a feature; one name at one version may only be defined once."""
        if spec.reference in self._specs:
            raise ValueError(f"feature already registered: {spec.reference}")
        self._specs[spec.reference] = spec

    def get(self, name: str, version: str | None = None) -> FeatureSpec:
        """Return the spec for ``name`` (unambiguous) or for ``name@version``."""
        if version is not None:
            return self._specs[f"{name}@{version}"]
        matches = [spec for spec in self._specs.values() if spec.name == name]
        if not matches:
            raise KeyError(name)
        if len(matches) > 1:
            versions = ", ".join(spec.version for spec in matches)
            raise ValueError(f"feature {name!r} has several registered versions: {versions}")
        return matches[0]

    def names(self) -> tuple[str, ...]:
        """Sorted unique feature names."""
        return tuple(sorted({spec.name for spec in self._specs.values()}))

    def specs(self) -> tuple[FeatureSpec, ...]:
        """Every registered spec, sorted by ``name@version``."""
        return tuple(self._specs[reference] for reference in sorted(self._specs))

    def compute(
        self,
        name: str,
        *,
        inputs: Mapping[str, Series],
        parameters: Mapping[str, object] | None = None,
    ) -> FeatureResult:
        """Bind the declared inputs and parameters, then run the feature."""
        spec = self.get(name)
        missing = [series_name for series_name in spec.series_inputs if series_name not in inputs]
        if missing:
            raise ValueError(f"feature {name!r} requires input series: {', '.join(missing)}")
        arguments: dict[str, object] = {key: inputs[key] for key in spec.series_inputs}
        if parameters:
            arguments.update(parameters)
        return spec.compute(**arguments)


def default_registry() -> FeatureRegistry:
    """A fresh registry holding every built-in feature at :data:`BUILTIN_VERSION`."""
    return FeatureRegistry(
        (
            FeatureSpec(
                name="sma",
                version=BUILTIN_VERSION,
                summary="Trailing simple moving average of the input series.",
                parameters={"period": "window length in bars, >= 1"},
                series_inputs=("values",),
                compute=sma,
            ),
            FeatureSpec(
                name="ema",
                version=BUILTIN_VERSION,
                summary="Exponentially weighted moving average, seeded by a simple mean.",
                parameters={"period": "seed window length in bars, >= 1; alpha = 2/(period+1)"},
                series_inputs=("values",),
                compute=ema,
            ),
            FeatureSpec(
                name="rsi",
                version=BUILTIN_VERSION,
                summary="Wilder's relative strength index; missing while the market is flat.",
                parameters={"period": "Wilder smoothing length in bars, >= 1"},
                series_inputs=("values",),
                compute=rsi,
            ),
            FeatureSpec(
                name="macd",
                version=BUILTIN_VERSION,
                summary="MACD line (fast EMA - slow EMA), its signal line and histogram.",
                parameters={
                    "fast": "fast EMA window in bars, >= 1",
                    "slow": "slow EMA window in bars, must exceed fast",
                    "signal": "signal EMA window in bars, >= 1",
                },
                series_inputs=("values",),
                compute=macd,
            ),
            FeatureSpec(
                name="atr",
                version=BUILTIN_VERSION,
                summary="Wilder's average true range of an OHLC slice.",
                parameters={"period": "Wilder smoothing length in bars, >= 1"},
                series_inputs=("highs", "lows", "closes"),
                compute=atr,
            ),
            FeatureSpec(
                name="atr_percentile_rank",
                version=BUILTIN_VERSION,
                summary="Rolling percentile rank (0-100) of Wilder's ATR over a rolling lookback window.",
                parameters={
                    "period": "Wilder smoothing length in bars, >= 1 (default 14)",
                    "window": "rolling lookback rank window length in bars, >= 2 (default 100)",
                },
                series_inputs=("highs", "lows", "closes"),
                compute=atr_percentile_rank,
            ),
            FeatureSpec(
                name="bollinger",
                version=BUILTIN_VERSION,
                summary="Bands at mean +/- k population standard deviations.",
                parameters={
                    "period": "window length in bars, >= 1",
                    "k": "band width in standard deviations, finite and >= 0",
                },
                series_inputs=("values",),
                compute=bollinger,
            ),
            FeatureSpec(
                name="donchian",
                version=BUILTIN_VERSION,
                summary="Donchian channels: highest high, lowest low, and midline.",
                parameters={"period": "window length in bars, >= 1"},
                series_inputs=("highs", "lows"),
                compute=donchian,
            ),
            FeatureSpec(
                name="fvg",
                version=BUILTIN_VERSION,
                summary="Fair Value Gap (FVG) 3-bar imbalance and consequent encroachment.",
                parameters={"min_gap_pts": "minimum required gap size in price units, >= 0"},
                series_inputs=("highs", "lows"),
                compute=fvg,
            ),
            FeatureSpec(
                name="kill_zone",
                version=BUILTIN_VERSION,
                summary="Institutional ICT Kill Zone session filter (London, NY, Silver Bullet).",
                parameters={"session": "session filter: all, london, ny, silver_bullet, asia"},
                series_inputs=("timestamps",),
                compute=kill_zone,
            ),
            FeatureSpec(
                name="liquidity_sweep",
                version=BUILTIN_VERSION,
                summary="Liquidity sweep / stop run detector across trailing lookback.",
                parameters={
                    "lookback": "trailing lookback window in bars, >= 1",
                    "hold_bars": "number of bars sweep remains active, >= 1",
                },
                series_inputs=("highs", "lows", "closes"),
                compute=liquidity_sweep,
            ),
            FeatureSpec(
                name="mtf_bias",
                version=BUILTIN_VERSION,
                summary=(
                    "Multi-timeframe trend bias (+1 bullish, -1 bearish) using scaled EMA proxy."
                ),
                parameters={
                    "fast_period": "fast EMA window in bars, >= 1",
                    "slow_period": "slow EMA window in bars, must exceed fast_period",
                    "multiplier": "timeframe scaling multiplier (e.g. 12 for M5 to H1), >= 1",
                },
                series_inputs=("values",),
                compute=mtf_bias,
            ),
            FeatureSpec(
                name="mtf_consensus",
                version=BUILTIN_VERSION,
                summary=(
                    "Hierarchical multi-timeframe directional consensus (-4 to +4) and trend alignment "
                    "across execution, hourly, 4-hour, and daily scales to eliminate WFO counter-trend decay."
                ),
                parameters={
                    "fast_period": "fast EMA base window, >= 1",
                    "slow_period": "slow EMA base window, must exceed fast_period",
                    "m1_mult": "tier 1 execution multiplier (default 1), >= 1",
                    "m2_mult": "tier 2 refinement multiplier (default 4), >= 1",
                    "m3_mult": "tier 3 swing multiplier (default 16), >= 1",
                    "m4_mult": "tier 4 macro multiplier (default 64), >= 1",
                    "min_consensus": "minimum required consensus score to confirm alignment (default 3)",
                },
                series_inputs=("values",),
                compute=mtf_consensus,
            ),
            FeatureSpec(
                name="order_block",
                version=BUILTIN_VERSION,
                summary="Institutional Order Block (OB) and mean threshold midpoint.",
                parameters={
                    "displacement_mult": "minimum displacement ratio vs average range, >= 0",
                    "hold_bars": "number of bars the order block persists as active zone, >= 1",
                },
                series_inputs=("opens", "highs", "lows", "closes"),
                compute=order_block,
            ),
            FeatureSpec(
                name="carry_vol_skew",
                version=BUILTIN_VERSION,
                summary=(
                    "Carry crash risk volatility skew ratio (short_vol / long_vol) "
                    "from Good Carry, Bad Carry."
                ),
                parameters={
                    "short_period": "short-term realized volatility lookback in bars, >= 2",
                    "long_period": (
                        "long-term realized volatility lookback in bars, must exceed short_period"
                    ),
                },
                series_inputs=("values",),
                compute=carry_vol_skew,
            ),
            FeatureSpec(
                name="alpha15_cfd",
                version=BUILTIN_VERSION,
                summary=(
                    "Curated 15 non-collinear factors extracted from Qlib Alpha158 for CFD bars."
                ),
                parameters={"period": "rolling lookback window for factors, >= 5"},
                series_inputs=("opens", "highs", "lows", "closes", "volumes"),
                compute=alpha15_cfd,
            ),
            FeatureSpec(
                name="dual_thrust",
                version=BUILTIN_VERSION,
                summary=(
                    "Michael Chalek's Dual Thrust asymmetric breakout system "
                    "from QuantConnect LEAN."
                ),
                parameters={
                    "lookback": "trailing lookback window in bars, >= 1",
                    "k1": "upper breakout coefficient multiplier, >= 0",
                    "k2": "lower breakout coefficient multiplier, >= 0",
                },
                series_inputs=("opens", "highs", "lows", "closes"),
                compute=dual_thrust,
            ),
            FeatureSpec(
                name="sweep_break",
                version=BUILTIN_VERSION,
                summary=(
                    "Sweep & Breakout TP Tracker with Internal Structure (PineScript SBT port)."
                ),
                parameters={
                    "int_len": "internal structure swing length in bars, >= 2",
                    "atr_period": "ATR lookback window for volatility filters, >= 1",
                    "atr_min_mult": "minimum previous candle range multiple vs ATR, >= 0",
                    "body_pct": "minimum body ratio of candle range, >= 0",
                    "close_pct": "maximum distance of close from candle extreme as ratio, >= 0",
                    "max_risk_atr": "maximum stop-loss distance multiple vs ATR, >= 0",
                    "use_struct": "whether internal structure bias is enforced (1 or 0)",
                    "bias_before": "whether structure bias must precede signal bar (1 or 0)",
                },
                series_inputs=("opens", "highs", "lows", "closes"),
                compute=sweep_break,
            ),
            FeatureSpec(
                name="asian_range_fade",
                version=BUILTIN_VERSION,
                summary="Asian Range Limit Fade indicator (PineScript v6 ARLF port).",
                parameters={
                    "pip_size": "pip size in price units (e.g. 0.1 for XAUUSD, 0.0001 for EURUSD)",
                    "off1": "Limit 1 offset from Asian range in pips",
                    "off2": "Limit 2 offset from Asian range in pips",
                    "sl_pips": "Stop loss in pips",
                    "rr_mult": "Risk:Reward multiple (default 2.0)",
                    "session_start_hour": "Asian session start hour UTC (default 0)",
                    "session_end_hour": "Asian session end hour UTC (default 8)",
                    "expiry_hours": "Hours orders remain active after session close (default 12)",
                    "max_trades_per_day": "Max fills allowed per day (default 2)",
                },
                series_inputs=("timestamps", "highs", "lows", "closes"),
                compute=asian_range_fade,
            ),
            FeatureSpec(
                name="brooks_cycle",
                version=BUILTIN_VERSION,
                summary=(
                    "Al Brooks 3-stage Market Cycle (Spike -> Channel -> Range) "
                    "with candlestick morphology and H1/H2 bar counting."
                ),
                parameters={
                    "ema_period": "EMA period for trend baseline, >= 1",
                },
                series_inputs=("opens", "highs", "lows", "closes"),
                compute=brooks_market_cycle,
            ),
            FeatureSpec(
                name="causal_fvg",
                version=BUILTIN_VERSION,
                summary=(
                    "Causal FIFO Fair Value Gap buffer with forward-only mitigation "
                    "and zero lookahead bias."
                ),
                parameters={
                    "min_gap_pts": "minimum required gap size in price units, >= 0",
                    "max_zones": "maximum active zones retained in FIFO queue, >= 1",
                },
                series_inputs=("highs", "lows", "closes"),
                compute=causal_fvg,
            ),
            FeatureSpec(
                name="causal_ob",
                version=BUILTIN_VERSION,
                summary=(
                    "Causal FIFO Order Block buffer with forward-only mitigation "
                    "and zero lookahead bias."
                ),
                parameters={
                    "displacement_mult": "displacement ATR multiplier threshold, >= 0",
                    "max_zones": "maximum active zones retained in FIFO queue, >= 1",
                },
                series_inputs=("opens", "highs", "lows", "closes"),
                compute=causal_order_block,
            ),
            FeatureSpec(
                name="fibonacci_ote",
                version=BUILTIN_VERSION,
                summary="Institutional Optimal Trade Entry (OTE) & Fibonacci Retracement Engine.",
                parameters={
                    "lookback_bars": "trailing swing lookback window in bars, >= 2 (default 20)",
                },
                series_inputs=("highs", "lows", "closes"),
                compute=fibonacci_ote,
            ),
            FeatureSpec(
                name="intermarket_spread_zscore",
                version=BUILTIN_VERSION,
                summary="Dynamic Rolling Z-Score Log-Ratio Spread between primary and benchmark series.",
                parameters={
                    "period": "rolling lookback window in bars, >= 2 (default 48)",
                },
                series_inputs=("primary", "benchmark"),
                compute=intermarket_spread_zscore,
            ),
            FeatureSpec(
                name="lead_lag_cross_correlation",
                version=BUILTIN_VERSION,
                summary="Empirical Cross-Correlation Function peak estimator across lag range [-K, K].",
                parameters={
                    "lookback": "rolling estimation window in bars, >= 5 (default 48)",
                    "max_lag": "maximum absolute latency lag in bars, >= 1 (default 5)",
                },
                series_inputs=("series_x", "series_y"),
                compute=lead_lag_cross_correlation,
            ),
            FeatureSpec(
                name="ornstein_uhlenbeck_half_life",
                version=BUILTIN_VERSION,
                summary="Discrete OLS estimation of Ornstein-Uhlenbeck mean-reversion speed theta and half-life.",
                parameters={
                    "period": "rolling regression window in bars, >= 5 (default 60)",
                },
                series_inputs=("values",),
                compute=ornstein_uhlenbeck_half_life,
            ),
            FeatureSpec(
                name="garch11_volatility",
                version=BUILTIN_VERSION,
                summary="GARCH(1,1) conditional volatility and variance forecasting.",
                parameters={
                    "period": "warmup period in bars, >= 10 (default 30)",
                    "alpha": "shock weight parameter (default 0.08)",
                    "beta": "persistence weight parameter (default 0.90)",
                },
                series_inputs=("values",),
                compute=garch11_volatility,
            ),
            FeatureSpec(
                name="connors_rsi_pullback",
                version=BUILTIN_VERSION,
                summary="Connors RSI(2) pullback setup with 200-period moving average trend filter.",
                parameters={
                    "ma_period": "macro trend filter MA period (default 200)",
                    "rsi_period": "short-term RSI period (default 2)",
                    "oversold_threshold": "oversold threshold (default 10.0)",
                    "overbought_threshold": "overbought threshold (default 90.0)",
                },
                series_inputs=("closes",),
                compute=connors_rsi_pullback,
            ),
            FeatureSpec(
                name="economic_calendar_blackout",
                version=BUILTIN_VERSION,
                summary="Causal economic calendar blackout flag (1.0 = blackout active, 0.0 = clear).",
                parameters={
                    "event_timestamps": "sequence of event epoch timestamps",
                    "blackout_before_seconds": "lead window seconds (default 900)",
                    "blackout_after_seconds": "trail window seconds (default 900)",
                },
                series_inputs=("timestamps",),
                compute=economic_calendar_blackout,
            ),
            FeatureSpec(
                name="session_spread_volatility",
                version=BUILTIN_VERSION,
                summary="Session-level volatility ratio and spread expansion factor.",
                parameters={
                    "lookback": "trailing bar window for session mean range, >= 1 (default 20)",
                },
                series_inputs=("high", "low", "close"),
                compute=session_spread_volatility,
            ),
            FeatureSpec(
                name="dxy_yield_differential",
                version=BUILTIN_VERSION,
                summary="Macro DXY momentum and sovereign yield spread z-score interface/stub.",
                parameters={
                    "momentum_period": "momentum lookback, >= 1 (default 14)",
                    "zscore_period": "z-score window, >= 2 (default 20)",
                },
                series_inputs=("values",),
                compute=dxy_yield_differential,
            ),
        )
    )
