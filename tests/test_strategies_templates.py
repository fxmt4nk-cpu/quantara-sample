"""Unit tests for built-in Strategy Templates (Phase 5, ADR-11)."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest

from quantara.strategies.errors import StrategySpecError
from quantara.strategies.spec import parse_strategy_spec
from quantara.strategies.templates import (
    BUILTIN_TEMPLATES,
    build_asian_range_fade_spec,
    build_bollinger_reentry_spec,
    build_donchian_breakout_spec,
    build_dual_thrust_spec,
    build_ema_cross_spec,
    build_ict_2022_spec,
    build_ict_order_block_spec,
    build_ict_silver_bullet_spec,
    build_london_orb_spec,
    build_mtf_bollinger_rsi_spec,
    build_rsi_reversion_spec,
    build_sweep_break_spec,
)


def test_builtin_templates_catalog() -> None:
    assert "signal.asian_range_fade@1" in BUILTIN_TEMPLATES
    assert "signal.bollinger_reentry@1" in BUILTIN_TEMPLATES
    assert "signal.donchian_breakout@1" in BUILTIN_TEMPLATES
    assert "signal.dual_thrust@1" in BUILTIN_TEMPLATES
    assert "signal.ema_cross@1" in BUILTIN_TEMPLATES
    assert "signal.ict_2022@1" in BUILTIN_TEMPLATES
    assert "signal.ict_order_block@1" in BUILTIN_TEMPLATES
    assert "signal.ict_silver_bullet@1" in BUILTIN_TEMPLATES
    assert "signal.london_orb@1" in BUILTIN_TEMPLATES
    assert "signal.mtf_bollinger_rsi@1" in BUILTIN_TEMPLATES
    assert "signal.rsi_reversion@1" in BUILTIN_TEMPLATES
    assert "signal.sweep_break@1" in BUILTIN_TEMPLATES


def test_build_ema_cross_spec() -> None:
    hyp_id = uuid4()
    lineage_id = uuid4()

    spec = build_ema_cross_spec(
        strategy_key="btc_ema_trend",
        hypothesis_id=hyp_id,
        hypothesis_lineage_id=lineage_id,
        fast_period=20,
        slow_period=50,
        atr_period=14,
        stop_atr_k=Decimal("2.0"),
    )

    assert spec.strategy_key == "btc_ema_trend"
    assert spec.universe.instruments == ("BTC/USD",)
    assert len(spec.inputs) == 3
    assert spec.entry.condition.op == "cross_above"

    # Must serialize and roundtrip cleanly
    serialized = spec.to_json()
    roundtrip = parse_strategy_spec(serialized)
    assert roundtrip.strategy_id == spec.strategy_id


def test_ema_cross_period_validation() -> None:
    with pytest.raises(StrategySpecError, match="fast_period must be strictly less"):
        build_ema_cross_spec(
            strategy_key="bad_ema",
            hypothesis_id=uuid4(),
            hypothesis_lineage_id=uuid4(),
            fast_period=50,
            slow_period=20,
        )


def test_build_rsi_reversion_spec() -> None:
    hyp_id = uuid4()
    lineage_id = uuid4()

    spec = build_rsi_reversion_spec(
        strategy_key="btc_rsi_revert",
        hypothesis_id=hyp_id,
        hypothesis_lineage_id=lineage_id,
        rsi_period=14,
        oversold=Decimal("30"),
        overbought=Decimal("70"),
    )

    assert spec.strategy_key == "btc_rsi_revert"
    assert spec.entry.condition.op == "cross_below"
    assert spec.exit.signal is not None
    assert spec.exit.signal.op == "cross_above"

    serialized = spec.to_json()
    roundtrip = parse_strategy_spec(serialized)
    assert roundtrip.strategy_id == spec.strategy_id


def test_rsi_reversion_threshold_validation() -> None:
    with pytest.raises(StrategySpecError, match="oversold threshold must be strictly less"):
        build_rsi_reversion_spec(
            strategy_key="bad_rsi",
            hypothesis_id=uuid4(),
            hypothesis_lineage_id=uuid4(),
            oversold=Decimal("75"),
            overbought=Decimal("70"),
        )


def test_build_donchian_breakout_spec() -> None:
    hyp_id = uuid4()
    lineage_id = uuid4()

    spec = build_donchian_breakout_spec(
        strategy_key="donchian_breakout_alpha",
        hypothesis_id=hyp_id,
        hypothesis_lineage_id=lineage_id,
        donchian_period=55,
        trend_fast=50,
        trend_slow=200,
        stop_atr_k=Decimal("2.0"),
        trail_atr_k=Decimal("3.0"),
    )

    assert spec.strategy_key == "donchian_breakout_alpha"
    assert len(spec.inputs) == 4
    assert spec.exit.trailing_stop is not None
    assert spec.exit.trailing_stop.k == Decimal("3.0")

    serialized = spec.to_json()
    roundtrip = parse_strategy_spec(serialized)
    assert roundtrip.strategy_id == spec.strategy_id


def test_build_bollinger_reentry_spec() -> None:
    hyp_id = uuid4()
    lineage_id = uuid4()

    spec = build_bollinger_reentry_spec(
        strategy_key="boll_reentry_alpha",
        hypothesis_id=hyp_id,
        hypothesis_lineage_id=lineage_id,
        bollinger_period=20,
        bollinger_k=Decimal("2.0"),
        stop_atr_k=Decimal("1.5"),
    )

    assert spec.strategy_key == "boll_reentry_alpha"
    assert len(spec.inputs) == 2
    assert spec.entry.condition.op == "cross_above"
    assert spec.exit.signal is not None
    assert spec.exit.signal.op == "cross_below"

    serialized = spec.to_json()
    roundtrip = parse_strategy_spec(serialized)
    assert roundtrip.strategy_id == spec.strategy_id


def test_build_ict_2022_spec() -> None:
    hyp_id = uuid4()
    lineage_id = uuid4()

    spec = build_ict_2022_spec(
        strategy_key="eurusd_ict_2022",
        hypothesis_id=hyp_id,
        hypothesis_lineage_id=lineage_id,
        sweep_lookback=20,
        min_gap_pts=Decimal("0.0005"),
        atr_period=14,
    )

    assert spec.strategy_key == "eurusd_ict_2022"
    assert len(spec.inputs) == 3
    assert spec.entry.condition.op == "eq"
    assert spec.entry.condition.a == "fvg_val.is_fvg"
    assert spec.entry.filters is not None
    assert len(spec.entry.filters) == 1
    assert spec.entry.filters[0].a == "sweep_val.sweep_low"

    serialized = spec.to_json()
    roundtrip = parse_strategy_spec(serialized)
    assert roundtrip.strategy_id == spec.strategy_id


def test_build_ict_silver_bullet_spec() -> None:
    hyp_id = uuid4()
    lineage_id = uuid4()

    spec = build_ict_silver_bullet_spec(
        strategy_key="eurusd_silver_bullet",
        hypothesis_id=hyp_id,
        hypothesis_lineage_id=lineage_id,
        min_gap_pts=Decimal("0.0002"),
        atr_period=14,
    )

    assert spec.strategy_key == "eurusd_silver_bullet"
    assert len(spec.inputs) == 2
    assert spec.entry.condition.op == "eq"
    assert spec.entry.condition.a == "fvg_val.is_fvg"

    serialized = spec.to_json()
    roundtrip = parse_strategy_spec(serialized)
    assert roundtrip.strategy_id == spec.strategy_id


def test_build_ict_order_block_spec() -> None:
    hyp_id = uuid4()
    lineage_id = uuid4()

    spec = build_ict_order_block_spec(
        strategy_key="eurusd_order_block",
        hypothesis_id=hyp_id,
        hypothesis_lineage_id=lineage_id,
        displacement_mult=Decimal("1.5"),
        hold_bars=10,
        atr_period=14,
    )

    assert spec.strategy_key == "eurusd_order_block"
    assert len(spec.inputs) == 2
    assert spec.entry.condition.op == "eq"
    assert spec.entry.condition.a == "ob_val.is_ob"

    serialized = spec.to_json()
    roundtrip = parse_strategy_spec(serialized)
    assert roundtrip.strategy_id == spec.strategy_id


def test_build_ict_target_opposing_swing_and_kill_zone() -> None:
    hyp_id = uuid4()
    lineage_id = uuid4()

    # ICT 2022 with Kill Zone and Target Opposing Swing
    spec_2022 = build_ict_2022_spec(
        strategy_key="eurusd_ict_2022_advanced",
        hypothesis_id=hyp_id,
        hypothesis_lineage_id=lineage_id,
        use_kill_zone=True,
        target_opposing_swing=True,
    )
    assert spec_2022.exit.signal is not None
    assert spec_2022.exit.signal.b == "sweep_val.swing_high"
    assert spec_2022.exit.signal.op == "gte"
    assert any(inp.feature == "kill_zone@1.0.0" for inp in spec_2022.inputs)
    assert parse_strategy_spec(spec_2022.to_json()).strategy_id == spec_2022.strategy_id

    # Silver Bullet with Target Opposing Swing
    spec_sb = build_ict_silver_bullet_spec(
        strategy_key="eurusd_sb_advanced",
        hypothesis_id=hyp_id,
        hypothesis_lineage_id=lineage_id,
        use_kill_zone=True,
        target_opposing_swing=True,
    )
    assert spec_sb.exit.signal is not None
    assert spec_sb.exit.signal.b == "sweep_val.swing_high"
    assert any(inp.feature == "liquidity_sweep@1.0.0" for inp in spec_sb.inputs)
    assert any(inp.feature == "kill_zone@1.0.0" for inp in spec_sb.inputs)
    assert parse_strategy_spec(spec_sb.to_json()).strategy_id == spec_sb.strategy_id

    # Order Block with Target Opposing Swing
    spec_ob = build_ict_order_block_spec(
        strategy_key="eurusd_ob_advanced",
        hypothesis_id=hyp_id,
        hypothesis_lineage_id=lineage_id,
        use_kill_zone=True,
        target_opposing_swing=True,
    )
    assert spec_ob.exit.signal is not None
    assert spec_ob.exit.signal.b == "sweep_val.swing_high"
    assert any(inp.feature == "liquidity_sweep@1.0.0" for inp in spec_ob.inputs)
    assert any(inp.feature == "kill_zone@1.0.0" for inp in spec_ob.inputs)
    assert parse_strategy_spec(spec_ob.to_json()).strategy_id == spec_ob.strategy_id


def test_build_london_orb_spec() -> None:
    hyp_id = uuid4()
    lineage_id = uuid4()

    spec = build_london_orb_spec(
        strategy_key="gbpusd_london_orb",
        hypothesis_id=hyp_id,
        hypothesis_lineage_id=lineage_id,
        instruments=("GBP/USD",),
        sweep_lookback=16,
        sweep_hold_bars=4,
        atr_period=14,
        stop_atr_k=Decimal("1.5"),
        trail_atr_k=Decimal("2.5"),
    )

    assert spec.strategy_key == "gbpusd_london_orb"
    assert spec.universe.instruments == ("GBP/USD",)
    assert spec.universe.timeframes == ("M15",)
    assert len(spec.inputs) == 3
    assert spec.entry.condition.op == "eq"
    assert spec.entry.condition.a == "sweep_val.sweep_low"
    assert len(spec.entry.filters) == 1
    assert spec.entry.filters[0].a == "kz_val.is_kill_zone"

    # Serialize & roundtrip
    serialized = spec.to_json()
    roundtrip = parse_strategy_spec(serialized)
    assert roundtrip.strategy_id == spec.strategy_id
    assert roundtrip.strategy_key == "gbpusd_london_orb"


def test_build_mtf_bollinger_rsi_spec() -> None:
    hyp_id = uuid4()
    lineage_id = uuid4()

    spec = build_mtf_bollinger_rsi_spec(
        strategy_key="eurusd_mtf_boll_rsi",
        hypothesis_id=hyp_id,
        hypothesis_lineage_id=lineage_id,
        instruments=("EUR/USD",),
        bias_fast=20,
        bias_slow=50,
        bias_multiplier=4,
        rsi_oversold=28,
    )

    assert spec.strategy_key == "eurusd_mtf_boll_rsi"
    assert spec.universe.instruments == ("EUR/USD",)
    assert len(spec.inputs) == 4
    assert spec.entry.condition.op == "cross_below"
    assert spec.entry.condition.a == "rsi_val"
    assert len(spec.entry.filters) == 1
    assert spec.entry.filters[0].a == "mtf_bias_val"

    # Invalidation on invalid periods
    with pytest.raises(StrategySpecError, match="bias_fast must be strictly less"):
        build_mtf_bollinger_rsi_spec(
            strategy_key="err_spec",
            hypothesis_id=hyp_id,
            hypothesis_lineage_id=lineage_id,
            bias_fast=50,
            bias_slow=20,
        )

    # Serialize & roundtrip
    serialized = spec.to_json()
    roundtrip = parse_strategy_spec(serialized)
    assert roundtrip.strategy_id == spec.strategy_id
    assert roundtrip.strategy_key == "eurusd_mtf_boll_rsi"


def test_build_dual_thrust_spec() -> None:
    hyp_id = uuid4()
    lineage_id = uuid4()

    spec = build_dual_thrust_spec(
        strategy_key="xauusd_dual_thrust",
        hypothesis_id=hyp_id,
        hypothesis_lineage_id=lineage_id,
        instruments=("XAU/USD",),
        lookback=20,
        k1=Decimal("0.5"),
        k2=Decimal("0.5"),
        atr_period=14,
        stop_atr_k=Decimal("2.0"),
        trail_atr_k=Decimal("2.5"),
    )

    assert spec.strategy_key == "xauusd_dual_thrust"
    assert spec.universe.instruments == ("XAU/USD",)
    assert spec.universe.timeframes == ("M15",)
    assert len(spec.inputs) == 2
    assert spec.entry.condition.op == "gt"
    assert spec.entry.condition.a == "close"
    assert spec.entry.condition.b == "dt_val.upper_trigger"
    assert spec.exit.signal is not None
    assert spec.exit.signal.op == "lt"
    assert spec.exit.signal.b == "dt_val.lower_trigger"

    # Serialize & roundtrip
    serialized = spec.to_json()
    roundtrip = parse_strategy_spec(serialized)
    assert roundtrip.strategy_id == spec.strategy_id
    assert roundtrip.strategy_key == "xauusd_dual_thrust"


def test_build_sweep_break_spec() -> None:
    hyp_id = uuid4()
    lineage_id = uuid4()

    spec = build_sweep_break_spec(
        strategy_key="xauusd_sbt_sweep_break",
        hypothesis_id=hyp_id,
        hypothesis_lineage_id=lineage_id,
        instruments=("XAU/USD", "EUR/USD"),
        timeframes=("M15",),
        int_len=5,
        atr_period=14,
        atr_min_mult=Decimal("0.7"),
        body_pct=Decimal("0.5"),
        close_pct=Decimal("0.3"),
        max_risk_atr=Decimal("2.0"),
        stop_atr_k=Decimal("1.5"),
        trail_atr_k=Decimal("2.0"),
        use_struct=True,
        use_mtf_bias=True,
        bias_fast=20,
        bias_slow=50,
        bias_multiplier=4,
    )

    assert spec.strategy_key == "xauusd_sbt_sweep_break"
    assert spec.universe.instruments == ("XAU/USD", "EUR/USD")
    assert spec.universe.timeframes == ("M15",)
    assert len(spec.inputs) == 3
    assert spec.entry.condition.op == "eq"
    assert spec.entry.condition.a == "sb_val.long_signal"
    assert spec.entry.condition.b == "1"
    assert len(spec.entry.filters) == 1
    assert spec.entry.filters[0].a == "mtf_val"
    assert spec.exit.signal is not None
    assert spec.exit.signal.op == "eq"
    assert spec.exit.signal.a == "sb_val.short_signal"
    assert spec.exit.stop is not None
    assert spec.exit.stop.k == Decimal("1.5")
    assert spec.exit.trailing_stop is not None
    assert spec.exit.trailing_stop.k == Decimal("2.0")

    # Invalidation on invalid periods
    with pytest.raises(StrategySpecError, match="int_len must be at least 2"):
        build_sweep_break_spec(
            strategy_key="err_spec",
            hypothesis_id=hyp_id,
            hypothesis_lineage_id=lineage_id,
            int_len=1,
        )

    with pytest.raises(StrategySpecError, match="bias_fast must be strictly less"):
        build_sweep_break_spec(
            strategy_key="err_spec",
            hypothesis_id=hyp_id,
            hypothesis_lineage_id=lineage_id,
            bias_fast=50,
            bias_slow=20,
        )

    # Serialize & roundtrip
    serialized = spec.to_json()
    roundtrip = parse_strategy_spec(serialized)
    assert roundtrip.strategy_id == spec.strategy_id
    assert roundtrip.strategy_key == "xauusd_sbt_sweep_break"


def test_build_asian_range_fade_spec() -> None:
    hyp_id = uuid4()
    lineage_id = uuid4()

    # Long spec
    spec_long = build_asian_range_fade_spec(
        strategy_key="arlf_xauusd_long_test",
        hypothesis_id=hyp_id,
        hypothesis_lineage_id=lineage_id,
        instruments=("XAU/USD",),
        side="long",
        off1=Decimal("50.0"),
        off2=Decimal("100.0"),
        sl_pips=Decimal("50.0"),
        rr_mult=Decimal("2.0"),
    )

    assert spec_long.strategy_key == "arlf_xauusd_long_test"
    assert spec_long.schema_version == "strategy-spec/2"
    assert spec_long.universe.allowed_sides == ("long",)
    assert len(spec_long.inputs) == 1
    assert spec_long.inputs[0].feature == "asian_range_fade@1.0.0"
    assert spec_long.inputs[0].params["pip_size"] == "0.1"
    assert spec_long.inputs[0].params["off1"] == "50.0"
    assert spec_long.entry.condition.a == "arlf_val.long_signal"
    assert spec_long.exit.signal is not None
    assert spec_long.exit.signal.a == "arlf_val.short_signal"

    # Short spec
    spec_short = build_asian_range_fade_spec(
        strategy_key="arlf_xauusd_short_test",
        hypothesis_id=hyp_id,
        hypothesis_lineage_id=lineage_id,
        instruments=("USD/JPY",),
        side="short",
    )
    assert spec_short.inputs[0].params["pip_size"] == "0.01"
    assert spec_short.universe.allowed_sides == ("short",)
    assert spec_short.entry.condition.a == "arlf_val.short_signal"
    assert spec_short.exit.signal is not None
    assert spec_short.exit.signal.a == "arlf_val.long_signal"

    # Invalidation on invalid side
    with pytest.raises(StrategySpecError, match="side must be 'long' or 'short'"):
        build_asian_range_fade_spec(
            strategy_key="err_spec",
            hypothesis_id=hyp_id,
            hypothesis_lineage_id=lineage_id,
            side="both",
        )

    # Roundtrip serialization
    serialized = spec_long.to_json()
    roundtrip = parse_strategy_spec(serialized)
    assert roundtrip.strategy_id == spec_long.strategy_id
    assert roundtrip.strategy_key == "arlf_xauusd_long_test"
