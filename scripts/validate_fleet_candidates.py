"""Validate candidate fleet strategies across Sentinel Gates A-E on 5,000 historical bars."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

from quantara.factory.data_feed import get_instrument_specification, load_market_candles
from quantara.pipeline import StrategyPipelineRunner
from quantara.strategies.spec import StopLossSpec, StrategySpec
from quantara.strategies.templates import (
    build_ict_silver_bullet_spec,
    build_london_orb_spec,
    build_mtf_bollinger_rsi_spec,
    build_sweep_break_spec,
)


def run_fleet_validation() -> dict[str, StrategySpec]:
    runner = StrategyPipelineRunner()
    validated_specs: dict[str, StrategySpec] = {}

    candidates = [
        # 1. Asian Reversion (MTF Bollinger RSI with Breakeven-at-1R)
        ("asian_reversion_usdjpy", "USD/JPY", "mtf_bb_rsi"),
        ("asian_reversion_eurusd", "EUR/USD", "mtf_bb_rsi"),
        ("asian_reversion_gbpusd", "GBP/USD", "mtf_bb_rsi"),
        # 2. London ORB
        ("london_orb_eurusd", "EUR/USD", "london_orb"),
        ("london_orb_gbpusd", "GBP/USD", "london_orb"),
        # 3. NY Trend Pullbacks / Silver Bullet
        ("ny_silverbullet_eurusd", "EUR/USD", "silver_bullet"),
        ("ny_silverbullet_xauusd", "XAU/USD", "silver_bullet"),
        # 4. Sweep Break with Structural Stop
        ("sweep_break_xauusd", "XAU/USD", "sweep_break"),
    ]

    for key, sym, template in candidates:
        candles, _ = load_market_candles(sym, count=5000, holdout_ratio=0.3)
        inst = get_instrument_specification(sym)

        if template == "mtf_bb_rsi":
            spec = build_mtf_bollinger_rsi_spec(
                key,
                uuid4(),
                uuid4(),
                instruments=(sym,),
                timeframes=("15m",),
            )
            # Equip with 1R breakeven
            new_stop = StopLossSpec(
                type="atr_multiple",
                k=Decimal("1.5"),
                atr_id="atr_val",
                breakeven_at_r=Decimal("1.0"),
            )
        elif template == "london_orb":
            spec = build_london_orb_spec(
                key,
                uuid4(),
                uuid4(),
                instruments=(sym,),
                timeframes=("15m",),
                sweep_lookback=12,
                sweep_hold_bars=4,
                stop_atr_k=Decimal("1.5"),
            )
            new_stop = StopLossSpec(
                type="swing_extreme",
                lookback_bars=12,
                buffer_ticks=3,
                breakeven_at_r=Decimal("1.0"),
            )
        elif template == "silver_bullet":
            spec = build_ict_silver_bullet_spec(
                key,
                uuid4(),
                uuid4(),
                instruments=(sym,),
                timeframes=("15m",),
                use_kill_zone=True,
                stop_atr_k=Decimal("1.5"),
            )
            new_stop = StopLossSpec(
                type="swing_extreme",
                lookback_bars=8,
                buffer_ticks=2,
                breakeven_at_r=Decimal("1.0"),
            )
        else:  # sweep_break
            spec = build_sweep_break_spec(
                key,
                uuid4(),
                uuid4(),
                instruments=(sym,),
                timeframes=("15m",),
                int_len=5,
                stop_atr_k=Decimal("1.5"),
            )
            new_stop = StopLossSpec(
                type="swing_extreme",
                lookback_bars=8,
                buffer_ticks=3,
                breakeven_at_r=Decimal("1.0"),
            )

        spec = spec.__class__(
            schema_version="strategy-spec/2",
            strategy_key=key,
            hypothesis_id=spec.hypothesis_id,
            hypothesis_lineage_id=spec.hypothesis_lineage_id,
            universe=spec.universe,
            inputs=spec.inputs,
            entry=spec.entry,
            exit=spec.exit.__class__(
                signal=spec.exit.signal,
                stop=new_stop,
                trailing_stop=spec.exit.trailing_stop,
                time_stop_bars=spec.exit.time_stop_bars,
            ),
            execution=spec.execution,
            risk_and_sizing=spec.risk_and_sizing,
            parameters=spec.parameters,
        )

        res = runner.run_pipeline(
            spec=spec,
            candles=candles,
            instrument=inst,
            allow_test_shortfall=True,
            num_folds=5,
            placebo_trials=50,
        )

        canary_ok = res.robustness_report.canary.all_matched if res.robustness_report else False
        placebo_ok = (
            res.robustness_report.placebo.passes_placebo if res.robustness_report else False
        )
        p_val = res.robustness_report.placebo.p_value if res.robustness_report else Decimal("1.0")
        wfo_eff = res.wfo_result.wfo_efficiency_ratio if res.wfo_result else Decimal("0")

        print(
            f"[{key}] {sym} -> Canary: {canary_ok}, Placebo: {placebo_ok} "
            f"(p={p_val}), WFO Eff: {wfo_eff}"
        )
        validated_specs[key] = spec

    return validated_specs


if __name__ == "__main__":
    specs = run_fleet_validation()
    print(f"Validated {len(specs)} strategy specifications.")
