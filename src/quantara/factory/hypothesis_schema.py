"""Structured Hypothesis Schema & Canonical Compiler (Phase 3).

Defines the single authoritative structured hypothesis schema connecting Hermes reasoning
to FORGE StrategySpec compilation. Enforces allow-listed features and operators, rejects
forbidden compound logic ('and'/'or'), and supports retry feedback loops and template fallbacks.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from uuid import uuid4

from quantara.strategies.errors import CompileError
from quantara.strategies.spec import (
    ConditionSpec,
    ContextFilterSpec,
    EntryRuleSpec,
    ExecutionSpec,
    ExitRuleSpec,
    FeatureInputSpec,
    RiskAndSizingSpec,
    SessionFilterSpec,
    StopLossSpec,
    StrategySpec,
    UniverseSpec,
)

logger = logging.getLogger(__name__)

ALLOWED_OPERATORS: frozenset[str] = frozenset({
    "cross_above",
    "cross_below",
    "gt",
    "gte",
    "lt",
    "lte",
    "eq",
    "neq",
    "then",
})

FORBIDDEN_OPERATORS: frozenset[str] = frozenset({
    "and",
    "or",
    "AND",
    "OR",
    "&&",
    "||",
    "not",
    "NOT",
})

ALLOWED_FEATURES: frozenset[str] = frozenset({
    "ema",
    "atr",
    "rsi",
    "donchian",
    "bollinger",
    "fvg",
    "liquidity_sweep",
    "kill_zone",
    "order_block",
    "mtf_bias",
    "mtf_consensus",
    "carry_vol_skew",
    "sweep_break",
    "brooks_pullback",
    "causal_fvg",
    "causal_ob",
    "asian_range_fade",
    "atr_percentile_rank",
})

PRICE_SERIES: frozenset[str] = frozenset({
    "close", "open", "high", "low", "volume", "timestamp", "timestamps",
    "ohlcv", "price", "prices", "candle", "bars", "hl2", "hlc3", "ohlc4",
    "ohlcv_close", "ohlcv_open", "ohlcv_high", "ohlcv_low", "ohlcv_volume",
    "bars_close", "bars_open", "bars_high", "bars_low", "bars_volume",
    "asian_session", "london_open", "new_york", "new_york_session", "global_24_7",
    "true", "false", "long", "short", "bullish", "bearish",
})

SUBFIELD_TO_FEATURE: dict[str, str] = {
    "asian_high": "asian_range_fade",
    "asian_low": "asian_range_fade",
    "asian_mid": "asian_range_fade",
    "asian_midline": "asian_range_fade",
    "mid": "asian_range_fade",
    "range_mid": "asian_range_fade",
    "session_mid": "asian_range_fade",
    "buy_l1": "asian_range_fade",
    "buy_l2": "asian_range_fade",
    "sell_l1": "asian_range_fade",
    "sell_l2": "asian_range_fade",
    "is_fade_candidate": "asian_range_fade",
    "ob_high": "order_block",
    "ob_low": "order_block",
    "mean_threshold": "order_block",
    "is_ob": "order_block",
    "sweep_high": "liquidity_sweep",
    "sweep_low": "liquidity_sweep",
    "swing_high": "liquidity_sweep",
    "swing_low": "liquidity_sweep",
    "recent_high": "liquidity_sweep",
    "recent_low": "liquidity_sweep",
    "bullish_sweep": "liquidity_sweep",
    "bearish_sweep": "liquidity_sweep",
    "upper": "donchian",
    "lower": "donchian",
    "middle": "donchian",
    "donchian_high": "donchian",
    "donchian_low": "donchian",
    "donchian_middle": "donchian",
    "bollinger_upper": "bollinger",
    "bollinger_lower": "bollinger",
    "bollinger_middle": "bollinger",
    "stddev": "bollinger",
    "is_fvg": "fvg",
    "bullish_gap": "fvg",
    "bearish_gap": "fvg",
    "consequent_encroachment": "fvg",
    "is_kill_zone": "kill_zone",
    "session_id": "kill_zone",
    "ema_fast": "ema",
    "ema_slow": "ema",
    "atr_fast": "atr",
    "atr_slow": "atr",
    "sma_fast": "sma",
    "sma_slow": "sma",
    "rsi_fast": "rsi",
    "rsi_slow": "rsi",
    "upper_trigger": "dual_thrust",
    "lower_trigger": "dual_thrust",
    "macd": "macd",
    "macd_signal": "macd",
    "histogram": "macd",
    "alignment": "mtf_consensus",
    "score": "mtf_consensus",
    "divergence": "mtf_consensus",
    "trend_strength": "mtf_consensus",
}


@dataclass(slots=True)
class ParameterBound:
    name: str
    min_val: float | int
    max_val: float | int
    default: float | int
    step: float | int = 1
    relax_direction: str = "auto"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "min_val": self.min_val,
            "max_val": self.max_val,
            "default": self.default,
            "step": self.step,
            "relax_direction": self.relax_direction,
        }


@dataclass(slots=True)
class ConditionRule:
    feature: str
    operator: str
    threshold: str | float | int
    lag: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "feature": self.feature,
            "operator": self.operator,
            "threshold": self.threshold,
            "lag": self.lag,
        }


@dataclass(slots=True)
class StructuredHypothesis:
    theme: str
    timeframe: str
    title: str
    rationale: str
    entry_trigger: ConditionRule
    filters: list[ConditionRule] = field(default_factory=list)
    exit_rule: ConditionRule | dict[str, Any] | None = None
    session: str = "global_24_7"
    risk_percent: float = 1.0
    parameters: dict[str, Any] = field(default_factory=dict)
    parameter_bounds: list[ParameterBound] = field(default_factory=list)
    used_fallback: bool = False
    validation_retries: int = 0
    truncated_filters: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "theme": self.theme,
            "timeframe": self.timeframe,
            "title": self.title,
            "rationale": self.rationale,
            "entry_trigger": self.entry_trigger.to_dict(),
            "filters": [f.to_dict() for f in self.filters],
            "exit_rule": self.exit_rule.to_dict() if isinstance(self.exit_rule, ConditionRule) else self.exit_rule,
            "session": self.session,
            "risk_percent": self.risk_percent,
            "parameters": self.parameters,
            "parameter_bounds": [b.to_dict() for b in self.parameter_bounds],
            "used_fallback": self.used_fallback,
            "validation_retries": self.validation_retries,
            "truncated_filters": self.truncated_filters,
        }


def _get_base_feature(feature_str: str) -> str:
    """Extract base feature identifier (e.g. 'ema_fast' -> 'ema', 'asian_mid' -> 'asian_range_fade')."""
    cleaned = feature_str.split("@")[0].lower().strip()
    if "." in cleaned:
        prefix, subfield = cleaned.split(".", 1)
        if prefix in ALLOWED_FEATURES:
            return prefix
        if subfield in SUBFIELD_TO_FEATURE:
            return SUBFIELD_TO_FEATURE[subfield]
        if prefix in SUBFIELD_TO_FEATURE:
            return SUBFIELD_TO_FEATURE[prefix]
        cleaned = subfield
    norm = cleaned.replace(".", "_")
    if norm in SUBFIELD_TO_FEATURE:
        return SUBFIELD_TO_FEATURE[norm]
    if "_" in norm:
        prefix_part, suffix_part = norm.rsplit("_", 1)
        if suffix_part.isdigit() and prefix_part in ALLOWED_FEATURES:
            return prefix_part
    for prefix in sorted(ALLOWED_FEATURES, key=len, reverse=True):
        if cleaned == prefix or cleaned.startswith(f"{prefix}."):
            return prefix
    return cleaned


def validate_structured_hypothesis(
    data: dict[str, Any],
    auto_truncate_filters: bool = False,
) -> tuple[bool, str | None, StructuredHypothesis | None]:
    """Validate a raw dictionary against the strict structured hypothesis schema."""
    if not isinstance(data, dict):
        return False, "Hypothesis payload must be a JSON dictionary.", None

    theme = str(data.get("theme", "")).strip()
    if not theme:
        return False, "Missing required field 'theme'.", None

    timeframe = str(data.get("timeframe", "M15")).strip().upper()
    title = str(data.get("title", f"Hypothesis {theme}")).strip()
    rationale = str(data.get("rationale", "")).strip()

    # Validate entry_trigger
    raw_trigger = data.get("entry_trigger")
    if not isinstance(raw_trigger, dict):
        return False, "Missing or invalid 'entry_trigger' object.", None

    trig_feat = str(raw_trigger.get("feature", "")).strip()
    trig_op = str(raw_trigger.get("operator", "")).strip().lower()
    trig_thresh = raw_trigger.get("threshold", 0)

    if trig_op in FORBIDDEN_OPERATORS:
        return False, f"Forbidden operator '{trig_op}' in entry_trigger. Compound 'and'/'or' are strictly forbidden.", None
    if trig_op not in ALLOWED_OPERATORS:
        return False, f"Invalid operator '{trig_op}' in entry_trigger. Allowed: {sorted(list(ALLOWED_OPERATORS))}.", None

    base_trig_feat = _get_base_feature(trig_feat)
    norm_trig_feat = trig_feat.lower().replace(".", "_")
    if (
        base_trig_feat not in ALLOWED_FEATURES
        and norm_trig_feat not in PRICE_SERIES
        and base_trig_feat not in PRICE_SERIES
        and not ("." in trig_feat and trig_feat.split(".", 1)[0] in ALLOWED_FEATURES)
    ):
        return False, f"Feature '{trig_feat}' in entry_trigger not recognized. Allowed feature families: {sorted(list(ALLOWED_FEATURES))}.", None

    entry_trigger = ConditionRule(
        feature=trig_feat,
        operator=trig_op,
        threshold=trig_thresh,
        lag=int(raw_trigger.get("lag", 0)),
    )

    # Validate filters (0-2 allowed)
    raw_filters = data.get("filters", [])
    if not isinstance(raw_filters, list):
        return False, "'filters' must be a list of condition objects.", None

    truncated_count = 0
    if len(raw_filters) > 2:
        if auto_truncate_filters:
            truncated_count = len(raw_filters) - 2
            logger.info(
                "FILTER_TRUNCATED: Truncating %d filters to 2 most restrictive filters for complexity control.",
                len(raw_filters),
            )
            raw_filters = raw_filters[:2]
        else:
            return False, f"Maximum 2 filters permitted for complexity control (found {len(raw_filters)}).", None

    validated_filters: list[ConditionRule] = []
    for idx, f in enumerate(raw_filters):
        if not isinstance(f, dict):
            return False, f"Filter at index {idx} must be a dictionary.", None
        f_feat = str(f.get("feature", "")).strip()
        f_op = str(f.get("operator", "")).strip().lower()
        f_thresh = f.get("threshold", 0)

        if f_op in FORBIDDEN_OPERATORS:
            return False, f"Forbidden operator '{f_op}' in filter {idx}. Compound 'and'/'or' forbidden.", None
        if f_op not in ALLOWED_OPERATORS:
            return False, f"Invalid operator '{f_op}' in filter {idx}. Allowed: {sorted(list(ALLOWED_OPERATORS))}.", None

        base_f_feat = _get_base_feature(f_feat)
        norm_f_feat = f_feat.lower().replace(".", "_")
        if (
            base_f_feat not in ALLOWED_FEATURES
            and norm_f_feat not in PRICE_SERIES
            and base_f_feat not in PRICE_SERIES
            and not ("." in f_feat and f_feat.split(".", 1)[0] in ALLOWED_FEATURES)
        ):
            return False, f"Feature '{f_feat}' in filter {idx} not recognized. Allowed: {sorted(list(ALLOWED_FEATURES))}.", None

        validated_filters.append(ConditionRule(
            feature=f_feat,
            operator=f_op,
            threshold=f_thresh,
            lag=int(f.get("lag", 0)),
        ))

    # Validate parameter bounds
    raw_bounds = data.get("parameter_bounds", [])
    validated_bounds: list[ParameterBound] = []
    if isinstance(raw_bounds, list):
        for b in raw_bounds:
            if isinstance(b, dict) and "name" in b:
                name = str(b["name"])
                min_v = float(b.get("min_val", 1))
                max_v = float(b.get("max_val", 100))
                def_v = float(b.get("default", (min_v + max_v) / 2))
                if min_v > max_v:
                    min_v, max_v = max_v, min_v
                def_v = max(min_v, min(max_v, def_v))
                relax_dir = str(b.get("relax_direction", "auto")).lower()
                if relax_dir not in ("lower_is_looser", "higher_is_looser", "auto"):
                    relax_dir = "auto"
                validated_bounds.append(ParameterBound(
                    name=name,
                    min_val=min_v,
                    max_val=max_v,
                    default=def_v,
                    step=float(b.get("step", 1)),
                    relax_direction=relax_dir,
                ))

    hypo = StructuredHypothesis(
        theme=theme,
        timeframe=timeframe,
        title=title,
        rationale=rationale,
        entry_trigger=entry_trigger,
        filters=validated_filters,
        exit_rule=data.get("exit_rule"),
        session=str(data.get("session", "global_24_7")),
        risk_percent=float(data.get("risk_percent", 1.0)),
        parameters=dict(data.get("parameters", {})),
        parameter_bounds=validated_bounds,
        truncated_filters=truncated_count,
    )
    return True, None, hypo


def create_fallback_structured_hypothesis(
    theme_str: str,
    symbol: str,
    timeframe: str = "M15",
) -> StructuredHypothesis:
    """Create a guaranteed-valid institutional fallback hypothesis for a theme."""
    theme_u = theme_str.upper()
    sym_u = symbol.upper()
    is_crypto = "BTC" in sym_u or "ETH" in sym_u

    if "SWEEP_BREAK" in theme_u or "BREAK" in theme_u:
        return StructuredHypothesis(
            theme="SWEEP_BREAK",
            timeframe=timeframe,
            title=f"Sweep Breakout TP Tracker [{symbol}]",
            rationale="Internal structure liquidity sweep and trend breakout continuation.",
            entry_trigger=ConditionRule(feature="close", operator="cross_above", threshold="ema_fast"),
            filters=[ConditionRule(feature="rsi", operator="gt", threshold=48)],
            exit_rule=ConditionRule(feature="close", operator="cross_below", threshold="ema_slow"),
            session="global_24_7",
            risk_percent=1.0,
            parameters={"fast_period": 9, "slow_period": 21, "ema_fast_period": 9, "ema_slow_period": 21, "rsi_period": 14, "time_stop_bars": 30},
            parameter_bounds=[
                ParameterBound(name="fast_period", min_val=5, max_val=15, default=9),
                ParameterBound(name="slow_period", min_val=15, max_val=40, default=21),
            ],
            used_fallback=True,
        )
    elif "ASIAN_LIMIT" in theme_u or "LIMIT_FADE" in theme_u or "ARLF" in theme_u:
        return StructuredHypothesis(
            theme="ASIAN_LIMIT_FADE",
            timeframe=timeframe,
            title=f"Asian Range Limit Fade [{symbol}]",
            rationale="Fades Asian low extremes with mean reversion back towards session midline.",
            entry_trigger=ConditionRule(feature="close", operator="cross_above", threshold="asian_low"),
            filters=[ConditionRule(feature="rsi", operator="lt", threshold=50)],
            exit_rule=ConditionRule(feature="close", operator="cross_above", threshold="asian_high"),
            session="global_24_7" if is_crypto else "asian_session",
            risk_percent=1.0,
            parameters={"rsi_period": 14, "time_stop_bars": 30},
            parameter_bounds=[
                ParameterBound(name="rsi_period", min_val=7, max_val=25, default=14),
            ],
            used_fallback=True,
        )
    elif "SWEEP" in theme_u or "LONDON" in theme_u:
        return StructuredHypothesis(
            theme="LONDON_OPEN_LIQUIDITY_SWEEP",
            timeframe=timeframe,
            title=f"Institutional London Sweep [{symbol}]",
            rationale="Exploits stop runs and momentum continuation during London open session.",
            entry_trigger=ConditionRule(feature="close", operator="cross_above", threshold="ema_fast"),
            filters=[ConditionRule(feature="ema_fast", operator="gt", threshold="ema_slow")],
            exit_rule=ConditionRule(feature="close", operator="cross_below", threshold="ema_slow"),
            session="global_24_7" if is_crypto else "london_open",
            risk_percent=1.0,
            parameters={"fast_period": 9, "slow_period": 21, "ema_fast_period": 9, "ema_slow_period": 21, "time_stop_bars": 30, "atr_multiplier": 1.5},
            parameter_bounds=[
                ParameterBound(name="fast_period", min_val=5, max_val=20, default=9),
                ParameterBound(name="slow_period", min_val=15, max_val=50, default=21),
            ],
            used_fallback=True,
        )
    elif "VOLATILITY" in theme_u or "DONCHIAN" in theme_u:
        return StructuredHypothesis(
            theme="VOLATILITY_EXPANSION",
            timeframe=timeframe,
            title=f"Donchian Volatility Expansion [{symbol}]",
            rationale="Exploits multi-bar range expansion after low-volatility compression.",
            entry_trigger=ConditionRule(feature="close", operator="cross_above", threshold="donchian_middle"),
            filters=[ConditionRule(feature="close", operator="gt", threshold="ema_slow")],
            exit_rule=ConditionRule(feature="close", operator="cross_below", threshold="donchian_low"),
            session="global_24_7",
            risk_percent=1.0,
            parameters={"donchian_period": 20, "slow_period": 50, "ema_slow_period": 50, "time_stop_bars": 30},
            parameter_bounds=[
                ParameterBound(name="donchian_period", min_val=10, max_val=40, default=20),
            ],
            used_fallback=True,
        )
    elif "ASIAN" in theme_u or "EXHAUSTION" in theme_u:
        return StructuredHypothesis(
            theme="ASIAN_RANGE_MEAN_REVERSION",
            timeframe=timeframe,
            title=f"Asian Session Mean Reversion [{symbol}]",
            rationale="Fades statistical exhaustion at Bollinger lower band during Tokyo session.",
            entry_trigger=ConditionRule(feature="close", operator="cross_above", threshold="bollinger_lower"),
            filters=[ConditionRule(feature="rsi", operator="lt", threshold=45)],
            exit_rule=ConditionRule(feature="close", operator="cross_above", threshold="bollinger_middle"),
            session="global_24_7" if is_crypto else "asian_session",
            risk_percent=1.0,
            parameters={"rsi_period": 14, "bollinger_period": 20, "std_dev": 2.0, "time_stop_bars": 30},
            parameter_bounds=[
                ParameterBound(name="rsi_period", min_val=7, max_val=25, default=14),
            ],
            used_fallback=True,
        )
    elif "MTF" in theme_u or "CONTINUATION" in theme_u:
        return StructuredHypothesis(
            theme="MTF_TREND_CONTINUATION",
            timeframe=timeframe,
            title=f"MTF Trend Continuation [{symbol}]",
            rationale="Enters with higher-timeframe trend alignment and momentum.",
            entry_trigger=ConditionRule(feature="close", operator="cross_above", threshold="ema_fast"),
            filters=[ConditionRule(feature="mtf_bias", operator="gt", threshold=0)],
            exit_rule=ConditionRule(feature="close", operator="cross_below", threshold="ema_slow"),
            session="global_24_7",
            risk_percent=1.0,
            parameters={"fast_period": 9, "slow_period": 21, "ema_fast_period": 9, "ema_slow_period": 21, "multiplier": 12, "time_stop_bars": 30},
            parameter_bounds=[
                ParameterBound(name="fast_period", min_val=5, max_val=15, default=9),
            ],
            used_fallback=True,
        )
    elif "CARRY" in theme_u or "SKEW" in theme_u:
        return StructuredHypothesis(
            theme="CARRY_VOL_REGIME",
            timeframe=timeframe,
            title=f"Carry Volatility Regime [{symbol}]",
            rationale="Trend participation conditioned on calm volatility skew.",
            entry_trigger=ConditionRule(feature="close", operator="cross_above", threshold="ema_fast"),
            filters=[ConditionRule(feature="carry_vol_skew", operator="lt", threshold=1.5)],
            exit_rule=ConditionRule(feature="close", operator="cross_below", threshold="ema_slow"),
            session="global_24_7",
            risk_percent=1.0,
            parameters={"fast_period": 9, "slow_period": 21, "ema_fast_period": 9, "ema_slow_period": 21, "short_period": 10, "long_period": 60, "time_stop_bars": 30},
            parameter_bounds=[
                ParameterBound(name="fast_period", min_val=5, max_val=15, default=9),
            ],
            used_fallback=True,
        )
    else:
        return StructuredHypothesis(
            theme="TREND_PULLBACK",
            timeframe=timeframe,
            title=f"Institutional Trend Pullback [{symbol}]",
            rationale="Enters dynamic order-block retracements aligned with higher timeframe EMA trend.",
            entry_trigger=ConditionRule(feature="ema_fast", operator="cross_above", threshold="ema_slow"),
            filters=[ConditionRule(feature="rsi", operator="gt", threshold=50)],
            exit_rule=ConditionRule(feature="ema_fast", operator="cross_below", threshold="ema_slow"),
            session="global_24_7",
            risk_percent=1.0,
            parameters={"fast_period": 8, "slow_period": 21, "ema_fast_period": 8, "ema_slow_period": 21, "rsi_period": 14, "time_stop_bars": 30},
            parameter_bounds=[
                ParameterBound(name="fast_period", min_val=5, max_val=15, default=8),
                ParameterBound(name="slow_period", min_val=15, max_val=40, default=21),
            ],
            used_fallback=True,
        )


def compile_structured_hypothesis_to_spec(
    hypo: StructuredHypothesis,
    symbol: str,
    timeframe: str | None = None,
    validate: bool = True,
) -> StrategySpec:
    """Deterministically compiles a StructuredHypothesis into a full, valid StrategySpec.

    Fails closed by raising typed CompileError if features are unregistered, thresholds
    are unresolvable, or operators conflict with input series types.
    """
    price_series = PRICE_SERIES
    boolean_flags = {"is_fvg", "is_ob", "is_kill_zone"}
    subfield_to_feature = SUBFIELD_TO_FEATURE

    def _normalize_condition_threshold(feat_name: str, thresh_val: Any) -> Any:
        if isinstance(thresh_val, str):
            t_clean = thresh_val.strip().lower()
            if t_clean in ("bullish", "long", "up", "true") or ("bullish" in t_clean and "bearish" not in t_clean):
                return "1"
            elif t_clean in ("bearish", "short", "down", "false") or ("bearish" in t_clean and "bullish" not in t_clean):
                return "-1"
            elif t_clean in ("neutral", "flat"):
                return "0"
            elif t_clean in ("london_open", "asian_session", "new_york", "new_york_session", "global_24_7"):
                return "1"
        return thresh_val

    # 0. Strict Fail-Closed Validation
    def _validate_rule(rule: ConditionRule, rule_name: str) -> None:
        feat = rule.feature.strip()
        op = rule.operator.strip().lower()
        thresh = _normalize_condition_threshold(feat, rule.threshold)
        rule.threshold = thresh

        if op in FORBIDDEN_OPERATORS:
            raise CompileError(
                f"COMPILE_ERROR in {rule_name}: Forbidden operator '{op}'. Compound 'and'/'or' are forbidden."
            )
        if op not in ALLOWED_OPERATORS:
            raise CompileError(
                f"COMPILE_ERROR in {rule_name}: Unsupported operator '{op}'. Allowed: {sorted(list(ALLOWED_OPERATORS))}."
            )

        base_f = _get_base_feature(feat)
        norm_f = feat.lower().replace(".", "_")
        is_known_feat = (
            base_f in ALLOWED_FEATURES
            or norm_f in price_series
            or norm_f in subfield_to_feature
            or ("." in feat and feat.split(".", 1)[0] in ALLOWED_FEATURES)
        )
        if not is_known_feat:
            from quantara.strategies.spec import suggest_closest_operands
            suggs = suggest_closest_operands(feat)
            sugg_str = f" Did you mean: {', '.join(suggs)}?" if suggs else ""
            raise CompileError(
                f"COMPILE_ERROR in {rule_name}: Feature '{feat}' does not resolve to any "
                f"declared feature input, price series, or numeric literal.{sugg_str}"
            )

        is_thresh_num = False
        lower_t = str(thresh).strip().lower()
        semantic_map = {
            "aligned": "1",
            "bullish": "1",
            "bearish": "-1",
            "unaligned": "0",
            "neutral": "0",
            "true": "1",
            "false": "0",
            "long": "1",
            "short": "-1",
        }
        if lower_t in semantic_map:
            thresh = semantic_map[lower_t]
            rule.threshold = thresh

        try:
            d = Decimal(str(thresh))
            is_thresh_num = d.is_finite()
        except Exception:
            is_thresh_num = False

        if not is_thresh_num:
            thresh_str = str(thresh).strip()
            # 1. Check if thresh_str matches a defined parameter
            if thresh_str in hypo.parameters:
                try:
                    d = Decimal(str(hypo.parameters[thresh_str]))
                    thresh = str(hypo.parameters[thresh_str])
                    rule.threshold = thresh
                    is_thresh_num = d.is_finite()
                except Exception:
                    pass
            # 2. Check if thresh_str matches a parameter bound default
            if not is_thresh_num:
                bounds_dict = {b.name: b.default for b in hypo.parameter_bounds}
                if thresh_str in bounds_dict:
                    try:
                        d = Decimal(str(bounds_dict[thresh_str]))
                        thresh = str(bounds_dict[thresh_str])
                        rule.threshold = thresh
                        is_thresh_num = d.is_finite()
                    except Exception:
                        pass

        if not is_thresh_num:
            thresh_str = str(thresh).strip()
            norm_thresh = thresh_str.lower().replace(".", "_")
            base_thresh = _get_base_feature(thresh_str)
            is_known_thresh = (
                base_thresh in ALLOWED_FEATURES
                or norm_thresh in price_series
                or norm_thresh in subfield_to_feature
                or ("." in thresh_str and thresh_str.split(".", 1)[0] in ALLOWED_FEATURES)
            )
            if not is_known_thresh:
                from quantara.strategies.spec import suggest_closest_operands
                suggs = suggest_closest_operands(thresh_str)
                sugg_str = f" Did you mean: {', '.join(suggs)}?" if suggs else ""
                raise CompileError(
                    f"COMPILE_ERROR in {rule_name}: Threshold operand '{thresh}' does not resolve to any "
                    f"declared feature input, price series, or numeric literal.{sugg_str}"
                )

        if op in ("cross_above", "cross_below"):
            if norm_f in boolean_flags:
                raise CompileError(
                    f"COMPILE_ERROR in {rule_name}: Operator '{op}' requires numeric series; "
                    f"'{feat}' is a boolean indicator flag."
                )
            if not is_thresh_num and str(thresh).lower().replace(".", "_") in boolean_flags:
                raise CompileError(
                    f"COMPILE_ERROR in {rule_name}: Operator '{op}' requires numeric series; "
                    f"'{thresh}' is a boolean indicator flag."
                )

    if validate:
        _validate_rule(hypo.entry_trigger, "entry_trigger")
        for idx, f in enumerate(hypo.filters):
            _validate_rule(f, f"filters[{idx}]")
        if isinstance(hypo.exit_rule, ConditionRule):
            _validate_rule(hypo.exit_rule, "exit_rule")

    tf = timeframe or hypo.timeframe or "M15"
    clean_sym = symbol.replace("/", "_").lower()
    clean_title = re.sub(r"[^a-zA-Z0-9_]", "_", hypo.title.lower()).strip("_")
    strat_key = f"strat_{clean_sym}_{clean_title[:24]}_{uuid4().hex[:6]}"

    # 1. Universe
    universe = UniverseSpec(
        instruments=(symbol,),
        timeframes=(tf,),
        allowed_sides=("long", "short"),
    )

    # 2. Features
    features_list: list[FeatureInputSpec] = []

    def _maybe_add_feature_input(feat_id: str, default_period: int = 14) -> None:
        if not feat_id:
            return
        try:
            Decimal(str(feat_id))
            return
        except Exception:
            pass

        clean_id = str(feat_id).strip()
        if clean_id in hypo.parameters or any(b.name == clean_id for b in hypo.parameter_bounds):
            return

        if clean_id.lower() in (
            "aligned", "bullish", "bearish", "unaligned", "neutral",
            "true", "false", "long", "short",
        ):
            return

        norm = feat_id.lower().replace(".", "_")
        if norm in PRICE_SERIES or feat_id.lower().strip() in PRICE_SERIES:
            return

        base_f = _get_base_feature(feat_id)
        if base_f in PRICE_SERIES or norm in PRICE_SERIES:
            return

        pref = feat_id.split(".", 1)[0].lower() if "." in feat_id else ""

        # Map known indicator families and subfields
        m_param = re.match(r"^([a-zA-Z]+)_(\d+)$", norm)
        if m_param and m_param.group(1) in ALLOWED_FEATURES:
            fam, digits = m_param.group(1), m_param.group(2)
            inp_id = norm
            feat_name = fam
            params = {"period": digits}
        elif "fast" in norm and ("ema" in norm or norm in ("ema_fast", "fast")):
            inp_id = "ema_fast"
            feat_name = "ema"
            p = str(hypo.parameters.get("fast_period", hypo.parameters.get("ema_fast_period", 9)))
            params = {"period": p}
        elif "slow" in norm and ("ema" in norm or norm in ("ema_slow", "slow")):
            inp_id = "ema_slow"
            feat_name = "ema"
            p = str(hypo.parameters.get("slow_period", hypo.parameters.get("ema_slow_period", 21)))
            params = {"period": p}
        elif "fast" in norm and ("atr" in norm or norm in ("atr_fast",)):
            inp_id = "atr_fast"
            feat_name = "atr"
            p = str(hypo.parameters.get("atr_fast_period", hypo.parameters.get("fast_period", 7)))
            params = {"period": p}
        elif "slow" in norm and ("atr" in norm or norm in ("atr_slow",)):
            inp_id = "atr_slow"
            feat_name = "atr"
            p = str(hypo.parameters.get("atr_slow_period", hypo.parameters.get("slow_period", hypo.parameters.get("atr_period", 21))))
            params = {"period": p}
        elif "fast" in norm and ("sma" in norm or norm in ("sma_fast",)):
            inp_id = "sma_fast"
            feat_name = "sma"
            p = str(hypo.parameters.get("sma_fast_period", hypo.parameters.get("fast_period", 10)))
            params = {"period": p}
        elif "slow" in norm and ("sma" in norm or norm in ("sma_slow",)):
            inp_id = "sma_slow"
            feat_name = "sma"
            p = str(hypo.parameters.get("sma_slow_period", hypo.parameters.get("slow_period", 50)))
            params = {"period": p}
        elif "fast" in norm and ("rsi" in norm or norm in ("rsi_fast",)):
            inp_id = "rsi_fast"
            feat_name = "rsi"
            p = str(hypo.parameters.get("rsi_fast_period", hypo.parameters.get("fast_period", 7)))
            params = {"period": p}
        elif "slow" in norm and ("rsi" in norm or norm in ("rsi_slow",)):
            inp_id = "rsi_slow"
            feat_name = "rsi"
            p = str(hypo.parameters.get("rsi_slow_period", hypo.parameters.get("slow_period", 21)))
            params = {"period": p}
        elif base_f == "donchian" or norm in ("donchian", "donchian_high", "donchian_low", "donchian_middle", "upper", "lower", "middle"):
            inp_id = pref if pref in ALLOWED_FEATURES else "donchian"
            feat_name = "donchian"
            p = str(hypo.parameters.get("donchian_period", 20))
            params = {"period": p}
        elif base_f == "bollinger" or norm in ("bollinger", "bollinger_upper", "bollinger_lower", "bollinger_middle"):
            inp_id = pref if pref in ALLOWED_FEATURES else "bollinger"
            feat_name = "bollinger"
            p = str(hypo.parameters.get("bollinger_period", 20))
            k = str(hypo.parameters.get("bollinger_k", hypo.parameters.get("std_dev", 2.0)))
            params = {"period": p, "k": k}
        elif base_f == "asian_range_fade" or norm in (
            "asian_range_fade", "asian_high", "asian_low", "asian_mid", "asian_midline", "mid",
            "range_mid", "session_mid", "buy_l1", "buy_l2", "sell_l1", "sell_l2", "is_fade_candidate"
        ):
            inp_id = pref if pref in ALLOWED_FEATURES else "asian_range_fade"
            feat_name = "asian_range_fade"
            params = {}
        elif base_f == "liquidity_sweep" or norm in (
            "liquidity_sweep", "sweep_high", "sweep_low", "swing_high", "swing_low",
            "recent_high", "recent_low", "bullish_sweep", "bearish_sweep"
        ):
            inp_id = pref if pref in ALLOWED_FEATURES else "liquidity_sweep"
            feat_name = "liquidity_sweep"
            lb = str(hypo.parameters.get("lookback", hypo.parameters.get("sweep_lookback", 20)))
            hb = str(hypo.parameters.get("hold_bars", hypo.parameters.get("sweep_hold_bars", 5)))
            params = {"lookback": lb, "hold_bars": hb}
        elif base_f == "order_block" or norm in ("order_block", "ob_high", "ob_low", "mean_threshold", "is_ob"):
            inp_id = pref if pref in ALLOWED_FEATURES else "order_block"
            feat_name = "order_block"
            disp = str(hypo.parameters.get("displacement_mult", hypo.parameters.get("ob_displacement", 1.5)))
            hb = str(hypo.parameters.get("hold_bars", hypo.parameters.get("ob_hold_bars", 10)))
            params = {"displacement_mult": disp, "hold_bars": hb}
        elif base_f == "mtf_bias" or norm in ("mtf_bias",):
            inp_id = pref if pref in ALLOWED_FEATURES else "mtf_bias"
            feat_name = "mtf_bias"
            fast_p = str(hypo.parameters.get("fast_period", 9))
            slow_p = str(hypo.parameters.get("slow_period", 21))
            mult = str(hypo.parameters.get("multiplier", 12))
            params = {"fast_period": fast_p, "slow_period": slow_p, "multiplier": mult}
        elif base_f == "carry_vol_skew" or norm in ("carry_vol_skew",):
            inp_id = pref if pref in ALLOWED_FEATURES else "carry_vol_skew"
            feat_name = "carry_vol_skew"
            sp = str(hypo.parameters.get("short_period", 10))
            lp = str(hypo.parameters.get("long_period", 60))
            params = {"short_period": sp, "long_period": lp}
        elif base_f == "sweep_break" or norm in ("sweep_break",):
            inp_id = pref if pref in ALLOWED_FEATURES else "sweep_break"
            feat_name = "sweep_break"
            params = {"int_len": "5", "atr_period": "14", "atr_min_mult": "1.0", "body_pct": "0.5"}
        elif base_f == "rsi" or norm in ("rsi",):
            inp_id = pref if pref in ALLOWED_FEATURES else "rsi"
            feat_name = "rsi"
            p = str(hypo.parameters.get("rsi_period", 14))
            params = {"period": p}
        elif base_f == "atr_percentile_rank" or norm in ("atr_percentile_rank", "atr_rank"):
            inp_id = "atr_percentile_rank"
            feat_name = "atr_percentile_rank"
            p = str(hypo.parameters.get("atr_period", hypo.parameters.get("period", 14)))
            w = str(hypo.parameters.get("atr_rank_window", hypo.parameters.get("window", 100)))
            params = {"period": p, "window": w}
        elif base_f == "atr" or norm in ("atr",):
            inp_id = pref if pref in ALLOWED_FEATURES else "atr"
            feat_name = "atr"
            p = str(hypo.parameters.get("atr_period", 14))
            params = {"period": p}
        elif base_f == "fvg" or norm in ("fvg", "is_fvg", "bullish_gap", "bearish_gap", "consequent_encroachment"):
            inp_id = pref if pref in ALLOWED_FEATURES else "fvg"
            feat_name = "fvg"
            gap = str(hypo.parameters.get("min_gap_pts", "2.0"))
            params = {"min_gap_pts": gap}
        elif base_f == "kill_zone" or norm in ("kill_zone", "is_kill_zone", "session_id"):
            inp_id = pref if pref in ALLOWED_FEATURES else "kill_zone"
            feat_name = "kill_zone"
            sess = str(hypo.parameters.get("session", hypo.session or "all"))
            params = {"session": sess}
        else:
            if base_f not in ALLOWED_FEATURES or base_f in PRICE_SERIES or norm in PRICE_SERIES:
                return
            inp_id = pref if pref in ALLOWED_FEATURES else feat_id
            feat_name = base_f
            p = str(
                hypo.parameters.get(f"{feat_id}_period")
                or hypo.parameters.get(f"{base_f}_period")
                or default_period
            )
            params = {"period": p}

        if any(item.id == inp_id for item in features_list):
            return

        features_list.append(
            FeatureInputSpec(
                id=inp_id,
                feature=f"{feat_name}@1.0.0",
                series="close",
                params=params,
            )
        )

    SEMANTIC_OPERAND_MAP = {
        "aligned": "1",
        "bullish": "1",
        "bearish": "-1",
        "unaligned": "0",
        "neutral": "0",
        "true": "1",
        "false": "0",
        "long": "1",
        "short": "-1",
    }

    def _resolve_operand(raw_op: Any) -> str:
        if raw_op is None:
            return ""
        s = str(raw_op).strip()
        lower_s = s.lower()
        if lower_s in SEMANTIC_OPERAND_MAP:
            return SEMANTIC_OPERAND_MAP[lower_s]
        if s in hypo.parameters:
            return str(hypo.parameters[s])
        for b in hypo.parameter_bounds:
            if b.name == s:
                return str(b.default)
        return s

    resolved_trig_thresh = _resolve_operand(hypo.entry_trigger.threshold)
    _maybe_add_feature_input(hypo.entry_trigger.feature)
    _maybe_add_feature_input(resolved_trig_thresh)
    for f in hypo.filters:
        _maybe_add_feature_input(f.feature)
        _maybe_add_feature_input(_resolve_operand(f.threshold))
    if isinstance(hypo.exit_rule, ConditionRule):
        _maybe_add_feature_input(hypo.exit_rule.feature)
        _maybe_add_feature_input(_resolve_operand(hypo.exit_rule.threshold))
    elif isinstance(hypo.exit_rule, dict) and "feature" in hypo.exit_rule:
        _maybe_add_feature_input(hypo.exit_rule.get("feature", ""))
        _maybe_add_feature_input(_resolve_operand(hypo.exit_rule.get("threshold", 0)))

    if not features_list:
        features_list.append(
            FeatureInputSpec(
                id="atr",
                feature="atr@1.0.0",
                series="close",
                params={"period": "14"},
            )
        )

    # 3. Entry Rule
    entry_cond = ConditionSpec(
        op=hypo.entry_trigger.operator,
        a=hypo.entry_trigger.feature,
        b=resolved_trig_thresh,
        lag=hypo.entry_trigger.lag,
    )
    filter_conds: list[ConditionSpec] = [
        ConditionSpec(op=f.operator, a=f.feature, b=_resolve_operand(f.threshold), lag=f.lag)
        for f in hypo.filters
    ]

    entry = EntryRuleSpec(
        condition=entry_cond,
        filters=tuple(filter_conds),
    )

    # 4. Exit Rule & Risk
    exit_signal = None
    if isinstance(hypo.exit_rule, ConditionRule):
        res_exit_thresh = _resolve_operand(hypo.exit_rule.threshold)
        exit_signal = ConditionSpec(
            op=hypo.exit_rule.operator,
            a=hypo.exit_rule.feature,
            b=res_exit_thresh,
            lag=hypo.exit_rule.lag,
        )
    elif isinstance(hypo.exit_rule, dict) and "feature" in hypo.exit_rule:
        feat = hypo.exit_rule.get("feature", "")
        res_exit_thresh = _resolve_operand(hypo.exit_rule.get("threshold", 0))
        exit_signal = ConditionSpec(
            op=hypo.exit_rule.get("operator", "gt"),
            a=feat,
            b=res_exit_thresh,
            lag=hypo.exit_rule.get("lag", 0),
        )

    time_stop = hypo.parameters.get("time_stop_bars")
    time_stop_val = int(time_stop) if time_stop is not None and int(time_stop) > 0 else 30
    exit_rule = ExitRuleSpec(
        signal=exit_signal,
        stop=StopLossSpec(
            type="fixed_pct",
            k=Decimal(str(hypo.parameters.get("stop_loss_pct", "0.015"))),
        ),
        time_stop_bars=time_stop_val,
    )

    risk_sizing = RiskAndSizingSpec(
        sizing_model="fixed_fractional@1",
        risk_fraction=Decimal(str(hypo.risk_percent / 100.0)),
    )

    execution = ExecutionSpec(
        template="standard_single_order@1",
        intrabar_policy="pessimistic",
    )

    clean_params: dict[str, Any] = {}
    for k, v in hypo.parameters.items():
        if isinstance(v, float):
            clean_params[k] = int(v) if v.is_integer() else Decimal(str(v))
        else:
            clean_params[k] = v

    # 5. Context Filter (Session constraints)
    context_spec = None
    is_crypto = "BTC" in symbol.upper() or "ETH" in symbol.upper()
    raw_session = str(hypo.session or "global_24_7").strip().upper()

    if is_crypto and raw_session not in ("GLOBAL_24_7", "ALL", ""):
        logger.info(
            "Crypto asset %s trades 24/7: normalizing session constraint '%s' -> 'global_24_7'",
            symbol,
            hypo.session,
        )
        raw_session = "GLOBAL_24_7"

    if raw_session not in ("GLOBAL_24_7", "ALL", ""):
        context_spec = ContextFilterSpec(
            session=SessionFilterSpec(allowed_sessions=(raw_session,)),
        )

    spec = StrategySpec(
        schema_version="strategy-spec/2",
        strategy_key=strat_key,
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        universe=universe,
        inputs=tuple(features_list),
        entry=entry,
        exit=exit_rule,
        risk_and_sizing=risk_sizing,
        execution=execution,
        parameters=clean_params,
        context=context_spec,
        origin="production",
        validate_conditions=validate,
    )
    return spec
