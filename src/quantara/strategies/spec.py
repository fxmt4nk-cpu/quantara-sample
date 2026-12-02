"""Canonical Strategy Specification format, validation, and serialization (Phase 5, ADR-11)."""

from __future__ import annotations

import difflib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from quantara.strategies.errors import (
    CompileError,
    ForbiddenFieldError,
    InvalidFeatureRefError,
    SchemaValidationError,
)
from quantara.strategies.identity import (
    StrategyIdentity,
    canonical_json,
    compute_params_hash,
    compute_strategy_id,
    compute_structure_hash,
)

__all__ = [
    "CompileError",
    "ConditionSpec",
    "ContextFilterSpec",
    "EntryRuleSpec",
    "ExecutionSpec",
    "ExitRuleSpec",
    "FeatureInputSpec",
    "NewsFilterSpec",
    "RegimeFilterSpec",
    "RiskAndSizingSpec",
    "SessionFilterSpec",
    "StopLossSpec",
    "StrategySpec",
    "TrailingStopSpec",
    "UniverseSpec",
    "classify_strategy_origin",
    "parse_strategy_spec",
    "suggest_closest_operands",
    "valid_operand_names",
    "validate_spec_dict",
]

_FEATURE_REF_REGEX = re.compile(r"^[a-z0-9_]+@[0-9]+\.[0-9]+\.[0-9]+$")

_FORBIDDEN_KEYS = frozenset(
    {
        "target_return",
        "daily_quota",
        "daily_target",
        "min_trades_per_day",
        "target_profit",
        "min_return",
        "expected_return",
        "code",
        "python_code",
        "callback",
        "script",
        "lambda",
        "eval",
        "exec",
    }
)


def _check_forbidden_fields(data: Any, path: str = "") -> None:
    """Recursively inspect mapping keys and reject prohibited fields."""
    if isinstance(data, Mapping):
        for k, v in data.items():
            if not isinstance(k, str):
                continue
            lower_k = k.lower().strip()
            if lower_k in _FORBIDDEN_KEYS:
                location = f" at {path}.{k}" if path else f" '{k}'"
                raise ForbiddenFieldError(
                    f"Forbidden field{location} rejected. "
                    "Strategy specifications cannot define code, callbacks, or return targets."
                )
            _check_forbidden_fields(v, f"{path}.{k}" if path else k)
    elif isinstance(data, (list, tuple)):
        for i, item in enumerate(data):
            _check_forbidden_fields(item, f"{path}[{i}]")


def _as_decimal(value: Any, name: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (Decimal, int, str)):
        raise SchemaValidationError(f"{name} must be a Decimal, int, or string numeric")
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise SchemaValidationError(f"{name} has invalid numeric format: {value}") from exc
    if not dec.is_finite():
        raise SchemaValidationError(f"{name} must be finite")
    return dec


def _as_uuid(value: Any, name: str) -> UUID:
    if isinstance(value, UUID):
        return value
    if not isinstance(value, str):
        raise SchemaValidationError(f"{name} must be a valid UUID string")
    try:
        return UUID(value)
    except ValueError as exc:
        raise SchemaValidationError(f"{name} must be a valid UUID format: {value}") from exc


@dataclass(frozen=True, slots=True)
class UniverseSpec:
    """Instruments, timeframes, and sides permitted for trading."""

    instruments: tuple[str, ...]
    timeframes: tuple[str, ...]
    allowed_sides: tuple[str, ...] = ("long",)

    def __post_init__(self) -> None:
        if not self.instruments:
            raise SchemaValidationError("universe.instruments cannot be empty")
        if not self.timeframes:
            raise SchemaValidationError("universe.timeframes cannot be empty")
        for side in self.allowed_sides:
            if side not in ("long", "short"):
                raise SchemaValidationError(f"Invalid side '{side}'; must be 'long' or 'short'")


@dataclass(frozen=True, slots=True)
class FeatureInputSpec:
    """Versioned feature input reference."""

    id: str
    feature: str
    series: str = "close"
    params: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.id.strip():
            raise SchemaValidationError("Feature input id cannot be empty")
        if not _FEATURE_REF_REGEX.match(self.feature):
            raise InvalidFeatureRefError(
                f"Feature reference '{self.feature}' must match 'name@major.minor.patch' format"
            )


@dataclass(frozen=True, slots=True)
class ConditionSpec:
    """Declarative signal condition evaluated on closed bars."""

    op: str
    a: str = ""
    b: str = ""
    lag: int = 0
    setup: ConditionSpec | None = None
    trigger: ConditionSpec | None = None
    max_lag: int = 1

    def __post_init__(self) -> None:
        valid_ops = {
            "cross_above",
            "cross_below",
            "gt",
            "gte",
            "lt",
            "lte",
            "eq",
            "neq",
            "then",
        }
        if self.op not in valid_ops:
            raise SchemaValidationError(
                f"Invalid condition operator '{self.op}'. Allowed: {valid_ops}"
            )

        if self.op == "then":
            if self.setup is None and (not self.a.strip() or not self.b.strip()):
                raise SchemaValidationError(
                    "Sequential 'then' condition requires either nested 'setup' and 'trigger' "
                    "or operands 'a' (setup) and 'b' (trigger)"
                )
            if self.max_lag < 1:
                raise SchemaValidationError(
                    f"Sequential 'then' condition max_lag must be >= 1 (got {self.max_lag})"
                )
        else:
            if not self.a.strip():
                raise SchemaValidationError("Condition operand 'a' cannot be empty")
            if not self.b.strip():
                raise SchemaValidationError("Condition operand 'b' cannot be empty")

        if self.lag < 0:
            raise SchemaValidationError(f"Condition lag cannot be negative (got {self.lag})")

    def to_dict(self) -> dict[str, Any]:
        """Serialize ConditionSpec to dictionary."""
        d: dict[str, Any] = {
            "op": self.op,
            "a": self.a,
            "b": self.b,
            "lag": self.lag,
        }
        if self.setup is not None:
            d["setup"] = self.setup.to_dict()
        if self.trigger is not None:
            d["trigger"] = self.trigger.to_dict()
        if self.max_lag != 1:
            d["max_lag"] = self.max_lag
        return d


@dataclass(frozen=True, slots=True)
class EntryRuleSpec:
    """Entry signal specification with optional filtering conditions."""

    condition: ConditionSpec
    filters: tuple[ConditionSpec, ...] = ()


@dataclass(frozen=True, slots=True)
class StopLossSpec:
    """Protective stop loss rule."""

    type: str  # "atr_multiple", "fixed_pct", "swing_extreme"
    k: Decimal = Decimal("1.0")
    atr_id: str | None = None
    lookback_bars: int = 5
    buffer_ticks: int = 2
    breakeven_at_r: Decimal | None = None

    def __post_init__(self) -> None:
        if self.type not in ("atr_multiple", "fixed_pct", "swing_extreme"):
            raise SchemaValidationError(f"Unknown stop loss type: {self.type}")
        if self.k <= 0:
            raise SchemaValidationError("Stop loss multiplier 'k' must be positive")
        if self.type == "atr_multiple" and not self.atr_id:
            raise SchemaValidationError("atr_multiple stop loss requires 'atr_id'")
        if self.type == "swing_extreme":
            if self.lookback_bars < 1:
                raise SchemaValidationError("lookback_bars must be >= 1 for swing_extreme")
            if self.buffer_ticks < 0:
                raise SchemaValidationError("buffer_ticks cannot be negative")
        if self.breakeven_at_r is not None and self.breakeven_at_r <= Decimal("0"):
            raise SchemaValidationError("breakeven_at_r must be positive")


@dataclass(frozen=True, slots=True)
class TrailingStopSpec:
    """Dynamic trailing stop rule."""

    type: str  # "atr_trail"
    k: Decimal
    activation_r: Decimal = Decimal("1.0")
    atr_id: str | None = None

    def __post_init__(self) -> None:
        if self.type != "atr_trail":
            raise SchemaValidationError(f"Unknown trailing stop type: {self.type}")
        if self.k <= 0:
            raise SchemaValidationError("Trailing stop multiplier 'k' must be positive")
        if self.activation_r < Decimal("0"):
            raise SchemaValidationError("Trailing stop activation_r cannot be negative")
        if not self.atr_id:
            raise SchemaValidationError("atr_trail requires 'atr_id'")


@dataclass(frozen=True, slots=True)
class ExitRuleSpec:
    """Exit rules governing trade termination."""

    signal: ConditionSpec | None = None
    stop: StopLossSpec | None = None
    trailing_stop: TrailingStopSpec | None = None
    time_stop_bars: int | None = None
    target_r: Decimal | None = None

    def __post_init__(self) -> None:
        if self.time_stop_bars is not None and self.time_stop_bars <= 0:
            raise SchemaValidationError("time_stop_bars must be positive")
        if self.target_r is not None and self.target_r <= Decimal("0"):
            raise SchemaValidationError("target_r must be positive")


@dataclass(frozen=True, slots=True)
class ExecutionSpec:
    """Order routing and execution parameters."""

    template: str = "standard_single_order@1"
    intrabar_policy: str = "pessimistic"

    def __post_init__(self) -> None:
        if self.intrabar_policy != "pessimistic":
            raise SchemaValidationError(
                "Only 'pessimistic' intrabar policy is permitted in Phase 5"
            )


@dataclass(frozen=True, slots=True)
class RiskAndSizingSpec:
    """Position sizing and volume limits."""

    sizing_model: str = "fixed_fractional@1"
    risk_fraction: Decimal = Decimal("0.01")
    max_volume_participation_pct: Decimal = Decimal("0.02")

    def __post_init__(self) -> None:
        if self.risk_fraction <= 0 or self.risk_fraction > Decimal("0.2"):
            raise SchemaValidationError("risk_fraction must be between 0 and 0.2 (max 20% risk)")
        if self.max_volume_participation_pct <= 0 or self.max_volume_participation_pct > Decimal(
            "0.2"
        ):
            raise SchemaValidationError(
                "max_volume_participation_pct must be between 0 and 0.2 (max 20% bar volume)"
            )


@dataclass(frozen=True, slots=True)
class SessionFilterSpec:
    """Trading session filter and intraday schedule constraints."""

    allowed_sessions: tuple[str, ...] = ("ALL",)
    exit_on_session_close: bool = False
    custom_windows_utc: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.allowed_sessions and not self.custom_windows_utc:
            raise SchemaValidationError(
                "SessionFilterSpec must declare allowed_sessions or custom_windows_utc"
            )


@dataclass(frozen=True, slots=True)
class NewsFilterSpec:
    """Historical news blackout and macroeconomic event filter."""

    blackout_pre_event_minutes: int = 15
    blackout_post_event_minutes: int = 15
    impact_levels: tuple[str, ...] = ("HIGH",)
    currencies: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.blackout_pre_event_minutes < 0:
            raise SchemaValidationError("blackout_pre_event_minutes cannot be negative")
        if self.blackout_post_event_minutes < 0:
            raise SchemaValidationError("blackout_post_event_minutes cannot be negative")


@dataclass(frozen=True, slots=True)
class RegimeFilterSpec:
    """Market regime filter (trend, volatility)."""

    allowed_trend_regimes: tuple[str, ...] = ("ALL",)
    allowed_volatility_regimes: tuple[str, ...] = ("ALL",)


@dataclass(frozen=True, slots=True)
class ContextFilterSpec:
    """Declarative contextual market filters (Phase 6 / Stage 1)."""

    session: SessionFilterSpec | None = None
    news: NewsFilterSpec | None = None
    regime: RegimeFilterSpec | None = None

    def to_dict(self) -> dict[str, Any]:
        res: dict[str, Any] = {}
        if self.session is not None:
            res["session"] = {
                "allowed_sessions": list(self.session.allowed_sessions),
                "exit_on_session_close": self.session.exit_on_session_close,
                "custom_windows_utc": list(self.session.custom_windows_utc),
            }
        if self.news is not None:
            res["news"] = {
                "blackout_pre_event_minutes": self.news.blackout_pre_event_minutes,
                "blackout_post_event_minutes": self.news.blackout_post_event_minutes,
                "impact_levels": list(self.news.impact_levels),
                "currencies": list(self.news.currencies),
            }
        if self.regime is not None:
            res["regime"] = {
                "allowed_trend_regimes": list(self.regime.allowed_trend_regimes),
                "allowed_volatility_regimes": list(self.regime.allowed_volatility_regimes),
            }
        return res


BASE_PRICE_SERIES: frozenset[str] = frozenset({
    "close", "open", "high", "low", "volume", "timestamp", "timestamps",
    "ohlcv", "price", "prices", "candle", "bars", "hl2", "hlc3", "ohlc4",
    "ohlcv_close", "ohlcv_open", "ohlcv_high", "ohlcv_low", "ohlcv_volume",
    "bars_close", "bars_open", "bars_high", "bars_low", "bars_volume",
    "asian_session", "london_open", "new_york", "new_york_session", "global_24_7",
    "true", "false", "long", "short", "bullish", "bearish", "aligned", "unaligned", "neutral",
})

BOOLEAN_FLAGS: frozenset[str] = frozenset({"is_fvg", "is_ob", "is_kill_zone"})

KNOWN_SUBFIELDS: dict[str, str] = {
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
    "recent_high": "liquidity_sweep",
    "recent_low": "liquidity_sweep",
    "bullish_sweep": "liquidity_sweep",
    "bearish_sweep": "liquidity_sweep",
    "ob_high": "order_block",
    "ob_low": "order_block",
    "mean_threshold": "order_block",
    "is_ob": "order_block",
    "sweep_high": "liquidity_sweep",
    "sweep_low": "liquidity_sweep",
    "swing_high": "liquidity_sweep",
    "swing_low": "liquidity_sweep",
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

REGISTERED_FEATURE_NAMES: frozenset[str] = frozenset({
    "sma", "ema", "rsi", "macd", "atr", "atr_percentile_rank", "bollinger", "donchian", "fvg",
    "kill_zone", "liquidity_sweep", "mtf_bias", "mtf_consensus", "order_block",
    "carry_vol_skew", "alpha15_cfd", "dual_thrust", "sweep_break",
    "asian_range_fade", "fibonacci_ote", "brooks_market_cycle", "causal_fvg",
    "causal_order_block", "intermarket_spread_zscore", "lead_lag_cross_correlation",
    "ornstein_uhlenbeck_half_life", "garch11_volatility", "connors_rsi_pullback",
    "session_spread_volatility", "dxy_yield_differential",
})


def valid_operand_names(spec_context: Any = None) -> list[str]:
    """Return a sorted, deduplicated list of all valid operand names resolvable by the compiler."""
    names = set(BASE_PRICE_SERIES) | set(KNOWN_SUBFIELDS.keys()) | set(REGISTERED_FEATURE_NAMES)
    if spec_context is not None:
        if hasattr(spec_context, "inputs"):
            for inp in spec_context.inputs:
                names.add(inp.id)
                names.add(inp.feature.split("@")[0])
        if hasattr(spec_context, "parameters") and spec_context.parameters:
            names.update(spec_context.parameters.keys())
    return sorted(names)


def suggest_closest_operands(bad_operand: str, spec_context: Any = None, max_suggestions: int = 3) -> list[str]:
    """Find up to max_suggestions closest valid operand names for a rejected bad operand."""
    valid_names = valid_operand_names(spec_context)
    clean = bad_operand.strip().lower()
    return difflib.get_close_matches(clean, valid_names, n=max_suggestions, cutoff=0.3)


@dataclass(frozen=True, slots=True)
class StrategySpec:
    """Complete, machine-readable strategy definition (Strategies as Data)."""

    schema_version: str
    strategy_key: str
    hypothesis_id: UUID
    hypothesis_lineage_id: UUID
    universe: UniverseSpec
    inputs: tuple[FeatureInputSpec, ...]
    entry: EntryRuleSpec
    exit: ExitRuleSpec
    execution: ExecutionSpec = field(default_factory=ExecutionSpec)
    risk_and_sizing: RiskAndSizingSpec = field(default_factory=RiskAndSizingSpec)
    parameters: Mapping[str, Any] = field(default_factory=dict)
    context: ContextFilterSpec | None = None
    origin: str = "production"
    relaxed: bool = False
    relaxation_history: tuple[str, ...] = field(default_factory=tuple)
    validate_conditions: bool = True

    def __post_init__(self) -> None:
        if self.schema_version not in ("strategy-spec/1", "strategy-spec/2"):
            raise SchemaValidationError(
                f"Invalid schema_version '{self.schema_version}'; "
                "must be 'strategy-spec/1' or 'strategy-spec/2'"
            )
        if self.context is not None and self.schema_version == "strategy-spec/1":
            raise SchemaValidationError("Context filters require 'strategy-spec/2' schema version")
        if not self.strategy_key.strip():
            raise SchemaValidationError("strategy_key cannot be empty")
        if not self.inputs:
            raise SchemaValidationError("Strategy must declare at least one feature input")
        if self.validate_conditions:
            self._validate_conditions()

    def _validate_conditions(self) -> None:
        declared_input_ids = {inp.id for inp in self.inputs}
        declared_param_names = set(self.parameters.keys()) if self.parameters else set()
        price_series = BASE_PRICE_SERIES
        boolean_flags = BOOLEAN_FLAGS
        known_subfields = KNOWN_SUBFIELDS
        registered_feature_names = REGISTERED_FEATURE_NAMES

        def _is_numeric_constant(val: str) -> bool:
            try:
                d = Decimal(str(val))
                return d.is_finite()
            except Exception:
                return False

        def _is_resolvable(operand: str) -> bool:
            if not operand:
                return True
            if _is_numeric_constant(operand):
                return True
            norm = operand.lower().replace(".", "_")
            if norm in price_series:
                return True
            clean_op = operand.lstrip(".")
            if clean_op in declared_param_names:
                return True
            if norm in ("aligned", "unaligned", "bullish", "bearish", "long", "short", "true", "false", "neutral"):
                return True
            if clean_op in declared_input_ids or clean_op in registered_feature_names:
                return True
            if "_" in clean_op:
                prefix_part, suffix_part = clean_op.rsplit("_", 1)
                if suffix_part.isdigit() and (
                    prefix_part in registered_feature_names or prefix_part in declared_input_ids
                ):
                    return True
            if clean_op in known_subfields:
                parent_feat = known_subfields[clean_op]
                if (
                    parent_feat in declared_input_ids
                    or parent_feat in registered_feature_names
                    or any(inp.feature.startswith(f"{parent_feat}@") for inp in self.inputs)
                ):
                    return True
            if any(
                clean_op.startswith(f"{inp_id}.")
                or f".{clean_op}." in inp_id
                or clean_op.endswith(f".{inp_id}")
                for inp_id in declared_input_ids
            ):
                return True
            if "." in operand:
                pref, subfield = operand.split(".", 1)
                if pref in declared_input_ids or any(
                    inp.feature.startswith(f"{pref}@") for inp in self.inputs
                ):
                    return True
                if pref in registered_feature_names and any(
                    inp.feature.startswith(f"{pref}@") or inp.id == pref for inp in self.inputs
                ):
                    return True
                if subfield in known_subfields:
                    p = known_subfields[subfield]
                    if p in declared_input_ids or any(
                        inp.feature.startswith(f"{p}@") or inp.id == p for inp in self.inputs
                    ):
                        return True
            return False

        def _check_cond(cond: ConditionSpec | None, context_name: str) -> None:
            if cond is None:
                return
            if cond.op in ("cross_above", "cross_below"):
                if cond.a in boolean_flags:
                    raise CompileError(
                        f"COMPILE_ERROR in {context_name}: Operator '{cond.op}' requires numeric series; "
                        f"'{cond.a}' is a boolean indicator flag."
                    )
                if cond.b in boolean_flags:
                    raise CompileError(
                        f"COMPILE_ERROR in {context_name}: Operator '{cond.op}' requires numeric series; "
                        f"'{cond.b}' is a boolean indicator flag."
                    )

            if cond.a and not _is_resolvable(cond.a):
                suggestions = suggest_closest_operands(cond.a, self)
                sugg_str = f" Did you mean: {', '.join(suggestions)}?" if suggestions else ""
                raise CompileError(
                    f"COMPILE_ERROR in {context_name}: Feature '{cond.a}' does not resolve to any "
                    f"declared feature input, price series, or numeric literal.{sugg_str}"
                )
            if cond.b and not _is_resolvable(cond.b):
                suggestions = suggest_closest_operands(cond.b, self)
                sugg_str = f" Did you mean: {', '.join(suggestions)}?" if suggestions else ""
                raise CompileError(
                    f"COMPILE_ERROR in {context_name}: Threshold operand '{cond.b}' does not resolve to "
                    f"any declared feature input, price series, or numeric literal.{sugg_str}"
                )
            if cond.setup:
                _check_cond(cond.setup, f"{context_name}.setup")
            if cond.trigger:
                _check_cond(cond.trigger, f"{context_name}.trigger")

        if self.entry:
            if self.entry.condition:
                _check_cond(self.entry.condition, "entry.condition")
            if self.entry.filters:
                for idx, filt in enumerate(self.entry.filters):
                    _check_cond(filt, f"entry.filters[{idx}]")
        if self.exit and self.exit.signal:
            _check_cond(self.exit.signal, "exit.signal")

    @property
    def identity(self) -> StrategyIdentity:
        return StrategyIdentity.from_spec(self.to_dict(), self.parameters)

    @property
    def structure_hash(self) -> str:
        return compute_structure_hash(self.to_dict())

    @property
    def params_hash(self) -> str:
        return compute_params_hash(self.parameters)

    @property
    def strategy_id(self) -> str:
        return compute_strategy_id(self.structure_hash, self.params_hash)

    def to_dict(self) -> dict[str, Any]:
        """Convert StrategySpec to a plain serializable dictionary."""
        inputs_list = [
            {
                "id": inp.id,
                "feature": inp.feature,
                "series": inp.series,
                "params": dict(inp.params),
            }
            for inp in self.inputs
        ]

        entry_dict = {
            "condition": self.entry.condition.to_dict(),
            "filters": [f.to_dict() for f in self.entry.filters],
        }

        exit_dict: dict[str, Any] = {
            "time_stop_bars": self.exit.time_stop_bars,
        }
        if self.exit.target_r is not None:
            exit_dict["target_r"] = str(self.exit.target_r)
        if self.exit.signal:
            exit_dict["signal"] = self.exit.signal.to_dict()
        if self.exit.stop:
            st_dict: dict[str, Any] = {
                "type": self.exit.stop.type,
                "k": str(self.exit.stop.k),
                "atr_id": self.exit.stop.atr_id,
            }
            if self.exit.stop.type == "swing_extreme":
                st_dict["lookback_bars"] = self.exit.stop.lookback_bars
                st_dict["buffer_ticks"] = self.exit.stop.buffer_ticks
            if self.exit.stop.breakeven_at_r is not None:
                st_dict["breakeven_at_r"] = str(self.exit.stop.breakeven_at_r)
            exit_dict["stop"] = st_dict
        if self.exit.trailing_stop:
            exit_dict["trailing_stop"] = {
                "type": self.exit.trailing_stop.type,
                "k": str(self.exit.trailing_stop.k),
                "activation_r": str(self.exit.trailing_stop.activation_r),
                "atr_id": self.exit.trailing_stop.atr_id,
            }

        spec_dict: dict[str, Any] = {
            "schema_version": self.schema_version,
            "strategy_key": self.strategy_key,
            "hypothesis_id": str(self.hypothesis_id),
            "hypothesis_lineage_id": str(self.hypothesis_lineage_id),
            "universe": {
                "instruments": list(self.universe.instruments),
                "timeframes": list(self.universe.timeframes),
                "allowed_sides": list(self.universe.allowed_sides),
            },
            "inputs": inputs_list,
            "entry": entry_dict,
            "exit": exit_dict,
            "execution": {
                "template": self.execution.template,
                "intrabar_policy": self.execution.intrabar_policy,
            },
            "risk_and_sizing": {
                "sizing_model": self.risk_and_sizing.sizing_model,
                "risk_fraction": str(self.risk_and_sizing.risk_fraction),
                "max_volume_participation_pct": str(
                    self.risk_and_sizing.max_volume_participation_pct
                ),
            },
            "parameters": dict(self.parameters),
            "origin": self.origin,
        }
        if self.relaxed:
            spec_dict["relaxed"] = True
            spec_dict["relaxation_history"] = list(self.relaxation_history)
        if self.context is not None:
            spec_dict["context"] = self.context.to_dict()
        return spec_dict

    def to_json(self) -> str:
        """Serialize StrategySpec to canonical JSON string."""
        return canonical_json(self.to_dict())


def classify_strategy_origin(strategy_key: str, explicit_origin: str | None = None) -> str:
    """Classify strategy origin as 'production', 'test', or 'dogfood'."""
    if explicit_origin in ("production", "test", "dogfood"):
        return explicit_origin
    sk = strategy_key.lower()
    if sk.startswith(("promoted_dogfood", "dogfood")) or "_dogfood" in sk:
        return "dogfood"
    if (
        sk.startswith(("test_", "strat_", "vwap_strat", "mock_"))
        or "test" in sk
        or "mock" in sk
    ):
        return "test"
    return "production"


def validate_spec_dict(raw: Mapping[str, Any]) -> None:
    """Validate raw mapping against StrategySpec schema and security rules."""
    if not isinstance(raw, Mapping):
        raise SchemaValidationError("Strategy specification must be a dictionary")
    _check_forbidden_fields(raw)

    required_keys = (
        "schema_version",
        "strategy_key",
        "hypothesis_id",
        "hypothesis_lineage_id",
        "universe",
        "inputs",
        "entry",
        "exit",
    )
    for k in required_keys:
        if k not in raw:
            raise SchemaValidationError(f"Missing required field '{k}' in StrategySpec")


def _parse_condition_spec(c_data: Mapping[str, Any]) -> ConditionSpec:
    op = str(c_data.get("op", "eq"))
    if op in ("and", "AND", "&&"):
        op = "then" if (c_data.get("setup") or c_data.get("trigger")) else "gte"
    setup = None
    if "setup" in c_data and c_data["setup"]:
        setup = _parse_condition_spec(c_data["setup"])
    trigger = None
    if "trigger" in c_data and c_data["trigger"]:
        trigger = _parse_condition_spec(c_data["trigger"])
    return ConditionSpec(
        op=op,
        a=str(c_data.get("a", "")),
        b=str(c_data.get("b", "")),
        lag=int(c_data.get("lag", 0)),
        setup=setup,
        trigger=trigger,
        max_lag=int(c_data.get("max_lag", 1)),
    )


def parse_strategy_spec(raw: str | Mapping[str, Any]) -> StrategySpec:
    """Parse JSON string or dictionary into validated StrategySpec."""
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise SchemaValidationError(f"Invalid JSON in strategy specification: {exc}") from exc
    elif isinstance(raw, Mapping):
        data = dict(raw)
    else:
        raise SchemaValidationError("StrategySpec must be a JSON string or mapping")

    validate_spec_dict(data)

    # Parse universe
    u_data = data["universe"]
    universe = UniverseSpec(
        instruments=tuple(u_data.get("instruments", ())),
        timeframes=tuple(u_data.get("timeframes", ())),
        allowed_sides=tuple(u_data.get("allowed_sides", ("long",))),
    )

    # Parse inputs
    inputs = tuple(
        FeatureInputSpec(
            id=inp["id"],
            feature=inp["feature"],
            series=inp.get("series", "close"),
            params=dict(inp.get("params", {})),
        )
        for inp in data["inputs"]
    )

    # Parse entry
    e_data = data["entry"]
    c_data = e_data.get("condition", e_data)
    extra_filters = []
    if isinstance(c_data, dict) and c_data.get("op") == "and":
        if "conditions" in c_data and isinstance(c_data["conditions"], list) and c_data["conditions"]:
            entry_cond = _parse_condition_spec(c_data["conditions"][0])
            extra_filters = [_parse_condition_spec(sc) for sc in c_data["conditions"][1:]]
        elif c_data.get("setup") and c_data.get("trigger"):
            entry_cond = _parse_condition_spec(c_data["trigger"])
            extra_filters = [_parse_condition_spec(c_data["setup"])]
        else:
            entry_cond = _parse_condition_spec(c_data)
    else:
        entry_cond = _parse_condition_spec(c_data)

    raw_filters = tuple(extra_filters) + tuple(_parse_condition_spec(f) for f in e_data.get("filters", ()))
    # Invariant: filters express state conditions. Convert accidental instantaneous crosses to state inequalities.
    sanitized_filters = []
    for f in raw_filters:
        if f.op == "cross_above":
            sanitized_filters.append(
                ConditionSpec(op="gt", a=f.a, b=f.b, lag=f.lag, setup=f.setup, trigger=f.trigger, max_lag=f.max_lag)
            )
        elif f.op == "cross_below":
            sanitized_filters.append(
                ConditionSpec(op="lt", a=f.a, b=f.b, lag=f.lag, setup=f.setup, trigger=f.trigger, max_lag=f.max_lag)
            )
        else:
            sanitized_filters.append(f)
    entry = EntryRuleSpec(condition=entry_cond, filters=tuple(sanitized_filters))

    # Parse exit
    x_data = data["exit"]
    exit_signal = None
    if "signal" in x_data and x_data["signal"]:
        xs_data = x_data["signal"]
        if isinstance(xs_data, dict) and xs_data.get("op") == "and":
            if "conditions" in xs_data and isinstance(xs_data["conditions"], list) and xs_data["conditions"]:
                exit_signal = _parse_condition_spec(xs_data["conditions"][0])
            elif xs_data.get("trigger"):
                exit_signal = _parse_condition_spec(xs_data["trigger"])
            else:
                exit_signal = _parse_condition_spec(xs_data)
        else:
            exit_signal = _parse_condition_spec(xs_data)

    stop = None
    if "stop" in x_data and x_data["stop"]:
        st = x_data["stop"]
        be_r = None
        if "breakeven_at_r" in st and st["breakeven_at_r"] is not None:
            be_r = _as_decimal(st["breakeven_at_r"], "exit.stop.breakeven_at_r")
        stop = StopLossSpec(
            type=st["type"],
            k=_as_decimal(st.get("k", "1.0"), "exit.stop.k"),
            atr_id=st.get("atr_id"),
            lookback_bars=int(st.get("lookback_bars", 5)),
            buffer_ticks=int(st.get("buffer_ticks", 2)),
            breakeven_at_r=be_r,
        )

    trailing = None
    if "trailing_stop" in x_data and x_data["trailing_stop"]:
        tr = x_data["trailing_stop"]
        act_r = Decimal("1.0")
        if "activation_r" in tr and tr["activation_r"] is not None:
            act_r = _as_decimal(tr["activation_r"], "exit.trailing_stop.activation_r")
        trailing = TrailingStopSpec(
            type=tr["type"],
            k=_as_decimal(tr["k"], "exit.trailing_stop.k"),
            activation_r=act_r,
            atr_id=tr.get("atr_id"),
        )

    target_r = None
    if "target_r" in x_data and x_data["target_r"] is not None:
        target_r = _as_decimal(x_data["target_r"], "exit.target_r")

    exit_rule = ExitRuleSpec(
        signal=exit_signal,
        stop=stop,
        trailing_stop=trailing,
        time_stop_bars=x_data.get("time_stop_bars"),
        target_r=target_r,
    )

    # Execution & Risk
    exec_data = data.get("execution", {})
    execution = ExecutionSpec(
        template=exec_data.get("template", "standard_single_order@1"),
        intrabar_policy=exec_data.get("intrabar_policy", "pessimistic"),
    )

    r_data = data.get("risk_and_sizing", {})
    risk_and_sizing = RiskAndSizingSpec(
        sizing_model=r_data.get("sizing_model", "fixed_fractional@1"),
        risk_fraction=_as_decimal(r_data.get("risk_fraction", "0.01"), "risk_fraction"),
        max_volume_participation_pct=_as_decimal(
            r_data.get("max_volume_participation_pct", "0.02"), "max_volume_participation_pct"
        ),
    )

    context = None
    if "context" in data and data["context"] is not None:
        c_dict = data["context"]
        session_spec = None
        if "session" in c_dict and c_dict["session"] is not None:
            s_data = c_dict["session"]
            session_spec = SessionFilterSpec(
                allowed_sessions=tuple(s_data.get("allowed_sessions", ("ALL",))),
                exit_on_session_close=bool(s_data.get("exit_on_session_close", False)),
                custom_windows_utc=tuple(s_data.get("custom_windows_utc", ())),
            )
        news_spec = None
        if "news" in c_dict and c_dict["news"] is not None:
            n_data = c_dict["news"]
            news_spec = NewsFilterSpec(
                blackout_pre_event_minutes=int(n_data.get("blackout_pre_event_minutes", 15)),
                blackout_post_event_minutes=int(n_data.get("blackout_post_event_minutes", 15)),
                impact_levels=tuple(n_data.get("impact_levels", ("HIGH",))),
                currencies=tuple(n_data.get("currencies", ())),
            )
        regime_spec = None
        if "regime" in c_dict and c_dict["regime"] is not None:
            r_data = c_dict["regime"]
            regime_spec = RegimeFilterSpec(
                allowed_trend_regimes=tuple(r_data.get("allowed_trend_regimes", ("ALL",))),
                allowed_volatility_regimes=tuple(
                    r_data.get("allowed_volatility_regimes", ("ALL",))
                ),
            )
        context = ContextFilterSpec(
            session=session_spec,
            news=news_spec,
            regime=regime_spec,
        )

    return StrategySpec(
        schema_version=data["schema_version"],
        strategy_key=data["strategy_key"],
        hypothesis_id=_as_uuid(data["hypothesis_id"], "hypothesis_id"),
        hypothesis_lineage_id=_as_uuid(data["hypothesis_lineage_id"], "hypothesis_lineage_id"),
        universe=universe,
        inputs=inputs,
        entry=entry,
        exit=exit_rule,
        execution=execution,
        risk_and_sizing=risk_and_sizing,
        parameters=dict(data.get("parameters", {})),
        context=context,
        origin=classify_strategy_origin(data["strategy_key"], data.get("origin")),
        relaxed=bool(data.get("relaxed", False)),
        relaxation_history=tuple(data.get("relaxation_history", ())),
    )
