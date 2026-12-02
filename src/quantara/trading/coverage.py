"""Read-only live signal coverage, lookback warmup calculation, and audit diagnostics.

Computes exact indicator lookback and closed-bar warmup requirements for enrolled
declarative StrategySpecs, compares them against live pipeline fetch budgets, and
classifies coverage gaps without modifying strategy or broker state.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any

from quantara.strategies.spec import (
    ConditionSpec,
    StrategySpec,
    classify_strategy_origin,
    parse_strategy_spec,
)

__all__ = [
    "CANONICAL_TRADING_PAIRS",
    "CoverageClassification",
    "StrategyCoverageRecord",
    "TIMEFRAME_MINUTES",
    "audit_strategy_coverage",
    "build_live_fetch_plan",
    "canonicalize_pair",
    "canonicalize_timeframe",
    "compute_enrolled_live_coverage",
    "compute_feature_warmup_bars",
    "compute_spec_warmup_requirements",
    "generate_coverage_audit",
    "is_bar_stale_for_timeframe",
    "render_coverage_markdown",
]

CANONICAL_TRADING_PAIRS: tuple[str, ...] = (
    "EUR/USD",
    "GBP/USD",
    "USD/JPY",
    "AUD/USD",
    "USD/CAD",
    "XAU/USD",
    "BTC/USD",
    "ETH/USD",
)

_PAIR_BY_COMPACT: dict[str, str] = {
    "EURUSD": "EUR/USD",
    "GBPUSD": "GBP/USD",
    "USDJPY": "USD/JPY",
    "AUDUSD": "AUD/USD",
    "USDCAD": "USD/CAD",
    "XAUUSD": "XAU/USD",
    "BTCUSD": "BTC/USD",
    "BTCUSDT": "BTC/USD",
    "ETHUSD": "ETH/USD",
    "ETHUSDT": "ETH/USD",
}

TIMEFRAME_MINUTES: dict[str, int] = {
    "M1": 1,
    "1M": 1,
    "1": 1,
    "M5": 5,
    "5M": 5,
    "5": 5,
    "M15": 15,
    "15M": 15,
    "15": 15,
    "M30": 30,
    "30M": 30,
    "30": 30,
    "H1": 60,
    "1H": 60,
    "60": 60,
    "H4": 240,
    "4H": 240,
    "240": 240,
    "D1": 1440,
    "1D": 1440,
    "1440": 1440,
}

MINUTES_TO_TIMEFRAME: dict[int, str] = {
    1: "M1",
    5: "M5",
    15: "M15",
    30: "M30",
    60: "H1",
    240: "H4",
    1440: "D1",
}


class CoverageClassification(StrEnum):
    """Coverage status for an enrolled strategy in the live execution pipeline."""

    OK = "OK"
    SYMBOL_NOT_FETCHED = "SYMBOL_NOT_FETCHED"
    TIMEFRAME_NOT_SUPPORTED_LIVE = "TIMEFRAME_NOT_SUPPORTED_LIVE"
    INSUFFICIENT_WARMUP = "INSUFFICIENT_WARMUP"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class StrategyCoverageRecord:
    """Detailed coverage and warmup audit record for one enrolled strategy."""

    strategy_id: str
    origin: str
    classification: CoverageClassification
    reason: str
    spec_found: bool
    symbols: tuple[str, ...]
    raw_instruments: tuple[str, ...]
    timeframes: tuple[str, ...]
    primary_timeframe: str | None
    primary_timeframe_minutes: int | None
    features: tuple[dict[str, Any], ...]
    max_lookback_bars: int
    required_bars_by_tf: dict[str, int]
    fetched_bars_primary: int
    recommended_fetch_bars: int


def canonicalize_pair(raw_symbol: str) -> str | None:
    """Return canonical slash pair (e.g. 'EUR/USD') if valid, else None."""
    compact = raw_symbol.strip().upper().replace("/", "").replace("-", "").replace("_", "")
    return _PAIR_BY_COMPACT.get(compact)


def canonicalize_timeframe(raw_tf: str) -> tuple[str, int] | None:
    """Map raw timeframe string to canonical (label, minutes)."""
    clean = raw_tf.strip().upper()
    mins = TIMEFRAME_MINUTES.get(clean)
    if mins is None:
        return None
    label = MINUTES_TO_TIMEFRAME.get(mins, clean)
    return label, mins


def _parse_int(val: Any, default: int) -> int:
    if val is None:
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        try:
            return int(Decimal(str(val)))
        except Exception:
            return default


def compute_feature_warmup_bars(
    feature_ref: str,
    params: Mapping[str, Any],
    timeframe_minutes: int = 15,
) -> int:
    """Compute exact minimum closed bars required by an indicator before bar[last] is valid."""
    name = feature_ref.split("@", 1)[0].strip().lower()

    if name in {
        "close",
        "open",
        "high",
        "low",
        "volume",
        "timestamp",
        "timestamps",
        "ohlcv",
        "price",
        "bars",
        "kill_zone",
        "economic_calendar_blackout",
    }:
        return 1

    if name in {"sma", "ema", "bollinger", "donchian", "atr", "brooks_cycle"}:
        key = "ema_period" if name == "brooks_cycle" else "period"
        default = 20 if name in {"bollinger", "donchian", "brooks_cycle"} else 14
        return max(1, _parse_int(params.get(key), default))

    if name == "rsi":
        return max(2, _parse_int(params.get("period"), 14) + 1)

    if name == "atr_percentile_rank":
        period = _parse_int(params.get("period"), 14)
        window = _parse_int(params.get("window"), 100)
        return max(2, period + window - 1)

    if name == "macd":
        slow = _parse_int(params.get("slow", params.get("slow_period")), 26)
        signal = _parse_int(params.get("signal", params.get("signal_period")), 9)
        return max(2, slow + signal)

    if name == "mtf_bias":
        slow_p = _parse_int(params.get("slow_period"), 30)
        mult = _parse_int(params.get("multiplier"), 12)
        return max(2, slow_p * mult)

    if name == "mtf_consensus":
        slow_p = _parse_int(params.get("slow_period"), 21)
        m1 = _parse_int(params.get("m1_mult"), 1)
        m2 = _parse_int(params.get("m2_mult"), 4)
        m3 = _parse_int(params.get("m3_mult"), 16)
        m4 = _parse_int(params.get("m4_mult"), 64)
        return max(2, slow_p * max(m1, m2, m3, m4))

    if name == "carry_vol_skew":
        long_p = _parse_int(params.get("long_period"), 60)
        return max(3, long_p + 1)

    if name == "connors_rsi_pullback":
        ma_p = _parse_int(params.get("ma_period"), 200)
        rsi_p = _parse_int(params.get("rsi_period"), 2)
        return max(ma_p, rsi_p + 1, 100)

    if name in {"dual_thrust", "liquidity_sweep", "session_spread_volatility"}:
        lb = _parse_int(params.get("lookback"), 12)
        return max(2, lb + 1)

    if name == "fibonacci_ote":
        lb = _parse_int(params.get("lookback_bars"), 20)
        return max(2, lb + 1)

    if name == "sweep_break":
        int_len = _parse_int(params.get("int_len"), 5)
        atr_p = _parse_int(params.get("atr_period"), 14)
        return max(atr_p, 2 * int_len + 1)

    if name == "alpha15_cfd":
        return max(5, _parse_int(params.get("period"), 14) + 5)

    if name in {"fvg", "causal_fvg"}:
        return 3

    if name in {"order_block", "causal_ob"}:
        hold = _parse_int(params.get("hold_bars"), 10)
        return max(20, hold + 5)

    if name in {"intermarket_spread_zscore", "ornstein_uhlenbeck_half_life"}:
        default = 48 if name == "intermarket_spread_zscore" else 60
        return max(10, _parse_int(params.get("period"), default))

    if name == "garch11_volatility":
        return max(10, _parse_int(params.get("period"), 30))

    if name == "lead_lag_cross_correlation":
        lb = _parse_int(params.get("lookback"), 48)
        lag = _parse_int(params.get("max_lag"), 5)
        return max(10, lb + lag)

    if name == "dxy_yield_differential":
        mom = _parse_int(params.get("momentum_period"), 14)
        zs = _parse_int(params.get("zscore_period"), 20)
        return max(5, mom + zs)

    if name == "asian_range_fade":
        # Needs at least one full UTC day of bars so 00:00-08:00 UTC Asian range
        # is anchored cleanly even late in the NY session.
        bars_per_day = max(1, int(math.ceil(1440 / max(1, timeframe_minutes))))
        return max(24, bars_per_day)

    return 20


def _max_condition_lag(node: ConditionSpec | Any | None) -> int:
    if node is None:
        return 0
    if hasattr(node, "lag"):
        return max(0, int(node.lag))
    children = getattr(node, "children", ())
    return max((_max_condition_lag(c) for c in children), default=0)


def compute_spec_warmup_requirements(spec: StrategySpec) -> dict[str, Any]:
    """Compute symbol/timeframe/feature warmup requirements for a StrategySpec."""
    raw_insts = tuple(spec.universe.instruments)
    canonical_syms: list[str] = []
    for raw in raw_insts:
        pair = canonicalize_pair(raw)
        if pair and pair not in canonical_syms:
            canonical_syms.append(pair)

    raw_tfs = spec.universe.timeframes or ("M15",)
    parsed_tfs: list[tuple[str, int]] = []
    for raw_tf in raw_tfs:
        mapped = canonicalize_timeframe(raw_tf)
        if mapped and mapped not in parsed_tfs:
            parsed_tfs.append(mapped)

    if not parsed_tfs:
        parsed_tfs = [("M15", 15)]

    primary_label, primary_mins = parsed_tfs[0]

    features_info: list[dict[str, Any]] = []
    max_feat_warmup = 1
    for inp in spec.inputs:
        w = compute_feature_warmup_bars(inp.feature, inp.params, timeframe_minutes=primary_mins)
        max_feat_warmup = max(max_feat_warmup, w)
        features_info.append(
            {
                "id": inp.id,
                "feature": inp.feature,
                "params": dict(inp.params),
                "warmup_bars": w,
            }
        )

    exit_lb = 0
    if spec.exit.stop and getattr(spec.exit.stop, "lookback_bars", None):
        exit_lb = int(spec.exit.stop.lookback_bars)

    max_lag = _max_condition_lag(spec.entry.condition)
    for flt in spec.entry.filters:
        max_lag = max(max_lag, _max_condition_lag(flt))

    max_lookback = max(20, max_feat_warmup + max_lag, exit_lb)
    # Add convergence margin (25% or min +50 bars) for recursive indicators (EMA/RSI/ATR)
    safety_margin = max(50, int(math.ceil(max_lookback * 0.25)))
    recommended_fetch = max_lookback + safety_margin

    required_by_tf = {label: max_lookback for label, _ in parsed_tfs}

    return {
        "symbols": tuple(canonical_syms),
        "raw_instruments": raw_insts,
        "timeframes": tuple(label for label, _ in parsed_tfs),
        "timeframe_minutes": tuple(mins for _, mins in parsed_tfs),
        "primary_timeframe": primary_label,
        "primary_timeframe_minutes": primary_mins,
        "features": tuple(features_info),
        "max_lookback_bars": max_lookback,
        "recommended_fetch_bars": recommended_fetch,
        "required_bars_by_tf": required_by_tf,
    }


def _find_spec_file(specs_dir: Path, strategy_id: str) -> Path | None:
    direct = specs_dir / f"{strategy_id}.json"
    if direct.exists():
        return direct
    enrolled = specs_dir / "enrolled" / f"{strategy_id}.json"
    if enrolled.exists():
        return enrolled
    return None


def audit_strategy_coverage(
    strategy_id: str,
    origin: str,
    spec: StrategySpec | None,
    *,
    fetched_symbols: Sequence[str],
    fetched_bars_by_tf_minutes: Mapping[int, int],
) -> StrategyCoverageRecord:
    """Classify one strategy's live signal coverage against current live pipeline fetch config."""
    fetched_sym_set = {canonicalize_pair(s) or s.upper() for s in fetched_symbols}

    if spec is None:
        return StrategyCoverageRecord(
            strategy_id=strategy_id,
            origin=origin,
            classification=CoverageClassification.UNKNOWN,
            reason="StrategySpec JSON file missing or unparseable on disk",
            spec_found=False,
            symbols=(),
            raw_instruments=(),
            timeframes=(),
            primary_timeframe=None,
            primary_timeframe_minutes=None,
            features=(),
            max_lookback_bars=0,
            required_bars_by_tf={},
            fetched_bars_primary=0,
            recommended_fetch_bars=0,
        )

    reqs = compute_spec_warmup_requirements(spec)
    syms: tuple[str, ...] = reqs["symbols"]
    raw_insts: tuple[str, ...] = reqs["raw_instruments"]
    tfs: tuple[str, ...] = reqs["timeframes"]
    primary_tf: str = reqs["primary_timeframe"]
    primary_mins: int = reqs["primary_timeframe_minutes"]
    max_lookback: int = reqs["max_lookback_bars"]
    rec_fetch: int = reqs["recommended_fetch_bars"]
    fetched_primary = int(fetched_bars_by_tf_minutes.get(primary_mins, 0))

    if not syms:
        return StrategyCoverageRecord(
            strategy_id=strategy_id,
            origin=origin,
            classification=CoverageClassification.UNKNOWN,
            reason=f"Non-canonical or unmatchable universe.instruments={list(raw_insts)}",
            spec_found=True,
            symbols=syms,
            raw_instruments=raw_insts,
            timeframes=tfs,
            primary_timeframe=primary_tf,
            primary_timeframe_minutes=primary_mins,
            features=reqs["features"],
            max_lookback_bars=max_lookback,
            required_bars_by_tf=reqs["required_bars_by_tf"],
            fetched_bars_primary=fetched_primary,
            recommended_fetch_bars=rec_fetch,
        )

    if not any(s in fetched_sym_set for s in syms):
        return StrategyCoverageRecord(
            strategy_id=strategy_id,
            origin=origin,
            classification=CoverageClassification.SYMBOL_NOT_FETCHED,
            reason=f"Target symbol(s) {list(syms)} not in live fetched symbols",
            spec_found=True,
            symbols=syms,
            raw_instruments=raw_insts,
            timeframes=tfs,
            primary_timeframe=primary_tf,
            primary_timeframe_minutes=primary_mins,
            features=reqs["features"],
            max_lookback_bars=max_lookback,
            required_bars_by_tf=reqs["required_bars_by_tf"],
            fetched_bars_primary=fetched_primary,
            recommended_fetch_bars=rec_fetch,
        )

    if primary_mins not in fetched_bars_by_tf_minutes or fetched_bars_by_tf_minutes[primary_mins] <= 0:
        return StrategyCoverageRecord(
            strategy_id=strategy_id,
            origin=origin,
            classification=CoverageClassification.TIMEFRAME_NOT_SUPPORTED_LIVE,
            reason=f"Primary timeframe {primary_tf} ({primary_mins}m) is not fetched by live pipeline",
            spec_found=True,
            symbols=syms,
            raw_instruments=raw_insts,
            timeframes=tfs,
            primary_timeframe=primary_tf,
            primary_timeframe_minutes=primary_mins,
            features=reqs["features"],
            max_lookback_bars=max_lookback,
            required_bars_by_tf=reqs["required_bars_by_tf"],
            fetched_bars_primary=fetched_primary,
            recommended_fetch_bars=rec_fetch,
        )

    if fetched_primary < max_lookback:
        return StrategyCoverageRecord(
            strategy_id=strategy_id,
            origin=origin,
            classification=CoverageClassification.INSUFFICIENT_WARMUP,
            reason=(
                f"Fetched {fetched_primary} {primary_tf} bars < required {max_lookback} bars "
                f"(recommended {rec_fetch})"
            ),
            spec_found=True,
            symbols=syms,
            raw_instruments=raw_insts,
            timeframes=tfs,
            primary_timeframe=primary_tf,
            primary_timeframe_minutes=primary_mins,
            features=reqs["features"],
            max_lookback_bars=max_lookback,
            required_bars_by_tf=reqs["required_bars_by_tf"],
            fetched_bars_primary=fetched_primary,
            recommended_fetch_bars=rec_fetch,
        )

    return StrategyCoverageRecord(
        strategy_id=strategy_id,
        origin=origin,
        classification=CoverageClassification.OK,
        reason=(
            f"Covered: {syms[0]} {primary_tf}, fetched {fetched_primary} >= required {max_lookback} bars"
        ),
        spec_found=True,
        symbols=syms,
        raw_instruments=raw_insts,
        timeframes=tfs,
        primary_timeframe=primary_tf,
        primary_timeframe_minutes=primary_mins,
        features=reqs["features"],
        max_lookback_bars=max_lookback,
        required_bars_by_tf=reqs["required_bars_by_tf"],
        fetched_bars_primary=fetched_primary,
        recommended_fetch_bars=rec_fetch,
    )


def generate_coverage_audit(
    enrolled_rows: Sequence[tuple[str, str]],
    specs_dir: Path,
    *,
    fetched_symbols: Sequence[str],
    fetched_bars_by_tf_minutes: Mapping[int, int],
    research_instruments: Sequence[str] = CANONICAL_TRADING_PAIRS,
    include_test: bool = False,
) -> dict[str, Any]:
    """Build complete coverage audit JSON payload from enrolled DB strategies and specs_dir."""
    records: list[StrategyCoverageRecord] = []
    counts: dict[str, int] = {c.value: 0 for c in CoverageClassification}

    for strategy_id, raw_origin in enrolled_rows:
        origin = classify_strategy_origin(strategy_id, raw_origin)
        if not include_test and origin != "production":
            continue
        sf = _find_spec_file(specs_dir, strategy_id)
        spec: StrategySpec | None = None
        if sf is not None:
            try:
                spec = parse_strategy_spec(sf.read_text(encoding="utf-8"))
            except Exception:
                spec = None
        rec = audit_strategy_coverage(
            strategy_id=strategy_id,
            origin=origin,
            spec=spec,
            fetched_symbols=fetched_symbols,
            fetched_bars_by_tf_minutes=fetched_bars_by_tf_minutes,
        )
        records.append(rec)
        counts[rec.classification.value] += 1

    fetched_sym_set = {canonicalize_pair(s) or s.upper() for s in fetched_symbols}
    research_only_instruments = [
        sym for sym in research_instruments if (canonicalize_pair(sym) or sym.upper()) not in fetched_sym_set
    ]

    max_required_by_tf: dict[str, int] = {}
    for rec in records:
        if rec.primary_timeframe and rec.max_lookback_bars > 0:
            cur = max_required_by_tf.get(rec.primary_timeframe, 0)
            max_required_by_tf[rec.primary_timeframe] = max(cur, rec.max_lookback_bars)

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "total_enrolled_evaluated": len(records),
        "live_fetched_symbols": list(fetched_symbols),
        "live_fetched_bars_by_timeframe": {
            MINUTES_TO_TIMEFRAME.get(k, f"{k}m"): v for k, v in fetched_bars_by_tf_minutes.items()
        },
        "research_only_instruments": research_only_instruments,
        "classification_counts": counts,
        "max_required_bars_by_timeframe": max_required_by_tf,
        "strategies": [asdict(r) for r in records],
    }


def render_coverage_markdown(audit: Mapping[str, Any]) -> str:
    """Render human-readable Markdown audit report from coverage audit dictionary."""
    counts = audit["classification_counts"]
    lines = [
        "# Quantara Live Signal Coverage Audit",
        "",
        f"**Generated:** {audit['generated_at']}  ",
        f"**Production Enrolled Strategies Evaluated:** {audit['total_enrolled_evaluated']}  ",
        f"**Live Fetched Symbols:** {', '.join(audit['live_fetched_symbols'])}  ",
        f"**Live Fetched Bars per Timeframe:** `{json.dumps(audit['live_fetched_bars_by_timeframe'])}`  ",
        f"**Research Instruments Not Currently Live-Traded:** {', '.join(audit['research_only_instruments']) or 'None'}  ",
        "",
        "## Classification Summary",
        "",
        "| Classification | Count |",
        "| :--- | :---: |",
    ]
    for k, v in counts.items():
        lines.append(f"| `{k}` | **{v}** |")

    lines.extend(
        [
            "",
            "## Max Required Lookback by Timeframe",
            "",
            "| Timeframe | Max Required Closed Bars |",
            "| :--- | :---: |",
        ]
    )
    for tf, req in sorted(audit.get("max_required_bars_by_timeframe", {}).items()):
        lines.append(f"| `{tf}` | `{req}` |")

    lines.extend(
        [
            "",
            "## Per-Strategy Breakdown",
            "",
            "| Strategy | Symbols | Timeframes | Max Lookback | Fetched (Primary) | Classification | Reason |",
            "| :--- | :--- | :--- | :---: | :---: | :--- | :--- |",
        ]
    )
    for s in audit["strategies"]:
        syms = ", ".join(s["symbols"]) if s["symbols"] else f"RAW:{','.join(s['raw_instruments'])}"
        tfs = ", ".join(s["timeframes"]) if s["timeframes"] else "-"
        lines.append(
            f"| `{s['strategy_id']}` | `{syms}` | `{tfs}` | {s['max_lookback_bars']} | "
            f"{s['fetched_bars_primary']} | `{s['classification']}` | {s['reason']} |"
        )
    lines.append("")
    return "\n".join(lines)


def is_bar_stale_for_timeframe(
    broker_time: datetime,
    candle_close_time: datetime,
    timeframe_minutes: int,
    *,
    multiplier: float = 2.0,
) -> bool:
    """Return True if a closed candle exceeds the timeframe-scaled freshness threshold."""
    b_ts = broker_time if broker_time.tzinfo is not None else broker_time.replace(tzinfo=UTC)
    c_ts = (
        candle_close_time
        if candle_close_time.tzinfo is not None
        else candle_close_time.replace(tzinfo=UTC)
    )
    max_age_seconds = max(1, int(timeframe_minutes)) * 60.0 * multiplier
    return (b_ts - c_ts).total_seconds() > max_age_seconds


def build_live_fetch_plan(
    specs: Mapping[str, StrategySpec],
    *,
    enrolled_keys: Sequence[str] | set[str] | None = None,
    config_symbols: Sequence[str] = (
        "EUR/USD",
        "GBP/USD",
        "USD/JPY",
        "XAU/USD",
        "BTC/USD",
        "ETH/USD",
    ),
    explicit_symbols: Sequence[str] | None = None,
    max_fetch_count: int = 2500,
    min_floor_by_tf: Mapping[str, int] | None = None,
) -> dict[str, dict[str, int]]:
    """Derive symbol -> {tf_label: fetch_count} plan from enrolled specs + config defaults.

    Hard invariants:
    - SOL/USD and SOLUSDT are unconditionally filtered out.
    - Fetch count per (symbol, timeframe) covers max required lookback + margin, capped at max_fetch_count.
    """
    floors = dict(min_floor_by_tf or {"M15": 150, "H1": 100})
    active_key_set = set(enrolled_keys) if enrolled_keys is not None else set(specs.keys())

    # 1. Resolve target symbol list
    ordered_symbols: list[str] = []

    def _add_symbol(raw_sym: str) -> None:
        compact = raw_sym.upper().replace("/", "").replace("-", "").replace("_", "")
        if "SOL" in compact:
            return
        canon = canonicalize_pair(raw_sym)
        if canon and canon not in ordered_symbols:
            ordered_symbols.append(canon)

    if explicit_symbols and [s.lower() for s in explicit_symbols] != ["auto"]:
        for s in explicit_symbols:
            _add_symbol(s)
    else:
        for s in config_symbols:
            _add_symbol(s)
        for key in sorted(active_key_set):
            spec = specs.get(key)
            if spec is None:
                continue
            reqs = compute_spec_warmup_requirements(spec)
            for sym in reqs["symbols"]:
                _add_symbol(sym)

    # 2. Accumulate timeframe budgets per symbol
    plan: dict[str, dict[str, int]] = {}
    for sym in ordered_symbols:
        tf_counts: dict[str, int] = dict(floors)
        for key in active_key_set:
            spec = specs.get(key)
            if spec is None:
                continue
            reqs = compute_spec_warmup_requirements(spec)
            if sym not in reqs["symbols"]:
                continue
            rec_fetch = min(max_fetch_count, int(reqs["recommended_fetch_bars"]))
            for tf_label in reqs["timeframes"]:
                floor_val = floors.get(tf_label, 100)
                desired = min(max_fetch_count, max(floor_val, rec_fetch))
                tf_counts[tf_label] = max(tf_counts.get(tf_label, 0), desired)
        plan[sym] = tf_counts

    return plan


def compute_enrolled_live_coverage(
    enrolled_rows: Sequence[tuple[str, str]],
    specs_dir: Path,
    *,
    include_test: bool = False,
) -> dict[str, Any]:
    """Compute read-only live signal coverage summary using the dynamic live fetch plan."""
    parsed_specs: dict[str, StrategySpec] = {}
    enrolled_keys: list[str] = []
    for strategy_id, raw_origin in enrolled_rows:
        origin = classify_strategy_origin(strategy_id, raw_origin)
        if not include_test and origin != "production":
            continue
        enrolled_keys.append(strategy_id)
        sf = _find_spec_file(specs_dir, strategy_id)
        if sf is None:
            continue
        try:
            parsed_specs[strategy_id] = parse_strategy_spec(sf.read_text(encoding="utf-8"))
        except Exception:
            continue

    plan = build_live_fetch_plan(parsed_specs, enrolled_keys=enrolled_keys)
    fetched_symbols = tuple(plan.keys())
    fetched_bars_by_tf_minutes: dict[int, int] = {}
    for tf_map in plan.values():
        for tf_label, bar_count in tf_map.items():
            mins = TIMEFRAME_MINUTES.get(tf_label.upper())
            if mins is not None:
                fetched_bars_by_tf_minutes[mins] = max(
                    fetched_bars_by_tf_minutes.get(mins, 0),
                    int(bar_count),
                )

    return generate_coverage_audit(
        enrolled_rows=enrolled_rows,
        specs_dir=specs_dir,
        fetched_symbols=fetched_symbols,
        fetched_bars_by_tf_minutes=fetched_bars_by_tf_minutes,
        include_test=include_test,
    )
