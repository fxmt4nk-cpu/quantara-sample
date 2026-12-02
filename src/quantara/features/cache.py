"""Feature cache preparation for declarative StrategySpec evaluation."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from quantara.features.indicators import (
    Alpha15Result,
    AsianRangeFadeResult,
    BollingerResult,
    BrooksCycleResult,
    CausalFvgResult,
    CausalOrderBlockResult,
    DonchianResult,
    DualThrustResult,
    FvgResult,
    KillZoneResult,
    MacdResult,
    MtfConsensusResult,
    OrderBlockResult,
    SweepBreakResult,
    SweepResult,
)
from quantara.features.registry import FeatureRegistry, default_registry
from quantara.features.series import Series, feature_context
from quantara.market_data import NormalizedCandle
from quantara.strategies.errors import DSLEvaluationError
from quantara.strategies.spec import StrategySpec


def prepare_feature_cache(
    spec: StrategySpec,
    candles: Sequence[NormalizedCandle],
    registry: FeatureRegistry | None = None,
) -> dict[str, Series]:
    """Compute and cache all feature inputs declared in StrategySpec across all bars."""
    reg = registry or default_registry()
    cache: dict[str, Series] = {}

    close_series: tuple[Decimal | None, ...] = tuple(Decimal(str(c.close)) for c in candles)
    open_series: tuple[Decimal | None, ...] = tuple(Decimal(str(c.open)) for c in candles)
    high_series: tuple[Decimal | None, ...] = tuple(Decimal(str(c.high)) for c in candles)
    low_series: tuple[Decimal | None, ...] = tuple(Decimal(str(c.low)) for c in candles)
    volume_series: tuple[Decimal | None, ...] = tuple(
        Decimal(str(c.volume)) if c.volume is not None else None for c in candles
    )
    timestamp_series: tuple[Decimal | None, ...] = tuple(
        Decimal(str(c.bar_start_ns)) for c in candles
    )

    cache["close"] = close_series
    cache["open"] = open_series
    cache["high"] = high_series
    cache["low"] = low_series
    cache["volume"] = volume_series
    cache["timestamp"] = timestamp_series
    cache["timestamps"] = timestamp_series

    with feature_context():
        for inp in spec.inputs:
            feat_base = inp.feature.split("@", 1)[0].lower()
            if feat_base in {
                "close", "open", "high", "low", "volume",
                "timestamp", "timestamps", "ohlcv", "price", "bars"
            }:
                series_data = cache.get(feat_base, close_series)
                cache[inp.id] = series_data
                cache[inp.feature] = series_data
                continue
            name, version = inp.feature.split("@", 1)
            feat_spec = reg.get(name, version)

            # Map declared series inputs
            call_kwargs: dict[str, Any] = {}
            for s_name in feat_spec.series_inputs:
                if s_name == "values":
                    if inp.series in cache:
                        call_kwargs["values"] = cache[inp.series]
                    elif inp.series.lower() in ("ohlcv", "candle", "bars", "price", "prices", ""):
                        call_kwargs["values"] = close_series
                    else:
                        raise DSLEvaluationError(
                            f"Declared input series '{inp.series}' not available"
                        )
                elif s_name in ("high", "highs"):
                    call_kwargs[s_name] = high_series
                elif s_name in ("low", "lows"):
                    call_kwargs[s_name] = low_series
                elif s_name in ("close", "closes"):
                    call_kwargs[s_name] = close_series
                elif s_name in ("open", "opens"):
                    call_kwargs[s_name] = open_series
                elif s_name in ("volume", "volumes"):
                    call_kwargs[s_name] = volume_series
                elif s_name in ("timestamp", "timestamps", "times"):
                    call_kwargs[s_name] = timestamp_series
                elif s_name in cache:
                    call_kwargs[s_name] = cache[s_name]

            # Parse parameters
            for p_name in feat_spec.parameters:
                p_val_str = inp.params.get(p_name)
                if p_val_str is None:
                    continue
                # Builtins use int for periods/lookbacks/counts, Decimal for factors
                if p_name in (
                    "period",
                    "fast_period",
                    "slow_period",
                    "signal_period",
                    "lookback",
                    "hold_bars",
                ):
                    try:
                        call_kwargs[p_name] = int(p_val_str)
                    except ValueError:
                        call_kwargs[p_name] = int(Decimal(p_val_str))
                elif p_name in ("k", "multiplier", "displacement_mult", "min_gap_pts"):
                    call_kwargs[p_name] = Decimal(p_val_str)
                elif p_name == "session":
                    call_kwargs[p_name] = str(p_val_str)
                else:
                    try:
                        call_kwargs[p_name] = int(p_val_str)
                    except ValueError:
                        try:
                            dec_v = Decimal(p_val_str)
                            call_kwargs[p_name] = int(dec_v) if dec_v == int(dec_v) else dec_v
                        except (InvalidOperation, ValueError):
                            call_kwargs[p_name] = str(p_val_str)

            result = feat_spec.compute(**call_kwargs)
            if isinstance(result, tuple):
                cache[inp.id] = result
                cache[f"{inp.id}.val"] = result
                cache[f"{inp.id}.value"] = result
                cache[f"{inp.id}.bias"] = result
                base_name = inp.feature.split("@")[0].lower()
                if base_name not in cache:
                    cache[base_name] = result
                    cache[f"{base_name}.val"] = result
            elif isinstance(result, BollingerResult):
                cache[inp.id] = result.middle
                cache[f"{inp.id}.middle"] = result.middle
                cache[f"{inp.id}.upper"] = result.upper
                cache[f"{inp.id}.lower"] = result.lower
                cache[f"{inp.id}.stddev"] = result.stddev
                cache["bollinger_upper"] = result.upper
                cache["bollinger_lower"] = result.lower
                cache["bollinger_middle"] = result.middle
            elif isinstance(result, MacdResult):
                cache[inp.id] = result.macd
                cache[f"{inp.id}.macd"] = result.macd
                cache[f"{inp.id}.signal"] = result.signal
                cache[f"{inp.id}.histogram"] = result.histogram
            elif isinstance(result, MtfConsensusResult):
                cache[inp.id] = result.alignment
                cache[f"{inp.id}.alignment"] = result.alignment
                cache[f"{inp.id}.score"] = result.score
                cache[f"{inp.id}.divergence"] = result.divergence
                cache[f"{inp.id}.trend_strength"] = result.trend_strength
            elif isinstance(result, DonchianResult):
                cache[inp.id] = result.middle
                cache[f"{inp.id}.middle"] = result.middle
                cache[f"{inp.id}.upper"] = result.upper
                cache[f"{inp.id}.lower"] = result.lower
                cache["donchian_high"] = result.upper
                cache["donchian_low"] = result.lower
                cache["donchian_middle"] = result.middle
                cache["donchian.high"] = result.upper
                cache["donchian.low"] = result.lower
                cache["donchian.upper"] = result.upper
                cache["donchian.lower"] = result.lower
                cache["donchian.middle"] = result.middle
            elif isinstance(result, FvgResult):
                cache[inp.id] = result.is_fvg
                cache[f"{inp.id}.is_fvg"] = result.is_fvg
                cache[f"{inp.id}.bullish_gap"] = result.bullish_gap
                cache[f"{inp.id}.bearish_gap"] = result.bearish_gap
                cache[f"{inp.id}.consequent_encroachment"] = result.consequent_encroachment
            elif isinstance(result, SweepResult):
                cache[inp.id] = result.sweep_low
                cache[f"{inp.id}.sweep_high"] = result.sweep_high
                cache[f"{inp.id}.sweep_low"] = result.sweep_low
                cache[f"{inp.id}.swing_high"] = result.swing_high
                cache[f"{inp.id}.swing_low"] = result.swing_low
                cache["sweep_high"] = result.sweep_high
                cache["sweep_low"] = result.sweep_low
                cache["swing_high"] = result.swing_high
                cache["swing_low"] = result.swing_low
            elif isinstance(result, OrderBlockResult):
                cache[inp.id] = result.is_ob
                cache[f"{inp.id}.is_ob"] = result.is_ob
                cache[f"{inp.id}.ob_high"] = result.ob_high
                cache[f"{inp.id}.ob_low"] = result.ob_low
                cache[f"{inp.id}.mean_threshold"] = result.mean_threshold
                cache["ob_high"] = result.ob_high
                cache["ob_low"] = result.ob_low
                cache["mean_threshold"] = result.mean_threshold
            elif isinstance(result, KillZoneResult):
                cache[inp.id] = result.is_kill_zone
                cache[f"{inp.id}.is_kill_zone"] = result.is_kill_zone
                cache[f"{inp.id}.session_id"] = result.session_id
            elif isinstance(result, DualThrustResult):
                cache[inp.id] = result.upper_trigger
                cache[f"{inp.id}.upper_trigger"] = result.upper_trigger
                cache[f"{inp.id}.lower_trigger"] = result.lower_trigger
                cache[f"{inp.id}.range_val"] = result.range_val
            elif isinstance(result, SweepBreakResult):
                cache[inp.id] = result.long_signal
                cache[f"{inp.id}.long_signal"] = result.long_signal
                cache[f"{inp.id}.short_signal"] = result.short_signal
                cache[f"{inp.id}.itrend"] = result.itrend
                cache[f"{inp.id}.sweep_sl"] = result.sweep_sl
                cache[f"{inp.id}.risk"] = result.risk
            elif isinstance(result, Alpha15Result):
                cache[inp.id] = result.kmid
                cache[f"{inp.id}.kmid"] = result.kmid
                cache[f"{inp.id}.klen"] = result.klen
                cache[f"{inp.id}.kmid2"] = result.kmid2
                cache[f"{inp.id}.kup"] = result.kup
                cache[f"{inp.id}.klow"] = result.klow
                cache[f"{inp.id}.roc_5"] = result.roc_5
                cache[f"{inp.id}.roc_10"] = result.roc_10
                cache[f"{inp.id}.roc_20"] = result.roc_20
                cache[f"{inp.id}.garman_klass_vol"] = result.garman_klass_vol
                cache[f"{inp.id}.parkinson_vol"] = result.parkinson_vol
                cache[f"{inp.id}.norm_atr"] = result.norm_atr
                cache[f"{inp.id}.band_width"] = result.band_width
                cache[f"{inp.id}.z_score_20"] = result.z_score_20
                cache[f"{inp.id}.volume_momentum"] = result.volume_momentum
                cache[f"{inp.id}.vwap_deviation"] = result.vwap_deviation
            elif isinstance(result, AsianRangeFadeResult):
                cache[inp.id] = result.long_signal
                cache[f"{inp.id}.long_signal"] = result.long_signal
                cache[f"{inp.id}.short_signal"] = result.short_signal
                cache[f"{inp.id}.asian_high"] = result.asian_high
                cache[f"{inp.id}.asian_low"] = result.asian_low
                cache[f"{inp.id}.asian_mid"] = result.asian_mid
                cache[f"{inp.id}.asian_midline"] = result.asian_mid
                cache["asian_high"] = result.asian_high
                cache["asian_low"] = result.asian_low
                cache["asian_mid"] = result.asian_mid
                cache["asian_midline"] = result.asian_mid
                cache[f"{inp.id}.mid"] = result.asian_mid
                cache["mid"] = result.asian_mid
                cache[f"{inp.id}.session_mid"] = result.asian_mid
                cache["session_mid"] = result.asian_mid
                cache[f"{inp.id}.range_mid"] = result.asian_mid
                cache["range_mid"] = result.asian_mid
                cache[f"{inp.id}.buy_l1"] = result.buy_l1
                cache[f"{inp.id}.buy_l2"] = result.buy_l2
                cache[f"{inp.id}.sell_l1"] = result.sell_l1
                cache[f"{inp.id}.sell_l2"] = result.sell_l2
            elif isinstance(result, BrooksCycleResult):
                cache[inp.id] = result.is_spike
                cache[f"{inp.id}.is_spike"] = result.is_spike
                cache[f"{inp.id}.is_channel"] = result.is_channel
                cache[f"{inp.id}.is_range"] = result.is_range
                cache[f"{inp.id}.h_count"] = result.h_count
                cache[f"{inp.id}.l_count"] = result.l_count
                cache[f"{inp.id}.body_ratio"] = result.body_ratio
            elif isinstance(result, CausalFvgResult):
                cache[inp.id] = result.is_fvg
                cache[f"{inp.id}.is_fvg"] = result.is_fvg
                cache[f"{inp.id}.bullish_retest"] = result.bullish_retest
                cache[f"{inp.id}.bearish_retest"] = result.bearish_retest
                cache[f"{inp.id}.active_zones_count"] = result.active_zones_count
                cache[f"{inp.id}.nearest_ce"] = result.nearest_ce
            elif isinstance(result, CausalOrderBlockResult):
                cache[inp.id] = result.is_ob
                cache[f"{inp.id}.is_ob"] = result.is_ob
                cache[f"{inp.id}.bullish_retest"] = result.bullish_retest
                cache[f"{inp.id}.bearish_retest"] = result.bearish_retest
                cache[f"{inp.id}.active_ob_count"] = result.active_ob_count
                cache[f"{inp.id}.nearest_level"] = result.nearest_level
            elif isinstance(result, tuple):
                cache[inp.id] = result

    return cache
