"""Unit and determinism tests for AuthoritativeSimulator (Phase 5, Milestone M2)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from quantara.backtesting.engine import AuthoritativeSimulator
from quantara.backtesting.types import (
    OrderSide,
    OrderType,
    PositionSide,
)
from quantara.market_data import (
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    Timeframe,
    VolumeUnit,
)
from quantara.strategies.spec import parse_strategy_spec
from quantara.strategies.templates import (
    build_bollinger_reentry_spec,
    build_donchian_breakout_spec,
    build_ema_cross_spec,
    build_ict_2022_spec,
    build_ict_order_block_spec,
    build_ict_silver_bullet_spec,
    build_rsi_reversion_spec,
    build_sweep_break_spec,
)


def _make_candle(
    index: int,
    open_p: str,
    high_p: str,
    low_p: str,
    close_p: str,
    volume: str = "100.0",
    start_dt: datetime | None = None,
) -> NormalizedCandle:
    base_dt = start_dt or datetime(2026, 1, 1, tzinfo=UTC)
    bar_start = base_dt + timedelta(hours=index)
    bar_end = bar_start + timedelta(hours=1)
    return NormalizedCandle(
        instrument_id=UUID("11111111-1111-4111-8111-111111111111"),
        specification_id=UUID("22222222-2222-4222-8222-222222222222"),
        source_id=UUID("33333333-3333-4333-8333-333333333333"),
        mapping_id=UUID("44444444-4444-4444-8444-444444444444"),
        run_id=UUID("55555555-5555-4555-8555-555555555555"),
        timeframe=Timeframe.H1,
        bar_start_ns=int(bar_start.timestamp() * 1e9),
        bar_end_ns=int(bar_end.timestamp() * 1e9),
        open=Decimal(open_p),
        high=Decimal(high_p),
        low=Decimal(low_p),
        close=Decimal(close_p),
        volume=Decimal(volume),
        volume_unit=VolumeUnit.BASE,
        availability_time=bar_end,
        ingestion_time=bar_end,
    )


@pytest.fixture
def btc_instrument() -> InstrumentSpecification:
    return InstrumentSpecification(
        specification_id=UUID("22222222-2222-4222-8222-222222222222"),
        product_type=ProductType.CRYPTO,
        base="BTC",
        quote="USD",
        venue="binance",
        tick_size=Decimal("0.1"),
        contract_multiplier=Decimal("1"),
        volume_unit=VolumeUnit.BASE,
    )


def test_empty_candles_simulation(btc_instrument: InstrumentSpecification) -> None:
    spec = build_ema_cross_spec(
        "btc_ema_cross_test",
        uuid4(),
        uuid4(),
        fast_period=5,
        slow_period=10,
    )
    sim = AuthoritativeSimulator()
    result = sim.run(spec, (), btc_instrument)

    assert result.strategy_id == spec.strategy_id
    assert result.account.cash == Decimal("100000")
    assert result.account.position.side == PositionSide.FLAT
    assert len(result.fills) == 0
    assert result.metrics.total_trades == 0


def test_next_open_execution_and_adverse_pricing(btc_instrument: InstrumentSpecification) -> None:
    # 20 bars total: 10 flat at 100, then sharp rise to trigger fast cross above slow
    candles: list[NormalizedCandle] = []
    prices = [
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "105.0",
        "110.0",
        "115.0",
        "120.0",
        "125.0",
        "120.0",
        "110.0",
        "100.0",
        "95.0",
        "90.0",
    ]
    for i, p in enumerate(prices):
        candles.append(
            _make_candle(
                i, p, str(Decimal(p) + Decimal("2.0")), str(Decimal(p) - Decimal("2.0")), p
            )
        )

    spec = build_ema_cross_spec(
        "btc_ema_cross_test",
        uuid4(),
        uuid4(),
        fast_period=3,
        slow_period=6,
    )
    sim = AuthoritativeSimulator()
    result = sim.run(spec, candles, btc_instrument)

    assert len(result.fills) >= 1
    first_fill = result.fills[0]
    # Invariant: fill occurs strictly at the next bar's start
    assert first_fill.side == OrderSide.BUY
    assert first_fill.reason == "entry"

    # Price was strictly quantized to tick_size (0.1)
    assert first_fill.price % Decimal("0.1") == Decimal("0")
    # Buy fill price is adverse: greater than open price due to spread + slippage
    fill_bar = candles[first_fill.bar_index]
    assert first_fill.price >= Decimal(str(fill_bar.open))


def test_regime_risk_multiplier_reduces_backtest_order_size(
    btc_instrument: InstrumentSpecification,
) -> None:
    prices = [
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "105.0",
        "110.0",
        "115.0",
        "120.0",
        "125.0",
        "120.0",
        "110.0",
        "100.0",
        "95.0",
        "90.0",
    ]
    candles = [
        _make_candle(
            i, price, str(Decimal(price) + 2), str(Decimal(price) - 2), price, volume="100000"
        )
        for i, price in enumerate(prices)
    ]
    spec = build_ema_cross_spec("regime_size", uuid4(), uuid4(), fast_period=3, slow_period=6)

    baseline = AuthoritativeSimulator().run(spec, candles, btc_instrument)
    reduced_simulator = AuthoritativeSimulator()
    reduced_simulator.regime_selector.position_size_multiplier = lambda *_args: Decimal("0.5")
    reduced = reduced_simulator.run(spec, candles, btc_instrument)
    baseline_entry_qty = sum(
        (fill.qty for fill in baseline.fills if fill.reason == "entry"), Decimal("0")
    )
    reduced_entry_qty = sum(
        (fill.qty for fill in reduced.fills if fill.reason == "entry"), Decimal("0")
    )
    assert baseline_entry_qty > Decimal("0")
    assert Decimal("0") < reduced_entry_qty < baseline_entry_qty


def test_volume_participation_cap(btc_instrument: InstrumentSpecification) -> None:
    # Low volume bar: 1.0 BTC volume
    candles: list[NormalizedCandle] = []
    prices = [
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "100.0",
        "110.0",
        "120.0",
        "130.0",
    ]
    for i, p in enumerate(prices):
        candles.append(_make_candle(i, p, p, p, p, volume="1.0"))

    # max_volume_participation_pct is default 0.02 (2% of 1.0 = 0.02 BTC)
    spec = build_ema_cross_spec(
        "btc_ema_cross_test",
        uuid4(),
        uuid4(),
        fast_period=3,
        slow_period=5,
    )
    sim = AuthoritativeSimulator()
    result = sim.run(spec, candles, btc_instrument)

    if result.fills:
        entry_fill = [f for f in result.fills if f.side == OrderSide.BUY][0]
        # Should be capped at 0.02 BTC
        assert entry_fill.qty <= Decimal("0.02")


def test_pessimistic_intrabar_stop_triggers_first(btc_instrument: InstrumentSpecification) -> None:
    # Create scenario where candle drops sharply through stop
    candles: list[NormalizedCandle] = []
    # Warmup
    for i in range(10):
        candles.append(_make_candle(i, "100.0", "101.0", "99.0", "100.0"))
    # Entry trigger
    candles.append(_make_candle(10, "102.0", "105.0", "101.0", "104.0"))
    # Bar 11: Fills BUY at open (approx 104.0).
    # Then bar 12: High is 120.0, but Low crashes to 70.0 (violating stop)
    candles.append(_make_candle(11, "104.0", "106.0", "103.0", "105.0"))
    candles.append(_make_candle(12, "105.0", "120.0", "70.0", "110.0"))

    spec = build_ema_cross_spec(
        "btc_ema_cross_test",
        uuid4(),
        uuid4(),
        fast_period=3,
        slow_period=5,
        atr_period=5,
    )
    sim = AuthoritativeSimulator()
    result = sim.run(spec, candles, btc_instrument)

    # Invariant: Stop loss exit must occur on bar 12
    exit_fills = [f for f in result.fills if f.side == OrderSide.SELL]
    assert len(exit_fills) >= 1
    assert exit_fills[0].bar_index == 12
    assert exit_fills[0].reason in ("stop_loss", "trailing_stop")


def test_bit_exact_simulation_determinism(btc_instrument: InstrumentSpecification) -> None:
    # Running simulation twice on same data yields bit-for-bit identical ledger
    candles: list[NormalizedCandle] = []
    prices = [
        "100.0",
        "101.0",
        "102.0",
        "101.5",
        "100.5",
        "102.0",
        "104.0",
        "106.0",
        "105.0",
        "103.0",
        "101.0",
        "102.5",
        "104.0",
        "107.0",
        "109.0",
    ]
    for i, p in enumerate(prices):
        candles.append(
            _make_candle(
                i, p, str(Decimal(p) + Decimal("1.5")), str(Decimal(p) - Decimal("1.5")), p
            )
        )

    spec = build_ema_cross_spec(
        "btc_ema_cross_test",
        uuid4(),
        uuid4(),
        fast_period=3,
        slow_period=6,
    )
    sim1 = AuthoritativeSimulator()
    res1 = sim1.run(spec, candles, btc_instrument)

    sim2 = AuthoritativeSimulator()
    res2 = sim2.run(spec, candles, btc_instrument)

    assert res1.account.cash == res2.account.cash
    assert res1.account.equity == res2.account.equity
    assert res1.metrics.net_pnl == res2.metrics.net_pnl
    assert len(res1.fills) == len(res2.fills)
    for f1, f2 in zip(res1.fills, res2.fills, strict=True):
        assert f1.price == f2.price
        assert f1.qty == f2.qty
        assert f1.side == f2.side
        assert f1.cost == f2.cost
        assert f1.bar_index == f2.bar_index


def test_anti_cheat_cut_point_canary(btc_instrument: InstrumentSpecification) -> None:
    # Full dataset: 30 bars
    candles: list[NormalizedCandle] = []
    for i in range(30):
        p = str(Decimal("100.0") + Decimal(i % 5))
        candles.append(
            _make_candle(i, p, str(Decimal(p) + Decimal("2")), str(Decimal(p) - Decimal("2")), p)
        )

    spec = build_ema_cross_spec(
        "btc_ema_cross_test",
        uuid4(),
        uuid4(),
        fast_period=3,
        slow_period=7,
    )
    sim = AuthoritativeSimulator()

    full_result = sim.run(spec, candles, btc_instrument)

    # Cut point at T_cut = 18 bars
    t_cut = 18
    truncated_result = sim.run(spec, candles[:t_cut], btc_instrument)

    # Up to t_cut, all fills in full_result that occurred at bar_index < t_cut
    # must match truncated_result bit-for-bit
    truncated_fills = [f for f in full_result.fills if f.bar_index < t_cut]
    assert len(truncated_result.fills) == len(truncated_fills)
    for f_full, f_trunc in zip(truncated_fills, truncated_result.fills, strict=True):
        assert f_full.bar_index == f_trunc.bar_index
        assert f_full.side == f_trunc.side
        assert f_full.price == f_trunc.price
        assert f_full.qty == f_trunc.qty
        assert f_full.cost == f_trunc.cost


def test_order_block_strategy_simulation(btc_instrument: InstrumentSpecification) -> None:
    # 20 bars with a clear bullish displacement
    candles: list[NormalizedCandle] = []
    prices = [
        ("100.0", "101.0", "99.0", "99.5"),  # Bar 0: down bar
        ("99.5", "105.0", "99.5", "104.5"),  # Bar 1: huge bullish displacement -> Bullish OB!
        ("104.5", "106.0", "104.0", "105.5"),
        ("105.5", "107.0", "105.0", "106.5"),
        ("106.5", "108.0", "106.0", "107.5"),
        ("107.5", "109.0", "107.0", "108.5"),
        ("108.5", "110.0", "108.0", "109.5"),
        ("109.5", "111.0", "109.0", "110.5"),
    ]
    for i, (o, h, low_val, c) in enumerate(prices):
        candles.append(_make_candle(i, o, h, low_val, c))

    spec = build_ict_order_block_spec(
        "btc_ict_ob_test",
        uuid4(),
        uuid4(),
        instruments=("BTC/USD",),
        displacement_mult=Decimal("1.2"),
        hold_bars=5,
        atr_period=3,
    )
    sim = AuthoritativeSimulator()
    result = sim.run(spec, candles, btc_instrument)
    # Simulator successfully cached order_block features and evaluated entries
    assert len(result.fills) >= 1
    assert result.fills[0].side == OrderSide.BUY


def test_all_seven_archetypes_simulation(btc_instrument: InstrumentSpecification) -> None:
    candles = [
        _make_candle(
            i, "100.0", "105.0", "95.0", "102.0", start_dt=datetime(2026, 1, 1, 8, 0, tzinfo=UTC)
        )
        for i in range(30)
    ]
    h_id, l_id = uuid4(), uuid4()
    specs = [
        build_ema_cross_spec(
            "ema", h_id, l_id, ("BTC/USD",), fast_period=3, slow_period=6, atr_period=5
        ),
        build_donchian_breakout_spec(
            "donchian",
            h_id,
            l_id,
            ("BTC/USD",),
            donchian_period=5,
            trend_fast=3,
            trend_slow=6,
            atr_period=5,
        ),
        build_rsi_reversion_spec("rsi", h_id, l_id, ("BTC/USD",), rsi_period=5, atr_period=5),
        build_bollinger_reentry_spec(
            "boll", h_id, l_id, ("BTC/USD",), bollinger_period=5, atr_period=5
        ),
        build_ict_2022_spec(
            "ict22",
            h_id,
            l_id,
            ("BTC/USD",),
            sweep_lookback=5,
            atr_period=5,
            use_kill_zone=True,
            target_opposing_swing=True,
        ),
        build_ict_silver_bullet_spec(
            "ictsb",
            h_id,
            l_id,
            ("BTC/USD",),
            atr_period=5,
            use_kill_zone=True,
            target_opposing_swing=True,
        ),
        build_ict_order_block_spec(
            "ictob",
            h_id,
            l_id,
            ("BTC/USD",),
            displacement_mult=Decimal("1.2"),
            hold_bars=5,
            atr_period=5,
            use_kill_zone=True,
            target_opposing_swing=True,
        ),
    ]

    sim = AuthoritativeSimulator()
    for spec in specs:
        result = sim.run(spec, candles, btc_instrument)
        assert result.metrics is not None
        assert result.account.cash > Decimal("0")


def test_conditional_trailing_stop_inactive_before_1r(
    btc_instrument: InstrumentSpecification,
) -> None:
    """Invariant: Trailing stop remains inactive until profit reaches activation_r * R."""
    candles: list[NormalizedCandle] = []
    # Warmup
    for i in range(10):
        candles.append(_make_candle(i, "100.0", "101.0", "99.0", "100.0"))
    # Entry trigger at bar 10: EMA fast crosses above slow
    candles.append(_make_candle(10, "102.0", "105.0", "101.0", "104.0"))
    # Bar 11: BUY fills at open ~104.0. ATR ~2.0, StopLoss k=2.0 -> R ~ 4.0. 1R threshold ~108.0.
    # Trailing stop k=0.5 would trail tightly at 103.0 if active at entry.
    # Intrabar low dips to 102.0 (below tight trail 103.0, but above protective stop 100.0).
    candles.append(_make_candle(11, "104.0", "105.0", "102.0", "104.5"))
    # Bar 12: Consolidation below 1R threshold
    candles.append(_make_candle(12, "104.5", "106.0", "103.0", "105.0"))

    spec = build_ema_cross_spec(
        "btc_ema_trail_inactive_test",
        uuid4(),
        uuid4(),
        fast_period=3,
        slow_period=5,
        atr_period=5,
        stop_atr_k=Decimal("2.0"),
        trail_atr_k=Decimal("0.5"),
    )
    sim = AuthoritativeSimulator()
    result = sim.run(spec, candles, btc_instrument)

    # Position entered on bar 11
    buy_fills = [f for f in result.fills if f.side == OrderSide.BUY]
    assert len(buy_fills) == 1
    assert buy_fills[0].bar_index == 11

    # Position must NOT have exited prematurely via trailing_stop before +1R
    exit_fills = [f for f in result.fills if f.side == OrderSide.SELL]
    assert len(exit_fills) == 0
    assert result.account.position.side == PositionSide.LONG
    assert result.account.position.trailing_stop_price is None


def test_conditional_trailing_stop_activates_at_1r_and_floors_at_breakeven(
    btc_instrument: InstrumentSpecification,
) -> None:
    """Invariant: At >= +1R, trailing stop activates and floors strictly at entry_price."""
    candles: list[NormalizedCandle] = []
    # Warmup
    for i in range(10):
        candles.append(_make_candle(i, "100.0", "101.0", "99.0", "100.0"))
    # Entry trigger at bar 10
    candles.append(_make_candle(10, "102.0", "105.0", "101.0", "104.0"))
    # Bar 11: BUY fills at open ~104.0. R ~ 4.0.
    # Bar 11: High spikes to 110.0 (>= 108.0, clears +1R!).
    # Trailing stop activates! Even with large k=5.0, candidate is floored at entry_price (~104.0).
    candles.append(_make_candle(11, "104.0", "110.0", "103.5", "107.0"))
    # Bar 12: Pullback intrabar drops to 102.0.
    # Stop is at breakeven (~104.0). Must trigger trailing_stop exit at breakeven floor!
    candles.append(_make_candle(12, "106.0", "107.0", "102.0", "103.0"))

    spec = build_ema_cross_spec(
        "btc_ema_trail_breakeven_test",
        uuid4(),
        uuid4(),
        fast_period=3,
        slow_period=5,
        atr_period=5,
        stop_atr_k=Decimal("2.0"),
        trail_atr_k=Decimal("5.0"),
    )
    sim = AuthoritativeSimulator()
    result = sim.run(spec, candles, btc_instrument)

    buy_fills = [f for f in result.fills if f.side == OrderSide.BUY]
    assert len(buy_fills) == 1
    assert buy_fills[0].bar_index == 11
    entry_px = buy_fills[0].price

    exit_fills = [f for f in result.fills if f.side == OrderSide.SELL]
    assert len(exit_fills) == 1
    assert exit_fills[0].bar_index == 12
    assert exit_fills[0].reason == "trailing_stop"
    # Exit price floored at or above entry price (accounting for adverse fill costs)
    assert exit_fills[0].price >= entry_px * Decimal("0.999")


def test_conditional_trailing_stop_monotonic_ratchet_past_1r(
    btc_instrument: InstrumentSpecification,
) -> None:
    """Invariant: Trailing stop ratchets strictly higher and protects accrued profit."""
    candles: list[NormalizedCandle] = []
    # Warmup
    for i in range(10):
        candles.append(_make_candle(i, "100.0", "101.0", "99.0", "100.0"))
    # Entry trigger at bar 10
    candles.append(_make_candle(10, "102.0", "105.0", "101.0", "104.0"))
    # Bar 11: BUY fills at open ~104.0. High 112.0 (>= 1R). Trailing stop active.
    candles.append(_make_candle(11, "104.0", "112.0", "104.0", "111.0"))
    # Bar 12: High expands to 120.0 -> Stop ratchets higher!
    candles.append(_make_candle(12, "111.0", "120.0", "111.0", "119.0"))
    # Bar 13: Consolidation candle: Low drops to 115.0, triggering stop above entry
    candles.append(_make_candle(13, "119.0", "119.0", "115.0", "116.0"))

    spec = build_ema_cross_spec(
        "btc_ema_trail_ratchet_test",
        uuid4(),
        uuid4(),
        fast_period=3,
        slow_period=5,
        atr_period=5,
        stop_atr_k=Decimal("2.0"),
        trail_atr_k=Decimal("1.0"),
    )
    sim = AuthoritativeSimulator()
    result = sim.run(spec, candles, btc_instrument)

    exit_fills = [f for f in result.fills if f.side == OrderSide.SELL]
    assert len(exit_fills) == 1
    assert exit_fills[0].reason == "trailing_stop"
    assert exit_fills[0].bar_index == 13
    # Locked in profit well above entry price
    assert exit_fills[0].price > Decimal("114.0")


def test_authoritative_simulator_sweep_break_execution(
    btc_instrument: InstrumentSpecification,
) -> None:
    """Invariant: Sweep & Break spec executes fills accurately through the simulator."""
    candles: list[NormalizedCandle] = []
    # Warmup bars
    for i in range(10):
        candles.append(_make_candle(i, "100.0", "101.0", "99.0", "100.0"))

    # Bar 10: Reference bar
    candles.append(_make_candle(10, "99.0", "102.0", "98.0", "101.0"))

    # Bar 11: Sweep & Break Long signal
    # Low=97 (< 98), High=103 (> 102), Open=98, Close=102.8
    # Range=6.0, Body=4.8 (80%), Close in top 30%
    candles.append(_make_candle(11, "98.0", "103.0", "97.0", "102.8"))

    # Bar 12: Next bar execution (BUY fill at bar 12 open ~102.8)
    candles.append(_make_candle(12, "102.8", "105.0", "102.5", "104.5"))

    # Bar 13: Continues upward
    candles.append(_make_candle(13, "104.5", "108.0", "104.0", "107.5"))

    spec = build_sweep_break_spec(
        strategy_key="btc_sweep_break_sim_test",
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        instruments=("BTC/USD",),
        timeframes=("H1",),
        int_len=2,
        atr_period=5,
        atr_min_mult=Decimal("0.5"),
        body_pct=Decimal("0.5"),
        close_pct=Decimal("0.3"),
        use_struct=False,
        use_mtf_bias=False,
        stop_atr_k=Decimal("2.0"),
        trail_atr_k=Decimal("2.0"),
    )

    sim = AuthoritativeSimulator()
    result = sim.run(spec, candles, btc_instrument)

    buy_fills = [f for f in result.fills if f.side == OrderSide.BUY]
    assert len(buy_fills) == 1
    assert buy_fills[0].bar_index == 12
    assert buy_fills[0].price >= Decimal("102.8")


def test_authoritative_simulator_take_profit_target_r(
    btc_instrument: InstrumentSpecification,
) -> None:
    """Invariant: Simulator exits long trade on intrabar take_profit target_r hit."""
    candles: list[NormalizedCandle] = []
    # Warmup bars
    for i in range(10):
        candles.append(_make_candle(i, "100.0", "101.0", "99.0", "100.0"))
    # Bar 10: Trigger EMA cross
    candles.append(_make_candle(10, "102.0", "105.0", "101.0", "104.0"))
    # Bar 11: BUY fills at open ~104.0. ATR is ~2.0, Stop k=2.0 -> initial risk ~4.0 (SL ~100.0)
    # Target R = 2.0 -> TP = 104.0 + 2 * 4.0 = 112.0
    candles.append(_make_candle(11, "104.0", "106.0", "103.0", "105.0"))
    # Bar 12: High expands to 115.0 (reaches and exceeds TP of ~112.0)
    candles.append(_make_candle(12, "105.0", "115.0", "104.5", "114.0"))

    base_spec = build_ema_cross_spec(
        "btc_ema_tp_test",
        uuid4(),
        uuid4(),
        fast_period=3,
        slow_period=5,
        atr_period=5,
        stop_atr_k=Decimal("2.0"),
    )
    # Inject target_r = 2.0 into exit spec
    spec_dict = base_spec.to_dict()
    spec_dict["exit"]["target_r"] = "2.0"
    spec = parse_strategy_spec(spec_dict)

    sim = AuthoritativeSimulator()
    result = sim.run(spec, candles, btc_instrument)

    exit_fills = [f for f in result.fills if f.side == OrderSide.SELL]
    assert len(exit_fills) == 1
    assert exit_fills[0].reason == "take_profit"
    assert exit_fills[0].order_type == OrderType.LIMIT
    assert exit_fills[0].bar_index == 12
    assert exit_fills[0].price >= Decimal("111.0")


def test_authoritative_simulator_pessimistic_tp_and_sl_intrabar(
    btc_instrument: InstrumentSpecification,
) -> None:
    """Invariant: Pessimistic intrabar execution prioritizes SL over TP if both hit in same bar."""
    candles: list[NormalizedCandle] = []
    for i in range(10):
        candles.append(_make_candle(i, "100.0", "101.0", "99.0", "100.0"))
    candles.append(_make_candle(10, "102.0", "105.0", "101.0", "104.0"))
    candles.append(_make_candle(11, "104.0", "106.0", "103.0", "105.0"))
    # Bar 12: Huge volatility candle reaching both TP (115.0) and SL (95.0)
    candles.append(_make_candle(12, "105.0", "116.0", "94.0", "105.0"))

    base_spec = build_ema_cross_spec(
        "btc_ema_pessimistic_test",
        uuid4(),
        uuid4(),
        fast_period=3,
        slow_period=5,
        atr_period=5,
        stop_atr_k=Decimal("2.0"),
    )
    spec_dict = base_spec.to_dict()
    spec_dict["exit"]["target_r"] = "2.0"
    spec = parse_strategy_spec(spec_dict)

    sim = AuthoritativeSimulator()
    result = sim.run(spec, candles, btc_instrument)

    exit_fills = [f for f in result.fills if f.side == OrderSide.SELL]
    assert len(exit_fills) == 1
    # Under pessimistic policy, stop is hit, not take-profit
    assert exit_fills[0].reason == "stop_loss"
    assert exit_fills[0].bar_index == 12


def test_authoritative_simulator_short_position_execution(
    btc_instrument: InstrumentSpecification,
) -> None:
    """Invariant: Short positions enter SELL, exit BUY, and compute inverted PnL."""
    candles: list[NormalizedCandle] = []
    for i in range(10):
        candles.append(_make_candle(i, "100.0", "101.0", "99.0", "100.0"))
    # Bar 10: trigger condition (fast crosses below slow)
    candles.append(_make_candle(10, "98.0", "99.0", "97.0", "97.0"))
    # Bar 11: enters SHORT at open=97.0, price falls
    candles.append(_make_candle(11, "97.0", "98.0", "95.0", "95.0"))
    # Bar 12: price drops to hit take-profit (e.g. 91.0)
    candles.append(_make_candle(12, "95.0", "95.5", "90.0", "91.0"))

    spec_dict = {
        "schema_version": "strategy-spec/2",
        "strategy_key": "btc_short_unit_test",
        "hypothesis_id": str(uuid4()),
        "hypothesis_lineage_id": str(uuid4()),
        "universe": {
            "instruments": ["BTC/USD"],
            "timeframes": ["H1"],
            "allowed_sides": ["short"],
        },
        "inputs": [
            {
                "id": "fast_ema",
                "feature": "ema@1.0.0",
                "series": "close",
                "params": {"period": "3"},
            },
            {
                "id": "slow_ema",
                "feature": "ema@1.0.0",
                "series": "close",
                "params": {"period": "5"},
            },
            {
                "id": "atr_val",
                "feature": "atr@1.0.0",
                "series": "close",
                "params": {"period": "5"},
            },
        ],
        "entry": {
            "condition": {
                "op": "cross_below",
                "a": "fast_ema",
                "b": "slow_ema",
                "lag": 0,
            },
            "filters": [],
        },
        "exit": {
            "signal": None,
            "stop": {
                "type": "atr_multiple",
                "k": "1.5",
                "atr_id": "atr_val",
            },
            "target_r": "2.0",
            "time_stop_bars": 24,
        },
        "execution": {
            "template": "standard_single_order@1",
            "intrabar_policy": "pessimistic",
        },
        "risk_and_sizing": {
            "sizing_model": "fixed_fractional@1",
            "risk_fraction": "0.01",
            "max_volume_participation_pct": "0.02",
        },
        "parameters": {
            "fast_period": "3",
            "slow_period": "5",
        },
    }
    spec = parse_strategy_spec(spec_dict)

    sim = AuthoritativeSimulator()
    result = sim.run(spec, candles, btc_instrument)

    assert len(result.fills) >= 2
    entry_fill = result.fills[0]
    assert entry_fill.side == OrderSide.SELL
    assert entry_fill.reason == "entry"

    exit_fill = result.fills[1]
    assert exit_fill.side == OrderSide.BUY
    assert exit_fill.reason in ("take_profit", "stop_loss", "time_stop")

    # In a short trade that exits lower, profit must be positive
    if exit_fill.reason == "take_profit":
        assert exit_fill.price < entry_fill.price
        assert result.metrics.net_pnl > Decimal("0")
        assert len(result.trade_returns) == 1
        assert result.trade_returns[0] > Decimal("0")
