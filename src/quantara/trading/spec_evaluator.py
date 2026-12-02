"""Dynamic StrategySpec Live Signal Evaluator for Quantara.

Ingests canonical JSON StrategySpec models (Phase 5/6), hot-reloads them from disk,
computes feature series across closed candle streams, evaluates DSL entry rules,
and emits mathematically validated EvaluatedSetup instances into the live execution pipeline.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Collection, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from quantara.features.cache import prepare_feature_cache
from quantara.features.registry import FeatureRegistry, default_registry
from quantara.features.series import feature_context
from quantara.market_data import NormalizedCandle, Timeframe, VolumeUnit
from quantara.portfolio.risk_parity import MultiAssetRiskParityEngine
from quantara.strategies.dsl import evaluate_entry_rule
from quantara.strategies.regime_parameters import RegimeParameterSelector
from quantara.strategies.spec import StrategySpec, parse_strategy_spec
from quantara.trading.coverage import compute_spec_warmup_requirements
from quantara.trading.setups import EvaluatedSetup, calculate_risk_position_size

logger = logging.getLogger("quantara.trading.spec_evaluator")

_MINUTES_TO_TF_ENUM: dict[int, Timeframe] = {
    1: Timeframe.M1,
    5: Timeframe.M5,
    15: Timeframe.M15,
    30: Timeframe.M30,
    60: Timeframe.H1,
    240: Timeframe.H4,
    1440: Timeframe.D1,
}


def normalize_symbol(sym: str) -> str:
    """Normalize symbol for cross-market matching (e.g. 'XAU/USD' -> 'XAUUSD')."""
    s = sym.upper().replace("/", "").replace("-", "").replace("_", "")
    if s.endswith("USDT"):
        s = s[:-1]
    return s


def timeframe_to_minutes(tf_str: str) -> int:
    """Map canonical timeframe strings to minute intervals."""
    clean = tf_str.upper().strip()
    if clean in ("M1", "1", "1M"):
        return 1
    if clean in ("M5", "5", "5M"):
        return 5
    if clean in ("M15", "15", "15M"):
        return 15
    if clean in ("M30", "30", "30M"):
        return 30
    if clean in ("H1", "60", "1H"):
        return 60
    if clean in ("H4", "240", "4H"):
        return 240
    if clean in ("D1", "1D", "1440"):
        return 1440
    return 15  # Default to 15m


class DynamicSpecEvaluator:
    """Evaluates dynamic StrategySpec instances against live closed candlestick feeds.

    Features:
    1. Hot-reloads specs from disk without daemon restart.
    2. Respects enrollment and rejection registries.
    3. Calculates feature series dynamically using Quantara Feature Registry.
    4. Evaluates DSL entry conditions on closed bar.
    5. Calculates dynamic ATR-based stop-loss and take-profit.
    6. Attaches FORTRESS position sizing and emits EvaluatedSetup objects.
    """

    def __init__(
        self,
        specs_dir: Path | str,
        registry: FeatureRegistry | None = None,
        default_risk_pct: Decimal = Decimal("1.0"),
        risk_parity_engine: MultiAssetRiskParityEngine | None = None,
        regime_selector: RegimeParameterSelector | None = None,
    ) -> None:
        self.specs_dir = Path(specs_dir)
        self.registry = registry or default_registry()
        self.default_risk_pct = default_risk_pct
        self.risk_parity_engine = risk_parity_engine or MultiAssetRiskParityEngine()
        self.regime_selector = regime_selector or RegimeParameterSelector()

        # Loaded specs: strategy_key -> StrategySpec
        self._loaded_specs: dict[str, StrategySpec] = {}
        self._spec_mtimes: dict[str, float] = {}
        self._spec_required_bars: dict[str, int] = {}
        self._emitted_signals: set[str] = set()  # "strategy_key:symbol:bar_time"
        self._warmup_warn_last_ts: dict[str, float] = {}
        self.insufficient_warmup_count: int = 0
        self.insufficient_warmup_details: dict[str, str] = {}

        # Initial load
        self.reload_specs()

    def reset_cycle_counters(self) -> None:
        """Reset per-cycle fail-closed telemetry counters."""
        self.insufficient_warmup_count = 0
        self.insufficient_warmup_details.clear()

    def _warn_insufficient_warmup(
        self,
        strategy_key: str,
        symbol: str,
        tf_minutes: int,
        have_bars: int,
        required_bars: int,
        reason: str,
    ) -> None:
        """Fail closed with a rate-limited WARNING and counter increment."""
        self.insufficient_warmup_count += 1
        detail_key = f"{strategy_key}:{symbol}:{tf_minutes}m"
        self.insufficient_warmup_details[detail_key] = reason
        now_ts = datetime.now(UTC).timestamp()
        last_ts = self._warmup_warn_last_ts.get(detail_key, 0.0)
        if now_ts - last_ts >= 900.0:  # rate-limit to once every 15m per strategy/symbol/tf
            self._warmup_warn_last_ts[detail_key] = now_ts
            logger.warning(
                "Fail-closed insufficient_warmup for %s on %s (%dm): have=%d required=%d (%s)",
                strategy_key,
                symbol,
                tf_minutes,
                have_bars,
                required_bars,
                reason,
            )

    def reload_specs(self) -> int:
        """Scan specs directory and hot-reload updated or newly enrolled StrategySpecs."""
        if not self.specs_dir.exists():
            return 0

        # Load enrolled and rejected status if present
        enrolled_file = self.specs_dir / "enrolled_strategies.json"
        rejected_file = self.specs_dir / "rejected_strategies.json"

        enrolled_keys: set[str] = set()
        if enrolled_file.exists():
            try:
                enrolled_data = json.loads(enrolled_file.read_text(encoding="utf-8"))
                enrolled_keys = {
                    k
                    for k, v in enrolled_data.items()
                    if isinstance(v, dict) and v.get("status") == "ACTIVE"
                }
            except Exception as exc:
                logger.warning("Failed to parse %s: %s", enrolled_file, exc)

        rejected_keys: set[str] = set()
        if rejected_file.exists():
            try:
                rejected_data = json.loads(rejected_file.read_text(encoding="utf-8"))
                rejected_keys = set(rejected_data.keys())
            except Exception as exc:
                logger.warning("Failed to parse %s: %s", rejected_file, exc)

        spec_files = list(self.specs_dir.glob("*.json"))
        enrolled_dir = self.specs_dir / "enrolled"
        if enrolled_dir.exists():
            spec_files.extend(enrolled_dir.glob("*.json"))

        reloaded_count = 0
        current_keys: set[str] = set()

        for sf in spec_files:
            if sf.name in ("enrolled_strategies.json", "rejected_strategies.json"):
                continue

            strat_key = sf.stem
            current_keys.add(strat_key)

            # Skip rejected strategies
            if strat_key in rejected_keys:
                self._loaded_specs.pop(strat_key, None)
                continue

            # Prioritize enrolled: if enrolled_file exists, only load actively enrolled strategies
            # Exception: ARLF strategies bypass gate restrictions per founder order
            is_arlf = "arlf" in strat_key.lower() or "asian_range_limit_fade" in strat_key.lower()
            if enrolled_file.exists() and strat_key not in enrolled_keys and not is_arlf:
                self._loaded_specs.pop(strat_key, None)
                self._spec_mtimes.pop(strat_key, None)
                continue

            mtime = sf.stat().st_mtime
            if strat_key in self._loaded_specs and self._spec_mtimes.get(strat_key) == mtime:
                continue

            try:
                spec_raw = sf.read_text(encoding="utf-8")
                spec = parse_strategy_spec(spec_raw)
                self._loaded_specs[spec.strategy_key] = spec
                self._spec_mtimes[strat_key] = mtime
                self._spec_required_bars[spec.strategy_key] = int(
                    compute_spec_warmup_requirements(spec)["max_lookback_bars"]
                )
                reloaded_count += 1
                logger.info("Hot-reloaded StrategySpec: %s (%s)", spec.strategy_key, sf.name)
            except Exception as exc:
                logger.warning("Failed to parse StrategySpec %s: %s", sf.name, exc)

        # Evict deleted specs
        for key in list(self._loaded_specs.keys()):
            if key not in current_keys:
                self._loaded_specs.pop(key, None)
                self._spec_mtimes.pop(key, None)
                self._spec_required_bars.pop(key, None)

        return reloaded_count

    @property
    def active_strategies(self) -> dict[str, StrategySpec]:
        """Return currently mounted active strategies."""
        return dict(self._loaded_specs)

    def evaluate(
        self,
        symbol: str,
        bars: Mapping[int, list[list[Any]]],
        account_balance: Decimal | None = None,
        risk_pct: Decimal | None = None,
        max_notional_pct: Decimal | None = None,
        active_keys: Collection[str] | None = None,
    ) -> list[EvaluatedSetup]:
        """Evaluate all active StrategySpecs matching the symbol and available candle streams."""
        if not self._loaded_specs:
            return []

        norm_sym = normalize_symbol(symbol)
        effective_risk = risk_pct or self.default_risk_pct
        validated_setups: list[EvaluatedSetup] = []
        active_key_set = set(active_keys) if active_keys is not None else None

        for strat_key, spec in self._loaded_specs.items():
            if active_key_set is not None and strat_key not in active_key_set:
                continue
            # 1. Match Instrument Universe
            allowed_instruments = [normalize_symbol(inst) for inst in spec.universe.instruments]
            if allowed_instruments and norm_sym not in allowed_instruments:
                continue

            # 2. Determine Required Timeframe & Lookback (Fail-Closed: never silently fall back TF or run un-warmed)
            req_tf_minutes = 15  # default
            if spec.universe.timeframes:
                req_tf_minutes = timeframe_to_minutes(spec.universe.timeframes[0])

            required_bars = self._spec_required_bars.get(strat_key)
            if required_bars is None:
                required_bars = int(compute_spec_warmup_requirements(spec)["max_lookback_bars"])
                self._spec_required_bars[strat_key] = required_bars

            raw_candles = bars.get(req_tf_minutes)
            if not raw_candles:
                self._warn_insufficient_warmup(
                    strat_key,
                    norm_sym,
                    req_tf_minutes,
                    0,
                    required_bars,
                    f"Required timeframe {req_tf_minutes}m missing from live feed",
                )
                continue

            if len(raw_candles) < required_bars:
                self._warn_insufficient_warmup(
                    strat_key,
                    norm_sym,
                    req_tf_minutes,
                    len(raw_candles),
                    required_bars,
                    f"Need {required_bars} closed {req_tf_minutes}m bars for indicator warmup, got {len(raw_candles)}",
                )
                continue

            tf_enum = _MINUTES_TO_TF_ENUM.get(req_tf_minutes, Timeframe.M15)

            # 3. Convert to NormalizedCandle list for Feature Registry
            candles = [
                NormalizedCandle(
                    instrument_id=UUID("00000000-0000-0000-0000-000000000000"),
                    specification_id=UUID("00000000-0000-0000-0000-000000000000"),
                    source_id=UUID("00000000-0000-0000-0000-000000000000"),
                    mapping_id=UUID("00000000-0000-0000-0000-000000000000"),
                    run_id=UUID("00000000-0000-0000-0000-000000000000"),
                    timeframe=tf_enum,
                    bar_start_ns=int(c[0]) * 1_000_000,
                    bar_end_ns=int(c[6]) * 1_000_000,
                    open=Decimal(str(c[1])),
                    high=Decimal(str(c[2])),
                    low=Decimal(str(c[3])),
                    close=Decimal(str(c[4])),
                    volume=Decimal(str(c[5]))
                    if len(c) > 5 and c[5] is not None
                    else Decimal("100.0"),
                    volume_unit=VolumeUnit.BASE,
                    availability_time=datetime.fromtimestamp(int(c[6]) / 1000, tz=UTC),
                    ingestion_time=datetime.fromtimestamp(int(c[6]) / 1000, tz=UTC),
                )
                for c in raw_candles
            ]

            # 4. Compute Feature Cache
            try:
                with feature_context():
                    feature_cache = prepare_feature_cache(spec, candles, self.registry)
            except Exception as exc:
                logger.debug("Feature calculation error for %s on %s: %s", strat_key, symbol, exc)
                continue

            last_idx = len(candles) - 1
            last_candle = candles[last_idx]
            bar_time = int(last_candle.bar_end_ns // 1_000_000)
            sig_key = f"{strat_key}:{norm_sym}:{bar_time}"

            if sig_key in self._emitted_signals:
                continue

            # 5. Evaluate Entry Rule
            try:
                should_enter = evaluate_entry_rule(spec.entry, feature_cache, last_idx)
            except Exception as exc:
                logger.debug("DSL evaluation error for %s on %s: %s", strat_key, symbol, exc)
                continue

            if not should_enter:
                continue

            # 6. Signal triggered — calculate entry, SL, TP, and Sizing
            entry_price = Decimal(str(last_candle.close))
            side = "LONG"
            if (
                spec.universe.allowed_sides
                and "short" in spec.universe.allowed_sides
                and "long" not in spec.universe.allowed_sides
            ):
                side = "SHORT"

            # Stop loss calculation (Fixed pips, Swing extreme, ATR, or fallback)
            rr_ratio = (
                Decimal(str(spec.exit.target_r))
                if spec.exit.target_r is not None
                else (
                    Decimal(str(spec.parameters["rr_multiple"]))
                    if "rr_multiple" in spec.parameters
                    else Decimal("1.5")
                )
            )
            if "sl_pips" in spec.parameters and "pip_size" in spec.parameters:
                sl_dist = Decimal(str(spec.parameters["sl_pips"])) * Decimal(
                    str(spec.parameters["pip_size"])
                )
                if side == "LONG":
                    stop_loss = entry_price - sl_dist
                    take_profit = entry_price + (sl_dist * rr_ratio)
                else:
                    stop_loss = entry_price + sl_dist
                    take_profit = entry_price - (sl_dist * rr_ratio)
            elif spec.exit.stop and spec.exit.stop.type == "swing_extreme":
                lb = spec.exit.stop.lookback_bars
                recent_slice = candles[-lb:] if len(candles) >= lb else candles
                buf = Decimal(spec.exit.stop.buffer_ticks) * (
                    Decimal("0.01") if symbol == "XAUUSD" else Decimal("0.0001")
                )
                if side == "LONG":
                    lowest_wick = Decimal(str(min(c.low for c in recent_slice)))
                    stop_loss = lowest_wick - buf
                    sl_dist = max(entry_price - stop_loss, Decimal("0.01"))
                else:
                    highest_wick = Decimal(str(max(c.high for c in recent_slice)))
                    stop_loss = highest_wick + buf
                    sl_dist = max(stop_loss - entry_price, Decimal("0.01"))
                take_profit = (
                    entry_price + (sl_dist * rr_ratio)
                    if side == "LONG"
                    else entry_price - (sl_dist * rr_ratio)
                )
            else:
                atr_val = None
                if spec.exit.stop and spec.exit.stop.atr_id:
                    atr_series = feature_cache.get(spec.exit.stop.atr_id)
                    if (
                        atr_series
                        and last_idx < len(atr_series)
                        and atr_series[last_idx] is not None
                    ):
                        atr_val = Decimal(str(atr_series[last_idx]))

                if atr_val is None:
                    high_val = Decimal(str(last_candle.high))
                    low_val = Decimal(str(last_candle.low))
                    atr_val = max(high_val - low_val, entry_price * Decimal("0.005"))

                k = Decimal("1.5")
                if spec.exit.stop and hasattr(spec.exit.stop, "k"):
                    try:
                        k = Decimal(str(spec.exit.stop.k))
                    except Exception:
                        k = Decimal("1.5")

                sl_dist = k * atr_val

                if side == "LONG":
                    stop_loss = entry_price - sl_dist
                    take_profit = entry_price + (sl_dist * rr_ratio)
                else:
                    stop_loss = entry_price + sl_dist
                    take_profit = entry_price - (sl_dist * rr_ratio)

            if symbol == "XAUUSD":
                stop_loss = stop_loss.quantize(Decimal("0.01"))
                take_profit = take_profit.quantize(Decimal("0.01"))

            # Sizing calculation with Phase 8 Dynamic Risk Parity
            qty = Decimal("0.01")
            if account_balance is not None and account_balance > Decimal("0"):
                vol_scale = Decimal("1.0")
                if self.risk_parity_engine is not None and len(candles) >= 10:
                    closes = [Decimal(str(c.close)) for c in candles]
                    realized_vol = self.risk_parity_engine.estimate_annualized_vol(
                        closes, timeframe_minutes=req_tf_minutes
                    )
                    vol_scale = self.risk_parity_engine.get_volatility_scale(
                        symbol=symbol, realized_vol_pct=realized_vol
                    )
                regime_scale = self.regime_selector.position_size_multiplier(spec, candles)
                vol_scale *= regime_scale

                qty = calculate_risk_position_size(
                    symbol=symbol,
                    account_balance=account_balance,
                    entry_price=entry_price,
                    stop_loss=stop_loss,
                    risk_pct=effective_risk,
                    max_notional_pct=max_notional_pct,
                    volatility_scale=vol_scale,
                    allow_minimum_lot_floor=regime_scale >= Decimal("1"),
                ).quantity

            rule = json.dumps(
                {
                    "condition": spec.entry.condition.to_dict(),
                    "filters": [condition.to_dict() for condition in spec.entry.filters],
                },
                sort_keys=True,
                separators=(",", ":"),
            )
            reason = (
                f"Closed-bar signal at {bar_time}: {strat_key} {symbol} {side}; "
                f"entry rule evaluated true: {rule}"
            )
            setup = EvaluatedSetup(
                strategy_name=strat_key,
                symbol=symbol,
                side=side,
                entry_price=entry_price,
                stop_loss=stop_loss,
                take_profit=take_profit,
                risk_reward_ratio=rr_ratio,
                reason=reason,
                bar_time=bar_time,
                quantity=qty,
            )

            validated_setups.append(setup)
            self._emitted_signals.add(sig_key)
            logger.info(
                "Emitted Spec EvaluatedSetup: %s %s %s @ $%s (SL=$%s, TP=$%s, Qty=%s)",
                strat_key,
                symbol,
                side,
                entry_price,
                stop_loss,
                take_profit,
                qty,
            )

        return validated_setups
