"""Pre-audited, immutable signal and strategy templates (Phase 5, ADR-11)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

from quantara.strategies.errors import StrategySpecError
from quantara.strategies.spec import (
    ConditionSpec,
    EntryRuleSpec,
    ExecutionSpec,
    ExitRuleSpec,
    FeatureInputSpec,
    RiskAndSizingSpec,
    StopLossSpec,
    StrategySpec,
    TrailingStopSpec,
    UniverseSpec,
)

__all__ = [
    "BUILTIN_TEMPLATES",
    "build_asian_range_fade_spec",
    "build_bollinger_reentry_spec",
    "build_carry_regime_spec",
    "build_donchian_breakout_spec",
    "build_dual_thrust_spec",
    "build_ema_cross_spec",
    "build_ict_2022_spec",
    "build_ict_order_block_spec",
    "build_ict_silver_bullet_spec",
    "build_london_orb_spec",
    "build_mtf_bollinger_rsi_spec",
    "build_mtf_consensus_spec",
    "build_mtf_trend_spec",
    "build_rsi_reversion_spec",
    "build_sweep_break_spec",
]

BUILTIN_TEMPLATES: frozenset[str] = frozenset(
    {
        "signal.asian_range_fade@1",
        "signal.bollinger_reentry@1",
        "signal.carry_regime@1",
        "signal.donchian_breakout@1",
        "signal.dual_thrust@1",
        "signal.ema_cross@1",
        "signal.ict_2022@1",
        "signal.ict_order_block@1",
        "signal.ict_silver_bullet@1",
        "signal.london_orb@1",
        "signal.mtf_bollinger_rsi@1",
        "signal.mtf_consensus@1",
        "signal.mtf_trend@1",
        "signal.rsi_reversion@1",
        "signal.sweep_break@1",
    }
)


def build_ema_cross_spec(
    strategy_key: str,
    hypothesis_id: UUID,
    hypothesis_lineage_id: UUID,
    instruments: tuple[str, ...] = ("BTC/USD",),
    timeframes: tuple[str, ...] = ("H1",),
    fast_period: int = 20,
    slow_period: int = 50,
    atr_period: int = 14,
    stop_atr_k: Decimal = Decimal("2.0"),
    trail_atr_k: Decimal | None = Decimal("3.0"),
    risk_fraction: Decimal = Decimal("0.01"),
    max_volume_participation_pct: Decimal = Decimal("0.02"),
) -> StrategySpec:
    """Build canonical StrategySpec for EMA crossover trend following."""
    if fast_period >= slow_period:
        raise StrategySpecError("fast_period must be strictly less than slow_period")

    inputs = (
        FeatureInputSpec(
            id="ema_fast",
            feature="ema@1.0.0",
            series="close",
            params={"period": str(fast_period)},
        ),
        FeatureInputSpec(
            id="ema_slow",
            feature="ema@1.0.0",
            series="close",
            params={"period": str(slow_period)},
        ),
        FeatureInputSpec(
            id="atr_val",
            feature="atr@1.0.0",
            series="ohlcv",
            params={"period": str(atr_period)},
        ),
    )

    entry = EntryRuleSpec(
        condition=ConditionSpec(op="cross_above", a="ema_fast", b="ema_slow", lag=0)
    )

    trailing_stop = (
        TrailingStopSpec(type="atr_trail", k=trail_atr_k, atr_id="atr_val")
        if trail_atr_k is not None
        else None
    )

    exit_rule = ExitRuleSpec(
        signal=ConditionSpec(op="cross_below", a="ema_fast", b="ema_slow", lag=0),
        stop=StopLossSpec(type="atr_multiple", k=stop_atr_k, atr_id="atr_val"),
        trailing_stop=trailing_stop,
        time_stop_bars=120,
    )

    parameters: dict[str, Any] = {
        "fast_period": str(fast_period),
        "slow_period": str(slow_period),
        "atr_period": str(atr_period),
        "stop_atr_k": str(stop_atr_k),
    }
    if trail_atr_k is not None:
        parameters["trail_atr_k"] = str(trail_atr_k)

    return StrategySpec(
        schema_version="strategy-spec/1",
        strategy_key=strategy_key,
        hypothesis_id=hypothesis_id,
        hypothesis_lineage_id=hypothesis_lineage_id,
        universe=UniverseSpec(
            instruments=instruments,
            timeframes=timeframes,
            allowed_sides=("long",),
        ),
        inputs=inputs,
        entry=entry,
        exit=exit_rule,
        execution=ExecutionSpec(template="standard_single_order@1", intrabar_policy="pessimistic"),
        risk_and_sizing=RiskAndSizingSpec(
            sizing_model="fixed_fractional@1",
            risk_fraction=risk_fraction,
            max_volume_participation_pct=max_volume_participation_pct,
        ),
        parameters=parameters,
    )


def build_rsi_reversion_spec(
    strategy_key: str,
    hypothesis_id: UUID,
    hypothesis_lineage_id: UUID,
    instruments: tuple[str, ...] = ("BTC/USD",),
    timeframes: tuple[str, ...] = ("H1",),
    rsi_period: int = 14,
    oversold: Decimal = Decimal("30"),
    overbought: Decimal = Decimal("70"),
    atr_period: int = 14,
    stop_atr_k: Decimal = Decimal("1.5"),
    time_stop_bars: int = 48,
    risk_fraction: Decimal = Decimal("0.01"),
    max_volume_participation_pct: Decimal = Decimal("0.02"),
) -> StrategySpec:
    """Build canonical StrategySpec for RSI mean reversion."""
    if oversold >= overbought:
        raise StrategySpecError("oversold threshold must be strictly less than overbought")

    inputs = (
        FeatureInputSpec(
            id="rsi_val",
            feature="rsi@1.0.0",
            series="close",
            params={"period": str(rsi_period)},
        ),
        FeatureInputSpec(
            id="atr_val",
            feature="atr@1.0.0",
            series="ohlcv",
            params={"period": str(atr_period)},
        ),
    )

    entry = EntryRuleSpec(
        condition=ConditionSpec(op="cross_below", a="rsi_val", b=str(oversold), lag=0)
    )

    exit_rule = ExitRuleSpec(
        signal=ConditionSpec(op="cross_above", a="rsi_val", b=str(overbought), lag=0),
        stop=StopLossSpec(type="atr_multiple", k=stop_atr_k, atr_id="atr_val"),
        trailing_stop=None,
        time_stop_bars=time_stop_bars,
    )

    parameters = {
        "rsi_period": str(rsi_period),
        "oversold": str(oversold),
        "overbought": str(overbought),
        "atr_period": str(atr_period),
        "stop_atr_k": str(stop_atr_k),
        "time_stop_bars": time_stop_bars,
    }

    return StrategySpec(
        schema_version="strategy-spec/1",
        strategy_key=strategy_key,
        hypothesis_id=hypothesis_id,
        hypothesis_lineage_id=hypothesis_lineage_id,
        universe=UniverseSpec(
            instruments=instruments,
            timeframes=timeframes,
            allowed_sides=("long",),
        ),
        inputs=inputs,
        entry=entry,
        exit=exit_rule,
        execution=ExecutionSpec(template="standard_single_order@1", intrabar_policy="pessimistic"),
        risk_and_sizing=RiskAndSizingSpec(
            sizing_model="fixed_fractional@1",
            risk_fraction=risk_fraction,
            max_volume_participation_pct=max_volume_participation_pct,
        ),
        parameters=parameters,
    )


def build_donchian_breakout_spec(
    strategy_key: str,
    hypothesis_id: UUID,
    hypothesis_lineage_id: UUID,
    instruments: tuple[str, ...] = ("BTC/USD", "EUR/USD"),
    timeframes: tuple[str, ...] = ("H4",),
    donchian_period: int = 55,
    trend_fast: int = 50,
    trend_slow: int = 200,
    atr_period: int = 14,
    stop_atr_k: Decimal = Decimal("2.0"),
    trail_atr_k: Decimal | None = Decimal("3.0"),
    risk_fraction: Decimal = Decimal("0.01"),
    max_volume_participation_pct: Decimal = Decimal("0.02"),
) -> StrategySpec:
    """Build canonical StrategySpec for Donchian channel trend breakout."""
    if trend_fast >= trend_slow:
        raise StrategySpecError("trend_fast must be strictly less than trend_slow")

    inputs = (
        FeatureInputSpec(
            id="donchian_val",
            feature="donchian@1.0.0",
            series="ohlcv",
            params={"period": str(donchian_period)},
        ),
        FeatureInputSpec(
            id="ema_trend_fast",
            feature="ema@1.0.0",
            series="close",
            params={"period": str(trend_fast)},
        ),
        FeatureInputSpec(
            id="ema_trend_slow",
            feature="ema@1.0.0",
            series="close",
            params={"period": str(trend_slow)},
        ),
        FeatureInputSpec(
            id="atr_val",
            feature="atr@1.0.0",
            series="ohlcv",
            params={"period": str(atr_period)},
        ),
    )

    entry = EntryRuleSpec(
        condition=ConditionSpec(op="cross_above", a="ema_trend_fast", b="ema_trend_slow", lag=0)
    )

    trailing_stop = (
        TrailingStopSpec(type="atr_trail", k=trail_atr_k, atr_id="atr_val")
        if trail_atr_k is not None
        else None
    )

    exit_rule = ExitRuleSpec(
        signal=ConditionSpec(op="cross_below", a="ema_trend_fast", b="ema_trend_slow", lag=0),
        stop=StopLossSpec(type="atr_multiple", k=stop_atr_k, atr_id="atr_val"),
        trailing_stop=trailing_stop,
        time_stop_bars=120,
    )

    parameters: dict[str, Any] = {
        "donchian_period": str(donchian_period),
        "trend_fast": str(trend_fast),
        "trend_slow": str(trend_slow),
        "atr_period": str(atr_period),
        "stop_atr_k": str(stop_atr_k),
    }
    if trail_atr_k is not None:
        parameters["trail_atr_k"] = str(trail_atr_k)

    return StrategySpec(
        schema_version="strategy-spec/1",
        strategy_key=strategy_key,
        hypothesis_id=hypothesis_id,
        hypothesis_lineage_id=hypothesis_lineage_id,
        universe=UniverseSpec(
            instruments=instruments,
            timeframes=timeframes,
            allowed_sides=("long",),
        ),
        inputs=inputs,
        entry=entry,
        exit=exit_rule,
        execution=ExecutionSpec(template="standard_single_order@1", intrabar_policy="pessimistic"),
        risk_and_sizing=RiskAndSizingSpec(
            sizing_model="fixed_fractional@1",
            risk_fraction=risk_fraction,
            max_volume_participation_pct=max_volume_participation_pct,
        ),
        parameters=parameters,
    )


def build_bollinger_reentry_spec(
    strategy_key: str,
    hypothesis_id: UUID,
    hypothesis_lineage_id: UUID,
    instruments: tuple[str, ...] = ("BTC/USD", "EUR/USD"),
    timeframes: tuple[str, ...] = ("H1",),
    bollinger_period: int = 20,
    bollinger_k: Decimal = Decimal("2.0"),
    atr_period: int = 14,
    stop_atr_k: Decimal = Decimal("1.5"),
    time_stop_bars: int = 24,
    risk_fraction: Decimal = Decimal("0.01"),
    max_volume_participation_pct: Decimal = Decimal("0.02"),
) -> StrategySpec:
    """Build canonical StrategySpec for Bollinger Envelope mean reversion."""
    inputs = (
        FeatureInputSpec(
            id="boll_val",
            feature="bollinger@1.0.0",
            series="close",
            params={"period": str(bollinger_period), "k": str(bollinger_k)},
        ),
        FeatureInputSpec(
            id="atr_val",
            feature="atr@1.0.0",
            series="ohlcv",
            params={"period": str(atr_period)},
        ),
    )

    entry = EntryRuleSpec(condition=ConditionSpec(op="cross_above", a="close", b="boll_val", lag=0))

    exit_rule = ExitRuleSpec(
        signal=ConditionSpec(op="cross_below", a="close", b="boll_val", lag=0),
        stop=StopLossSpec(type="atr_multiple", k=stop_atr_k, atr_id="atr_val"),
        trailing_stop=None,
        time_stop_bars=time_stop_bars,
    )

    parameters = {
        "bollinger_period": str(bollinger_period),
        "bollinger_k": str(bollinger_k),
        "atr_period": str(atr_period),
        "stop_atr_k": str(stop_atr_k),
        "time_stop_bars": time_stop_bars,
    }

    return StrategySpec(
        schema_version="strategy-spec/1",
        strategy_key=strategy_key,
        hypothesis_id=hypothesis_id,
        hypothesis_lineage_id=hypothesis_lineage_id,
        universe=UniverseSpec(
            instruments=instruments,
            timeframes=timeframes,
            allowed_sides=("long",),
        ),
        inputs=inputs,
        entry=entry,
        exit=exit_rule,
        execution=ExecutionSpec(template="standard_single_order@1", intrabar_policy="pessimistic"),
        risk_and_sizing=RiskAndSizingSpec(
            sizing_model="fixed_fractional@1",
            risk_fraction=risk_fraction,
            max_volume_participation_pct=max_volume_participation_pct,
        ),
        parameters=parameters,
    )


def build_ict_2022_spec(
    strategy_key: str,
    hypothesis_id: UUID,
    hypothesis_lineage_id: UUID,
    instruments: tuple[str, ...] = ("EUR/USD",),
    timeframes: tuple[str, ...] = ("M15",),
    sweep_lookback: int = 20,
    min_gap_pts: Decimal = Decimal("0"),
    atr_period: int = 14,
    stop_atr_k: Decimal = Decimal("2.0"),
    trail_atr_k: Decimal | None = None,
    trend_ema_period: int | None = None,
    use_kill_zone: bool = False,
    target_opposing_swing: bool = False,
    time_stop_bars: int = 48,
    risk_fraction: Decimal = Decimal("0.02"),
    max_volume_participation_pct: Decimal = Decimal("0.02"),
) -> StrategySpec:
    """Build canonical StrategySpec for ICT 2022 Model (Liquidity Sweep + FVG)."""
    input_list = [
        FeatureInputSpec(
            id="fvg_val",
            feature="fvg@1.0.0",
            series="ohlcv",
            params={"min_gap_pts": str(min_gap_pts)},
        ),
        FeatureInputSpec(
            id="sweep_val",
            feature="liquidity_sweep@1.0.0",
            series="ohlcv",
            params={"lookback": str(sweep_lookback)},
        ),
        FeatureInputSpec(
            id="atr_val",
            feature="atr@1.0.0",
            series="ohlcv",
            params={"period": str(atr_period)},
        ),
    ]

    filters_list = [
        ConditionSpec(op="eq", a="sweep_val.sweep_low", b="1", lag=0),
    ]

    if use_kill_zone:
        input_list.append(
            FeatureInputSpec(
                id="kz_val",
                feature="kill_zone@1.0.0",
                series="timestamps",
                params={"session": "all"},
            )
        )
        filters_list.append(ConditionSpec(op="eq", a="kz_val.is_kill_zone", b="1", lag=0))

    if trend_ema_period is not None:
        input_list.append(
            FeatureInputSpec(
                id="ema_trend",
                feature="ema@1.0.0",
                series="close",
                params={"period": str(trend_ema_period)},
            )
        )
        filters_list.append(ConditionSpec(op="gt", a="close", b="ema_trend", lag=0))

    entry = EntryRuleSpec(
        condition=ConditionSpec(op="eq", a="fvg_val.is_fvg", b="1", lag=0),
        filters=tuple(filters_list),
    )

    trailing_stop = (
        TrailingStopSpec(type="atr_trail", k=trail_atr_k, atr_id="atr_val")
        if trail_atr_k is not None
        else None
    )

    ict_2022_exit = (
        ConditionSpec(op="gte", a="close", b="sweep_val.swing_high", lag=0)
        if target_opposing_swing
        else ConditionSpec(op="eq", a="fvg_val.is_fvg", b="-1", lag=0)
    )

    exit_rule = ExitRuleSpec(
        signal=ict_2022_exit,
        stop=StopLossSpec(type="atr_multiple", k=stop_atr_k, atr_id="atr_val"),
        trailing_stop=trailing_stop,
        time_stop_bars=time_stop_bars,
    )

    parameters: dict[str, Any] = {
        "sweep_lookback": str(sweep_lookback),
        "min_gap_pts": str(min_gap_pts),
        "atr_period": str(atr_period),
        "stop_atr_k": str(stop_atr_k),
        "time_stop_bars": time_stop_bars,
    }
    if trail_atr_k is not None:
        parameters["trail_atr_k"] = str(trail_atr_k)
    if trend_ema_period is not None:
        parameters["trend_ema_period"] = str(trend_ema_period)
    if use_kill_zone:
        parameters["use_kill_zone"] = "True"
    if target_opposing_swing:
        parameters["target_opposing_swing"] = "True"

    return StrategySpec(
        schema_version="strategy-spec/1",
        strategy_key=strategy_key,
        hypothesis_id=hypothesis_id,
        hypothesis_lineage_id=hypothesis_lineage_id,
        universe=UniverseSpec(
            instruments=instruments,
            timeframes=timeframes,
            allowed_sides=("long",),
        ),
        inputs=tuple(input_list),
        entry=entry,
        exit=exit_rule,
        execution=ExecutionSpec(template="standard_single_order@1", intrabar_policy="pessimistic"),
        risk_and_sizing=RiskAndSizingSpec(
            sizing_model="fixed_fractional@1",
            risk_fraction=risk_fraction,
            max_volume_participation_pct=max_volume_participation_pct,
        ),
        parameters=parameters,
    )


def build_ict_silver_bullet_spec(
    strategy_key: str,
    hypothesis_id: UUID,
    hypothesis_lineage_id: UUID,
    instruments: tuple[str, ...] = ("EUR/USD",),
    timeframes: tuple[str, ...] = ("M15",),
    min_gap_pts: Decimal = Decimal("0"),
    atr_period: int = 14,
    stop_atr_k: Decimal = Decimal("1.5"),
    trail_atr_k: Decimal | None = None,
    trend_ema_period: int | None = None,
    use_kill_zone: bool = False,
    target_opposing_swing: bool = False,
    time_stop_bars: int = 24,
    risk_fraction: Decimal = Decimal("0.02"),
    max_volume_participation_pct: Decimal = Decimal("0.02"),
) -> StrategySpec:
    """Build canonical StrategySpec for ICT Silver Bullet (Direct FVG Imbalance Retest)."""
    input_list = [
        FeatureInputSpec(
            id="fvg_val",
            feature="fvg@1.0.0",
            series="ohlcv",
            params={"min_gap_pts": str(min_gap_pts)},
        ),
        FeatureInputSpec(
            id="atr_val",
            feature="atr@1.0.0",
            series="ohlcv",
            params={"period": str(atr_period)},
        ),
    ]

    filters_list = []
    if use_kill_zone:
        input_list.append(
            FeatureInputSpec(
                id="kz_val",
                feature="kill_zone@1.0.0",
                series="timestamps",
                params={"session": "silver_bullet"},
            )
        )
        filters_list.append(ConditionSpec(op="eq", a="kz_val.is_kill_zone", b="1", lag=0))

    if trend_ema_period is not None:
        input_list.append(
            FeatureInputSpec(
                id="ema_trend",
                feature="ema@1.0.0",
                series="close",
                params={"period": str(trend_ema_period)},
            )
        )
        filters_list.append(ConditionSpec(op="gt", a="close", b="ema_trend", lag=0))

    entry = EntryRuleSpec(
        condition=ConditionSpec(op="eq", a="fvg_val.is_fvg", b="1", lag=0),
        filters=tuple(filters_list),
    )

    trailing_stop = (
        TrailingStopSpec(type="atr_trail", k=trail_atr_k, atr_id="atr_val")
        if trail_atr_k is not None
        else None
    )

    if target_opposing_swing:
        input_list.append(
            FeatureInputSpec(
                id="sweep_val",
                feature="liquidity_sweep@1.0.0",
                series="ohlcv",
                params={"lookback": "20", "hold_bars": "20"},
            )
        )

    sb_exit = (
        ConditionSpec(op="gte", a="close", b="sweep_val.swing_high", lag=0)
        if target_opposing_swing
        else ConditionSpec(op="eq", a="fvg_val.is_fvg", b="-1", lag=0)
    )

    exit_rule = ExitRuleSpec(
        signal=sb_exit,
        stop=StopLossSpec(type="atr_multiple", k=stop_atr_k, atr_id="atr_val"),
        trailing_stop=trailing_stop,
        time_stop_bars=time_stop_bars,
    )

    parameters: dict[str, Any] = {
        "min_gap_pts": str(min_gap_pts),
        "atr_period": str(atr_period),
        "stop_atr_k": str(stop_atr_k),
        "time_stop_bars": time_stop_bars,
    }
    if trail_atr_k is not None:
        parameters["trail_atr_k"] = str(trail_atr_k)
    if trend_ema_period is not None:
        parameters["trend_ema_period"] = str(trend_ema_period)
    if use_kill_zone:
        parameters["use_kill_zone"] = "True"
    if target_opposing_swing:
        parameters["target_opposing_swing"] = "True"

    return StrategySpec(
        schema_version="strategy-spec/1",
        strategy_key=strategy_key,
        hypothesis_id=hypothesis_id,
        hypothesis_lineage_id=hypothesis_lineage_id,
        universe=UniverseSpec(
            instruments=instruments,
            timeframes=timeframes,
            allowed_sides=("long",),
        ),
        inputs=tuple(input_list),
        entry=entry,
        exit=exit_rule,
        execution=ExecutionSpec(template="standard_single_order@1", intrabar_policy="pessimistic"),
        risk_and_sizing=RiskAndSizingSpec(
            sizing_model="fixed_fractional@1",
            risk_fraction=risk_fraction,
            max_volume_participation_pct=max_volume_participation_pct,
        ),
        parameters=parameters,
    )


def build_ict_order_block_spec(
    strategy_key: str,
    hypothesis_id: UUID,
    hypothesis_lineage_id: UUID,
    instruments: tuple[str, ...] = ("EUR/USD",),
    timeframes: tuple[str, ...] = ("M15",),
    displacement_mult: Decimal = Decimal("1.5"),
    hold_bars: int = 10,
    atr_period: int = 14,
    stop_atr_k: Decimal = Decimal("1.5"),
    trail_atr_k: Decimal | None = None,
    trend_ema_period: int | None = None,
    use_kill_zone: bool = False,
    target_opposing_swing: bool = False,
    time_stop_bars: int = 48,
    risk_fraction: Decimal = Decimal("0.02"),
    max_volume_participation_pct: Decimal = Decimal("0.02"),
) -> StrategySpec:
    """Build canonical StrategySpec for ICT Order Block (OB) momentum displacement."""
    input_list = [
        FeatureInputSpec(
            id="ob_val",
            feature="order_block@1.0.0",
            series="ohlcv",
            params={
                "displacement_mult": str(displacement_mult),
                "hold_bars": str(hold_bars),
            },
        ),
        FeatureInputSpec(
            id="atr_val",
            feature="atr@1.0.0",
            series="ohlcv",
            params={"period": str(atr_period)},
        ),
    ]

    filters_list = []
    if use_kill_zone:
        input_list.append(
            FeatureInputSpec(
                id="kz_val",
                feature="kill_zone@1.0.0",
                series="timestamps",
                params={"session": "all"},
            )
        )
        filters_list.append(ConditionSpec(op="eq", a="kz_val.is_kill_zone", b="1", lag=0))

    if trend_ema_period is not None:
        input_list.append(
            FeatureInputSpec(
                id="ema_trend",
                feature="ema@1.0.0",
                series="close",
                params={"period": str(trend_ema_period)},
            )
        )
        filters_list.append(ConditionSpec(op="gt", a="close", b="ema_trend", lag=0))

    entry = EntryRuleSpec(
        condition=ConditionSpec(op="eq", a="ob_val.is_ob", b="1", lag=0),
        filters=tuple(filters_list),
    )

    trailing_stop = (
        TrailingStopSpec(type="atr_trail", k=trail_atr_k, atr_id="atr_val")
        if trail_atr_k is not None
        else None
    )

    if target_opposing_swing:
        input_list.append(
            FeatureInputSpec(
                id="sweep_val",
                feature="liquidity_sweep@1.0.0",
                series="ohlcv",
                params={"lookback": "20", "hold_bars": "20"},
            )
        )

    ob_exit = (
        ConditionSpec(op="gte", a="close", b="sweep_val.swing_high", lag=0)
        if target_opposing_swing
        else ConditionSpec(op="eq", a="ob_val.is_ob", b="-1", lag=0)
    )

    exit_rule = ExitRuleSpec(
        signal=ob_exit,
        stop=StopLossSpec(type="atr_multiple", k=stop_atr_k, atr_id="atr_val"),
        trailing_stop=trailing_stop,
        time_stop_bars=time_stop_bars,
    )

    parameters: dict[str, Any] = {
        "displacement_mult": str(displacement_mult),
        "hold_bars": str(hold_bars),
        "atr_period": str(atr_period),
        "stop_atr_k": str(stop_atr_k),
        "time_stop_bars": time_stop_bars,
    }
    if trail_atr_k is not None:
        parameters["trail_atr_k"] = str(trail_atr_k)
    if trend_ema_period is not None:
        parameters["trend_ema_period"] = str(trend_ema_period)
    if use_kill_zone:
        parameters["use_kill_zone"] = "True"
    if target_opposing_swing:
        parameters["target_opposing_swing"] = "True"

    return StrategySpec(
        schema_version="strategy-spec/1",
        strategy_key=strategy_key,
        hypothesis_id=hypothesis_id,
        hypothesis_lineage_id=hypothesis_lineage_id,
        universe=UniverseSpec(
            instruments=instruments,
            timeframes=timeframes,
            allowed_sides=("long",),
        ),
        inputs=tuple(input_list),
        entry=entry,
        exit=exit_rule,
        execution=ExecutionSpec(template="standard_single_order@1", intrabar_policy="pessimistic"),
        risk_and_sizing=RiskAndSizingSpec(
            sizing_model="fixed_fractional@1",
            risk_fraction=risk_fraction,
            max_volume_participation_pct=max_volume_participation_pct,
        ),
        parameters=parameters,
    )


def build_mtf_trend_spec(
    strategy_key: str,
    hypothesis_id: UUID,
    hypothesis_lineage_id: UUID,
    instruments: tuple[str, ...] = ("BTC/USD",),
    timeframes: tuple[str, ...] = ("M5",),
    fast_period: int = 10,
    slow_period: int = 30,
    multiplier: int = 12,
    sweep_lookback: int = 20,
    sweep_hold_bars: int = 5,
    atr_period: int = 14,
    stop_atr_k: Decimal = Decimal("2.0"),
    trail_atr_k: Decimal | None = Decimal("3.0"),
    risk_fraction: Decimal = Decimal("0.01"),
    max_volume_participation_pct: Decimal = Decimal("0.02"),
) -> StrategySpec:
    """Build canonical StrategySpec for Multi-Timeframe Trend Continuation on BTC/Metals."""
    if fast_period >= slow_period:
        raise StrategySpecError("fast_period must be strictly less than slow_period")

    inputs = (
        FeatureInputSpec(
            id="mtf_bias_val",
            feature="mtf_bias@1.0.0",
            series="close",
            params={
                "fast_period": str(fast_period),
                "slow_period": str(slow_period),
                "multiplier": str(multiplier),
            },
        ),
        FeatureInputSpec(
            id="sweep",
            feature="liquidity_sweep@1.0.0",
            series="ohlcv",
            params={"lookback": str(sweep_lookback), "hold_bars": str(sweep_hold_bars)},
        ),
        FeatureInputSpec(
            id="atr_val",
            feature="atr@1.0.0",
            series="ohlcv",
            params={"period": str(atr_period)},
        ),
    )

    entry = EntryRuleSpec(condition=ConditionSpec(op="eq", a="mtf_bias_val", b="1", lag=0))

    trailing_stop = (
        TrailingStopSpec(type="atr_trail", k=trail_atr_k, atr_id="atr_val")
        if trail_atr_k is not None
        else None
    )

    exit_rule = ExitRuleSpec(
        signal=ConditionSpec(op="eq", a="mtf_bias_val", b="-1", lag=0),
        stop=StopLossSpec(type="atr_multiple", k=stop_atr_k, atr_id="atr_val"),
        trailing_stop=trailing_stop,
        time_stop_bars=120,
    )

    parameters: dict[str, Any] = {
        "fast_period": str(fast_period),
        "slow_period": str(slow_period),
        "multiplier": str(multiplier),
        "sweep_lookback": str(sweep_lookback),
        "sweep_hold_bars": str(sweep_hold_bars),
        "atr_period": str(atr_period),
        "stop_atr_k": str(stop_atr_k),
    }
    if trail_atr_k is not None:
        parameters["trail_atr_k"] = str(trail_atr_k)

    return StrategySpec(
        schema_version="strategy-spec/1",
        strategy_key=strategy_key,
        hypothesis_id=hypothesis_id,
        hypothesis_lineage_id=hypothesis_lineage_id,
        universe=UniverseSpec(
            instruments=instruments,
            timeframes=timeframes,
            allowed_sides=("long",),
        ),
        inputs=inputs,
        entry=entry,
        exit=exit_rule,
        execution=ExecutionSpec(template="standard_single_order@1", intrabar_policy="pessimistic"),
        risk_and_sizing=RiskAndSizingSpec(
            sizing_model="fixed_fractional@1",
            risk_fraction=risk_fraction,
            max_volume_participation_pct=max_volume_participation_pct,
        ),
        parameters=parameters,
    )


def build_carry_regime_spec(
    strategy_key: str,
    hypothesis_id: UUID,
    hypothesis_lineage_id: UUID,
    instruments: tuple[str, ...] = ("USD/JPY",),
    timeframes: tuple[str, ...] = ("M15",),
    short_vol_period: int = 14,
    long_vol_period: int = 60,
    max_skew_entry: Decimal = Decimal("1.2"),
    crash_exit_skew: Decimal = Decimal("1.8"),
    atr_period: int = 14,
    stop_atr_k: Decimal = Decimal("2.0"),
    risk_fraction: Decimal = Decimal("0.01"),
    max_volume_participation_pct: Decimal = Decimal("0.02"),
) -> StrategySpec:
    """Build canonical StrategySpec for Carry Volatility Skew Regime on FX pairs."""
    if short_vol_period >= long_vol_period:
        raise StrategySpecError("short_vol_period must be strictly less than long_vol_period")

    inputs = (
        FeatureInputSpec(
            id="carry_skew",
            feature="carry_vol_skew@1.0.0",
            series="close",
            params={
                "short_period": str(short_vol_period),
                "long_period": str(long_vol_period),
            },
        ),
        FeatureInputSpec(
            id="atr_val",
            feature="atr@1.0.0",
            series="ohlcv",
            params={"period": str(atr_period)},
        ),
    )

    entry = EntryRuleSpec(
        condition=ConditionSpec(op="lte", a="carry_skew", b=str(max_skew_entry), lag=0)
    )

    exit_rule = ExitRuleSpec(
        signal=ConditionSpec(op="gte", a="carry_skew", b=str(crash_exit_skew), lag=0),
        stop=StopLossSpec(type="atr_multiple", k=stop_atr_k, atr_id="atr_val"),
        time_stop_bars=96,
    )

    parameters: dict[str, Any] = {
        "short_vol_period": str(short_vol_period),
        "long_vol_period": str(long_vol_period),
        "max_skew_entry": str(max_skew_entry),
        "crash_exit_skew": str(crash_exit_skew),
        "atr_period": str(atr_period),
        "stop_atr_k": str(stop_atr_k),
    }

    return StrategySpec(
        schema_version="strategy-spec/1",
        strategy_key=strategy_key,
        hypothesis_id=hypothesis_id,
        hypothesis_lineage_id=hypothesis_lineage_id,
        universe=UniverseSpec(
            instruments=instruments,
            timeframes=timeframes,
            allowed_sides=("long",),
        ),
        inputs=inputs,
        entry=entry,
        exit=exit_rule,
        execution=ExecutionSpec(template="standard_single_order@1", intrabar_policy="pessimistic"),
        risk_and_sizing=RiskAndSizingSpec(
            sizing_model="fixed_fractional@1",
            risk_fraction=risk_fraction,
            max_volume_participation_pct=max_volume_participation_pct,
        ),
        parameters=parameters,
    )


def build_london_orb_spec(
    strategy_key: str,
    hypothesis_id: UUID,
    hypothesis_lineage_id: UUID,
    instruments: tuple[str, ...] = ("GBP/USD", "EUR/USD"),
    timeframes: tuple[str, ...] = ("M15",),
    sweep_lookback: int = 16,
    sweep_hold_bars: int = 4,
    atr_period: int = 14,
    stop_atr_k: Decimal = Decimal("1.5"),
    trail_atr_k: Decimal | None = Decimal("2.5"),
    time_stop_bars: int = 16,
    risk_fraction: Decimal = Decimal("0.01"),
    max_volume_participation_pct: Decimal = Decimal("0.02"),
) -> StrategySpec:
    """Build canonical StrategySpec for London Opening Range Breakout (ORB).

    Ported from QuantConnect LEAN London ORB model for Vantage MT5 London cash open
    (07:00-10:00 UTC).
    """
    inputs = (
        FeatureInputSpec(
            id="kz_val",
            feature="kill_zone@1.0.0",
            series="timestamps",
            params={"session": "london"},
        ),
        FeatureInputSpec(
            id="sweep_val",
            feature="liquidity_sweep@1.0.0",
            series="ohlcv",
            params={"lookback": str(sweep_lookback), "hold_bars": str(sweep_hold_bars)},
        ),
        FeatureInputSpec(
            id="atr_val",
            feature="atr@1.0.0",
            series="ohlcv",
            params={"period": str(atr_period)},
        ),
    )

    entry = EntryRuleSpec(
        condition=ConditionSpec(op="eq", a="sweep_val.sweep_low", b="1", lag=0),
        filters=(ConditionSpec(op="eq", a="kz_val.is_kill_zone", b="1", lag=0),),
    )

    trailing_stop = (
        TrailingStopSpec(type="atr_trail", k=trail_atr_k, atr_id="atr_val")
        if trail_atr_k is not None
        else None
    )

    exit_rule = ExitRuleSpec(
        signal=ConditionSpec(op="eq", a="sweep_val.sweep_high", b="1", lag=0),
        stop=StopLossSpec(type="atr_multiple", k=stop_atr_k, atr_id="atr_val"),
        trailing_stop=trailing_stop,
        time_stop_bars=time_stop_bars,
    )

    parameters: dict[str, Any] = {
        "sweep_lookback": str(sweep_lookback),
        "sweep_hold_bars": str(sweep_hold_bars),
        "atr_period": str(atr_period),
        "stop_atr_k": str(stop_atr_k),
        "time_stop_bars": time_stop_bars,
    }
    if trail_atr_k is not None:
        parameters["trail_atr_k"] = str(trail_atr_k)

    return StrategySpec(
        schema_version="strategy-spec/1",
        strategy_key=strategy_key,
        hypothesis_id=hypothesis_id,
        hypothesis_lineage_id=hypothesis_lineage_id,
        universe=UniverseSpec(
            instruments=instruments,
            timeframes=timeframes,
            allowed_sides=("long",),
        ),
        inputs=inputs,
        entry=entry,
        exit=exit_rule,
        execution=ExecutionSpec(template="standard_single_order@1", intrabar_policy="pessimistic"),
        risk_and_sizing=RiskAndSizingSpec(
            sizing_model="fixed_fractional@1",
            risk_fraction=risk_fraction,
            max_volume_participation_pct=max_volume_participation_pct,
        ),
        parameters=parameters,
    )


def build_mtf_bollinger_rsi_spec(
    strategy_key: str,
    hypothesis_id: UUID,
    hypothesis_lineage_id: UUID,
    instruments: tuple[str, ...] = ("EUR/USD", "GBP/USD"),
    timeframes: tuple[str, ...] = ("M15",),
    bias_fast: int = 20,
    bias_slow: int = 50,
    bias_multiplier: int = 4,
    bollinger_period: int = 20,
    bollinger_k: Decimal = Decimal("2.0"),
    rsi_period: int = 14,
    rsi_oversold: int = 28,
    rsi_overbought: int = 70,
    atr_period: int = 14,
    stop_atr_k: Decimal = Decimal("2.0"),
    trail_atr_k: Decimal | None = Decimal("2.5"),
    time_stop_bars: int = 48,
    risk_fraction: Decimal = Decimal("0.01"),
    max_volume_participation_pct: Decimal = Decimal("0.02"),
) -> StrategySpec:
    """Build canonical StrategySpec for MTF Bollinger-RSI Mean Reversion.

    Ported from Freqtrade BbandRsi with MTF trend filtering (H1 trend anchor on M15).
    """
    if bias_fast >= bias_slow:
        raise StrategySpecError("bias_fast must be strictly less than bias_slow")

    inputs = (
        FeatureInputSpec(
            id="mtf_bias_val",
            feature="mtf_bias@1.0.0",
            series="close",
            params={
                "fast_period": str(bias_fast),
                "slow_period": str(bias_slow),
                "multiplier": str(bias_multiplier),
            },
        ),
        FeatureInputSpec(
            id="boll_val",
            feature="bollinger@1.0.0",
            series="close",
            params={"period": str(bollinger_period), "k": str(bollinger_k)},
        ),
        FeatureInputSpec(
            id="rsi_val",
            feature="rsi@1.0.0",
            series="close",
            params={"period": str(rsi_period)},
        ),
        FeatureInputSpec(
            id="atr_val",
            feature="atr@1.0.0",
            series="ohlcv",
            params={"period": str(atr_period)},
        ),
    )

    entry = EntryRuleSpec(
        condition=ConditionSpec(op="cross_below", a="rsi_val", b=str(rsi_oversold), lag=0),
        filters=(ConditionSpec(op="eq", a="mtf_bias_val", b="1", lag=0),),
    )

    trailing_stop = (
        TrailingStopSpec(type="atr_trail", k=trail_atr_k, atr_id="atr_val")
        if trail_atr_k is not None
        else None
    )

    exit_rule = ExitRuleSpec(
        signal=ConditionSpec(op="cross_above", a="close", b="boll_val.middle", lag=0),
        stop=StopLossSpec(type="atr_multiple", k=stop_atr_k, atr_id="atr_val"),
        trailing_stop=trailing_stop,
        time_stop_bars=time_stop_bars,
    )

    parameters: dict[str, Any] = {
        "bias_fast": str(bias_fast),
        "bias_slow": str(bias_slow),
        "bias_multiplier": str(bias_multiplier),
        "bollinger_period": str(bollinger_period),
        "bollinger_k": str(bollinger_k),
        "rsi_period": str(rsi_period),
        "rsi_oversold": str(rsi_oversold),
        "rsi_overbought": str(rsi_overbought),
        "atr_period": str(atr_period),
        "stop_atr_k": str(stop_atr_k),
        "time_stop_bars": time_stop_bars,
    }
    if trail_atr_k is not None:
        parameters["trail_atr_k"] = str(trail_atr_k)

    return StrategySpec(
        schema_version="strategy-spec/1",
        strategy_key=strategy_key,
        hypothesis_id=hypothesis_id,
        hypothesis_lineage_id=hypothesis_lineage_id,
        universe=UniverseSpec(
            instruments=instruments,
            timeframes=timeframes,
            allowed_sides=("long",),
        ),
        inputs=inputs,
        entry=entry,
        exit=exit_rule,
        execution=ExecutionSpec(template="standard_single_order@1", intrabar_policy="pessimistic"),
        risk_and_sizing=RiskAndSizingSpec(
            sizing_model="fixed_fractional@1",
            risk_fraction=risk_fraction,
            max_volume_participation_pct=max_volume_participation_pct,
        ),
        parameters=parameters,
    )


def build_dual_thrust_spec(
    strategy_key: str,
    hypothesis_id: UUID,
    hypothesis_lineage_id: UUID,
    instruments: tuple[str, ...] = ("XAU/USD", "EUR/USD"),
    timeframes: tuple[str, ...] = ("M15",),
    lookback: int = 20,
    k1: Decimal = Decimal("0.5"),
    k2: Decimal = Decimal("0.5"),
    atr_period: int = 14,
    stop_atr_k: Decimal = Decimal("2.0"),
    trail_atr_k: Decimal | None = Decimal("2.5"),
    time_stop_bars: int = 32,
    risk_fraction: Decimal = Decimal("0.01"),
    max_volume_participation_pct: Decimal = Decimal("0.02"),
) -> StrategySpec:
    """Build canonical StrategySpec for Michael Chalek's Dual Thrust Breakout.

    Ported from QuantConnect LEAN Dual Thrust model for Vantage MT5 Gold and FX.
    """
    inputs = (
        FeatureInputSpec(
            id="dt_val",
            feature="dual_thrust@1.0.0",
            series="ohlcv",
            params={
                "lookback": str(lookback),
                "k1": str(k1),
                "k2": str(k2),
            },
        ),
        FeatureInputSpec(
            id="atr_val",
            feature="atr@1.0.0",
            series="ohlcv",
            params={"period": str(atr_period)},
        ),
    )

    entry = EntryRuleSpec(
        condition=ConditionSpec(op="gt", a="close", b="dt_val.upper_trigger", lag=0),
    )

    trailing_stop = (
        TrailingStopSpec(type="atr_trail", k=trail_atr_k, atr_id="atr_val")
        if trail_atr_k is not None
        else None
    )

    exit_rule = ExitRuleSpec(
        signal=ConditionSpec(op="lt", a="close", b="dt_val.lower_trigger", lag=0),
        stop=StopLossSpec(type="atr_multiple", k=stop_atr_k, atr_id="atr_val"),
        trailing_stop=trailing_stop,
        time_stop_bars=time_stop_bars,
    )

    parameters: dict[str, Any] = {
        "lookback": str(lookback),
        "k1": str(k1),
        "k2": str(k2),
        "atr_period": str(atr_period),
        "stop_atr_k": str(stop_atr_k),
        "time_stop_bars": time_stop_bars,
    }
    if trail_atr_k is not None:
        parameters["trail_atr_k"] = str(trail_atr_k)

    return StrategySpec(
        schema_version="strategy-spec/1",
        strategy_key=strategy_key,
        hypothesis_id=hypothesis_id,
        hypothesis_lineage_id=hypothesis_lineage_id,
        universe=UniverseSpec(
            instruments=instruments,
            timeframes=timeframes,
            allowed_sides=("long",),
        ),
        inputs=inputs,
        entry=entry,
        exit=exit_rule,
        execution=ExecutionSpec(template="standard_single_order@1", intrabar_policy="pessimistic"),
        risk_and_sizing=RiskAndSizingSpec(
            sizing_model="fixed_fractional@1",
            risk_fraction=risk_fraction,
            max_volume_participation_pct=max_volume_participation_pct,
        ),
        parameters=parameters,
    )


def build_sweep_break_spec(
    strategy_key: str,
    hypothesis_id: UUID,
    hypothesis_lineage_id: UUID,
    instruments: tuple[str, ...] = ("XAU/USD", "EUR/USD"),
    timeframes: tuple[str, ...] = ("M15",),
    int_len: int = 5,
    atr_period: int = 14,
    atr_min_mult: Decimal = Decimal("0.7"),
    body_pct: Decimal = Decimal("0.5"),
    close_pct: Decimal = Decimal("0.3"),
    max_risk_atr: Decimal = Decimal("2.0"),
    stop_atr_k: Decimal = Decimal("1.5"),
    trail_atr_k: Decimal | None = Decimal("2.0"),
    use_struct: bool = True,
    use_mtf_bias: bool = True,
    bias_fast: int = 20,
    bias_slow: int = 50,
    bias_multiplier: int = 4,
    time_stop_bars: int = 24,
    risk_fraction: Decimal = Decimal("0.01"),
    max_volume_participation_pct: Decimal = Decimal("0.02"),
) -> StrategySpec:
    """Build canonical StrategySpec for Sweep & Breakout with Internal Structure (SBT).

    Ported from TradingView PineScript v6 indicator SBT (Sweep & Break TP Tracker).
    """
    if int_len < 2:
        raise StrategySpecError("int_len must be at least 2")
    if atr_period < 1:
        raise StrategySpecError("atr_period must be at least 1")
    if use_mtf_bias and bias_fast >= bias_slow:
        raise StrategySpecError("bias_fast must be strictly less than bias_slow")

    inputs_list: list[FeatureInputSpec] = [
        FeatureInputSpec(
            id="sb_val",
            feature="sweep_break@1.0.0",
            series="ohlcv",
            params={
                "int_len": str(int_len),
                "atr_period": str(atr_period),
                "atr_min_mult": str(atr_min_mult),
                "body_pct": str(body_pct),
                "close_pct": str(close_pct),
                "max_risk_atr": str(max_risk_atr),
                "use_struct": "true" if use_struct else "false",
            },
        ),
        FeatureInputSpec(
            id="atr_val",
            feature="atr@1.0.0",
            series="ohlcv",
            params={"period": str(atr_period)},
        ),
    ]

    filters_list: list[ConditionSpec] = []
    if use_mtf_bias:
        inputs_list.append(
            FeatureInputSpec(
                id="mtf_val",
                feature="mtf_bias@1.0.0",
                series="close",
                params={
                    "fast_period": str(bias_fast),
                    "slow_period": str(bias_slow),
                    "multiplier": str(bias_multiplier),
                },
            )
        )
        filters_list.append(ConditionSpec(op="eq", a="mtf_val", b="1", lag=0))

    entry = EntryRuleSpec(
        condition=ConditionSpec(op="eq", a="sb_val.long_signal", b="1", lag=0),
        filters=tuple(filters_list),
    )

    trailing_stop = (
        TrailingStopSpec(type="atr_trail", k=trail_atr_k, atr_id="atr_val")
        if trail_atr_k is not None
        else None
    )

    exit_rule = ExitRuleSpec(
        signal=ConditionSpec(op="eq", a="sb_val.short_signal", b="1", lag=0),
        stop=StopLossSpec(type="atr_multiple", k=stop_atr_k, atr_id="atr_val"),
        trailing_stop=trailing_stop,
        time_stop_bars=time_stop_bars,
    )

    parameters: dict[str, Any] = {
        "int_len": str(int_len),
        "atr_period": str(atr_period),
        "atr_min_mult": str(atr_min_mult),
        "body_pct": str(body_pct),
        "close_pct": str(close_pct),
        "max_risk_atr": str(max_risk_atr),
        "stop_atr_k": str(stop_atr_k),
        "use_struct": "true" if use_struct else "false",
        "time_stop_bars": time_stop_bars,
    }
    if trail_atr_k is not None:
        parameters["trail_atr_k"] = str(trail_atr_k)
    if use_mtf_bias:
        parameters["bias_fast"] = str(bias_fast)
        parameters["bias_slow"] = str(bias_slow)
        parameters["bias_multiplier"] = str(bias_multiplier)

    return StrategySpec(
        schema_version="strategy-spec/1",
        strategy_key=strategy_key,
        hypothesis_id=hypothesis_id,
        hypothesis_lineage_id=hypothesis_lineage_id,
        universe=UniverseSpec(
            instruments=instruments,
            timeframes=timeframes,
            allowed_sides=("long",),
        ),
        inputs=tuple(inputs_list),
        entry=entry,
        exit=exit_rule,
        execution=ExecutionSpec(template="standard_single_order@1", intrabar_policy="pessimistic"),
        risk_and_sizing=RiskAndSizingSpec(
            sizing_model="fixed_fractional@1",
            risk_fraction=risk_fraction,
            max_volume_participation_pct=max_volume_participation_pct,
        ),
        parameters=parameters,
    )


def build_asian_range_fade_spec(
    strategy_key: str,
    hypothesis_id: UUID,
    hypothesis_lineage_id: UUID,
    *,
    instruments: tuple[str, ...] = ("XAU/USD",),
    timeframes: tuple[str, ...] = ("15m",),
    side: str = "long",
    pip_size: Decimal | str | None = None,
    off1: Decimal | int | str = Decimal("50.0"),
    off2: Decimal | int | str = Decimal("100.0"),
    sl_pips: Decimal | int | str = Decimal("50.0"),
    rr_mult: Decimal | str = Decimal("2.0"),
    session_start_hour: int = 0,
    session_end_hour: int = 8,
    expiry_hours: int = 12,
    max_trades_per_day: int = 2,
    risk_fraction: Decimal = Decimal("0.01"),
    max_volume_participation_pct: Decimal = Decimal("0.02"),
    time_stop_bars: int = 48,
) -> StrategySpec:
    """Build pre-audited Asian Range Limit Fade (ARLF) StrategySpec (ADR-11, ADR-12)."""
    norm_side = side.lower().strip()
    if norm_side not in ("long", "short"):
        raise StrategySpecError(f"side must be 'long' or 'short', got '{side}'")

    sym = instruments[0] if instruments else "XAU/USD"
    if pip_size is None:
        if "XAU" in sym or "GOLD" in sym:
            actual_pip_size = Decimal("0.1")
        elif "JPY" in sym:
            actual_pip_size = Decimal("0.01")
        elif "BTC" in sym:
            actual_pip_size = Decimal("1.0")
        else:
            actual_pip_size = Decimal("0.0001")
    else:
        actual_pip_size = Decimal(str(pip_size))

    inputs_list = [
        FeatureInputSpec(
            id="arlf_val",
            feature="asian_range_fade@1.0.0",
            series="ohlcv",
            params={
                "pip_size": str(actual_pip_size),
                "off1": str(off1),
                "off2": str(off2),
                "sl_pips": str(sl_pips),
                "rr_mult": str(rr_mult),
                "session_start_hour": str(session_start_hour),
                "session_end_hour": str(session_end_hour),
                "expiry_hours": str(expiry_hours),
                "max_trades_per_day": str(max_trades_per_day),
            },
        )
    ]

    if norm_side == "long":
        entry_cond = ConditionSpec(op="eq", a="arlf_val.long_signal", b="1", lag=0)
        exit_sig = ConditionSpec(op="eq", a="arlf_val.short_signal", b="1", lag=0)
    else:
        entry_cond = ConditionSpec(op="eq", a="arlf_val.short_signal", b="1", lag=0)
        exit_sig = ConditionSpec(op="eq", a="arlf_val.long_signal", b="1", lag=0)

    entry = EntryRuleSpec(condition=entry_cond, filters=())
    exit_rule = ExitRuleSpec(
        signal=exit_sig,
        stop=StopLossSpec(type="swing_extreme", lookback_bars=8, buffer_ticks=3),
        trailing_stop=None,
        time_stop_bars=time_stop_bars,
        target_r=Decimal(str(rr_mult)),
    )

    parameters: dict[str, Any] = {
        "pip_size": str(actual_pip_size),
        "off1": str(off1),
        "off2": str(off2),
        "sl_pips": str(sl_pips),
        "rr_mult": str(rr_mult),
        "session_start_hour": str(session_start_hour),
        "session_end_hour": str(session_end_hour),
        "expiry_hours": str(expiry_hours),
        "max_trades_per_day": str(max_trades_per_day),
        "time_stop_bars": time_stop_bars,
    }

    return StrategySpec(
        schema_version="strategy-spec/2",
        strategy_key=strategy_key,
        hypothesis_id=hypothesis_id,
        hypothesis_lineage_id=hypothesis_lineage_id,
        universe=UniverseSpec(
            instruments=instruments,
            timeframes=timeframes,
            allowed_sides=(norm_side,),
        ),
        inputs=tuple(inputs_list),
        entry=entry,
        exit=exit_rule,
        execution=ExecutionSpec(template="standard_single_order@1", intrabar_policy="pessimistic"),
        risk_and_sizing=RiskAndSizingSpec(
            sizing_model="fixed_fractional@1",
            risk_fraction=risk_fraction,
            max_volume_participation_pct=max_volume_participation_pct,
        ),
        parameters=parameters,
    )


def build_mtf_consensus_spec(
    strategy_key: str,
    hypothesis_id: UUID,
    hypothesis_lineage_id: UUID,
    instruments: tuple[str, ...] = ("EUR/USD",),
    timeframes: tuple[str, ...] = ("M15",),
    side: str = "long",
    fast_period: int = 8,
    slow_period: int = 21,
    m1_mult: int = 1,
    m2_mult: int = 4,
    m3_mult: int = 16,
    m4_mult: int = 64,
    min_consensus: int = 3,
    atr_period: int = 14,
    stop_atr_k: Decimal = Decimal("2.0"),
    trail_atr_k: Decimal | None = Decimal("3.0"),
    target_r: Decimal = Decimal("2.5"),
    risk_fraction: Decimal = Decimal("0.01"),
    max_volume_participation_pct: Decimal = Decimal("0.02"),
) -> StrategySpec:
    """Build canonical StrategySpec gated strictly on hierarchical multi-timeframe consensus alignment.

    Evaluates trend alignment across execution, 1H, 4H, and daily proxies to eliminate
    counter-trend traps and out-of-sample WFO decay.
    """
    if fast_period >= slow_period:
        raise StrategySpecError("fast_period must be strictly less than slow_period")
    if not (m1_mult <= m2_mult <= m3_mult <= m4_mult):
        raise StrategySpecError("Tier multipliers must be non-decreasing: m1 <= m2 <= m3 <= m4")

    norm_side = side.lower().strip()
    if norm_side not in ("long", "short"):
        raise StrategySpecError("side must be 'long' or 'short'")

    inputs = (
        FeatureInputSpec(
            id="mtf_con",
            feature="mtf_consensus@1.0.0",
            series="close",
            params={
                "fast_period": str(fast_period),
                "slow_period": str(slow_period),
                "m1_mult": str(m1_mult),
                "m2_mult": str(m2_mult),
                "m3_mult": str(m3_mult),
                "m4_mult": str(m4_mult),
                "min_consensus": str(min_consensus),
            },
        ),
        FeatureInputSpec(
            id="atr_val",
            feature="atr@1.0.0",
            series="ohlcv",
            params={"period": str(atr_period)},
        ),
    )

    if norm_side == "long":
        condition = ConditionSpec(op="eq", a="mtf_con.alignment", b="1", lag=0)
    else:
        condition = ConditionSpec(op="eq", a="mtf_con.alignment", b="-1", lag=0)

    filters = (
        ConditionSpec(op="eq", a="mtf_con.divergence", b="0", lag=0),
    )

    entry = EntryRuleSpec(condition=condition, filters=filters)

    trailing_stop = (
        TrailingStopSpec(type="atr_trail", k=trail_atr_k, atr_id="atr_val")
        if trail_atr_k is not None
        else None
    )

    exit_rule = ExitRuleSpec(
        signal=None,
        stop=StopLossSpec(type="atr_multiple", k=stop_atr_k, atr_id="atr_val"),
        trailing_stop=trailing_stop,
        time_stop_bars=None,
        target_r=target_r,
    )

    return StrategySpec(
        schema_version="strategy-spec/2",
        strategy_key=strategy_key,
        hypothesis_id=hypothesis_id,
        hypothesis_lineage_id=hypothesis_lineage_id,
        universe=UniverseSpec(
            instruments=instruments,
            timeframes=timeframes,
            allowed_sides=(norm_side,),
        ),
        inputs=inputs,
        entry=entry,
        exit=exit_rule,
        execution=ExecutionSpec(template="standard_single_order@1", intrabar_policy="pessimistic"),
        risk_and_sizing=RiskAndSizingSpec(
            sizing_model="fixed_fractional@1",
            risk_fraction=risk_fraction,
            max_volume_participation_pct=max_volume_participation_pct,
        ),
        parameters={
            "fast_period": fast_period,
            "slow_period": slow_period,
            "m1_mult": m1_mult,
            "m2_mult": m2_mult,
            "m3_mult": m3_mult,
            "m4_mult": m4_mult,
            "min_consensus": min_consensus,
            "atr_period": atr_period,
            "stop_atr_k": str(stop_atr_k),
            "target_r": str(target_r),
        },
    )
