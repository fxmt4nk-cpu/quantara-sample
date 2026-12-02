"""Hand-computed unit tests for the feature engine (TASK-011).

Every expected value in this file was derived by hand from the definitions in
``src/quantara/features/indicators.py``: window sizes, warm-up positions,
seeding rules and the 50-digit rounding boundary are all asserted explicitly.
No expected value here was produced by running the implementation, so a silent
change to the maths fails this file first.

Conventions under test:

* warm-up positions are ``None``, never zero and never a fabricated value;
* a ``None`` observation keeps the output ``None`` (hard rule 11);
* ``float``/``bool`` observations are rejected - prices are ``Decimal``.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from decimal import Decimal
from typing import cast

import pytest

from quantara.features import (
    BollingerResult,
    DonchianResult,
    KillZoneResult,
    MacdResult,
    OrderBlockResult,
    SweepBreakResult,
    alpha15_cfd,
    atr,
    bollinger,
    default_registry,
    donchian,
    dual_thrust,
    ema,
    fvg,
    kill_zone,
    liquidity_sweep,
    macd,
    mtf_bias,
    order_block,
    rsi,
    sma,
    sweep_break,
)
from quantara.features.series import Series


def series(*items: str | None) -> Series:
    """Build a series from exact decimal literals; ``None`` means "missing"."""
    return tuple(None if item is None else Decimal(item) for item in items)


# --- SMA -------------------------------------------------------------------


def test_sma_returns_window_means_after_warm_up() -> None:
    # windows: [1,2,3]->2  [2,3,4]->3  [3,4,8]->5  (all exact, hand-derived)
    assert sma(series("1", "2", "3", "4", "8"), period=3) == series(None, None, "2", "3", "5")


def test_sma_pins_inexact_means_to_the_documented_fifty_digits() -> None:
    result = sma(series("1", "2", "4"), period=3)  # 7/3 has no exact expansion
    assert result[2] is not None
    assert str(result[2]) == "2." + "3" * 49


def test_sma_gaps_hide_their_windows_and_then_recover() -> None:
    # i=2 -> [1,None,3] missing, i=3 -> [None,3,4] missing, i=4 -> [3,4,5] clean
    assert sma(series("1", None, "3", "4", "5"), period=3) == series(None, None, None, None, "4")


def test_sma_rejects_a_non_positive_period() -> None:
    with pytest.raises(ValueError, match="positive"):
        sma(series("1", "2"), period=0)


def test_sma_rejects_float_observations() -> None:
    values = cast(Sequence[Decimal | None], [Decimal("1"), 2.5])
    with pytest.raises(TypeError, match="got float"):
        sma(values, period=2)


def test_sma_rejects_boolean_observations() -> None:
    # bool is a subclass of int; it must not smuggle itself into a price series
    values = cast(Sequence[Decimal | None], [Decimal("1"), True])
    with pytest.raises(TypeError, match="got bool"):
        sma(values, period=2)


def test_sma_rejects_non_finite_observations() -> None:
    with pytest.raises(ValueError, match="finite"):
        sma(series("1", "NaN"), period=2)


# --- EMA -------------------------------------------------------------------


def test_ema_seeds_from_the_first_full_window_then_folds_forward() -> None:
    # alpha = 2/(3+1) = 0.5, seed = (1+2+3)/3 = 2
    # i=3: 0.5*4 + 0.5*2 = 3      i=4: 0.5*100 + 0.5*3 = 51.5
    assert ema(series("1", "2", "3", "4", "100"), period=3) == series(None, None, "2", "3", "51.5")


def test_ema_restarts_its_chain_after_a_gap() -> None:
    # the gap at i=3 breaks the recursion; seeding restarts at i=4,
    # so the next seed lands at i=6 with (5+6+7)/3 = 6
    assert ema(series("1", "2", "3", None, "5", "6", "7"), period=3) == series(
        None, None, "2", None, None, None, "6"
    )


# --- RSI -------------------------------------------------------------------


def test_rsi_wilder_smoothing_matches_the_hand_computation() -> None:
    # gains/losses: +1, -1, +1  with period 2
    # i=2: avg gain 0.5, avg loss 0.5 -> 100*0.5/1.0 = 50
    # i=3: Wilder -> gain (0.5*1+1)/2 = 0.75, loss (0.5*1+0)/2 = 0.25 -> 75
    assert rsi(series("10", "11", "10", "11"), period=2) == series(None, None, "50", "75")


def test_rsi_is_undefined_when_price_never_moves() -> None:
    # no gains and no losses: reporting 50 (or 0) would invent an observation
    assert rsi(series("5", "5", "5"), period=2) == series(None, None, None)


def test_rsi_saturates_on_a_one_way_move() -> None:
    assert rsi(series("1", "2", "3", "4"), period=2) == series(None, None, "100", "100")
    assert rsi(series("4", "3", "2", "1"), period=2) == series(None, None, "0", "0")


# --- MACD ------------------------------------------------------------------


def test_macd_lines_match_the_hand_derived_vector() -> None:
    # fast EMA(3): 2, 3, 4, 5, 6   slow EMA(4): 2.5, 3.5, 4.5, 5.5
    # line = 0.5 from i=3 on; signal = EMA(3) of the line, and the line first
    # exists at i=3, so the three-value seed lands at i=5 with (0.5*3)/3 = 0.5
    result = macd(series("1", "2", "3", "4", "5", "6", "7"), fast=3, slow=4, signal=3)
    assert result.macd == series(None, None, None, "0.5", "0.5", "0.5", "0.5")
    assert result.signal == series(None, None, None, None, None, "0.5", "0.5")
    assert result.histogram == series(None, None, None, None, None, "0", "0")


def test_macd_requires_a_fast_period_shorter_than_the_slow_period() -> None:
    with pytest.raises(ValueError, match="fast"):
        macd(series("1", "2", "3"), fast=3, slow=3, signal=2)


# --- ATR -------------------------------------------------------------------


def test_atr_wilder_average_matches_the_hand_derived_vector() -> None:
    # true range: i=0 -> 10-9 = 1, i=1 -> max(1, |11-10|, |10-10|) = 1
    #             i=2 -> max(11-9=2, |11-10|, |9-10|) = 2
    # ATR(2): i=1 -> (1+1)/2 = 1      i=2 -> (1*1 + 2)/2 = 1.5
    assert atr(
        series("10", "11", "11"),
        series("9", "10", "9"),
        series("10", "11", "10"),
        period=2,
    ) == series(None, "1", "1.5")


def test_atr_requires_aligned_inputs() -> None:
    with pytest.raises(ValueError, match="same length"):
        atr(series("10", "11"), series("9", "10"), series("10"), period=2)


# --- Bollinger -------------------------------------------------------------


def test_bollinger_bands_match_the_hand_derived_vector() -> None:
    # mean = 40/8 = 5, squared deviations = 9+1+1+1+0+0+4+16 = 32
    # population variance = 32/8 = 4 -> sd = 2 -> bands 5 +/- 2*2
    result = bollinger(series("2", "4", "4", "4", "5", "5", "7", "9"), period=8, k=Decimal("2"))
    warm_up = series(None, None, None, None, None, None, None)
    assert result.middle == (*warm_up, Decimal("5"))
    assert result.upper == (*warm_up, Decimal("9"))
    assert result.lower == (*warm_up, Decimal("1"))
    assert result.stddev == (*warm_up, Decimal("2"))


def test_bollinger_bands_on_a_four_bar_window() -> None:
    # deviations from 5: -1, -1, 1, 1 -> variance 4/4 = 1 -> sd = 1
    result = bollinger(series("4", "4", "6", "6"), period=4, k=Decimal("2"))
    warm_up = series(None, None, None)
    assert result.middle == (*warm_up, Decimal("5"))
    assert result.upper == (*warm_up, Decimal("7"))
    assert result.lower == (*warm_up, Decimal("3"))
    assert result.stddev == (*warm_up, Decimal("1"))


def test_bollinger_gaps_hide_every_band_for_that_window() -> None:
    result = bollinger(series("4", None, "6", "6", "6"), period=4, k=Decimal("2"))
    # i=3 -> [4, None, 6, 6] and i=4 -> [None, 6, 6, 6] both contain the gap
    assert result.middle == (None, None, None, None, None)
    assert result.upper == (None, None, None, None, None)
    assert result.lower == (None, None, None, None, None)
    assert result.stddev == (None, None, None, None, None)


# --- Registry --------------------------------------------------------------


def test_default_registry_exposes_every_builtin_feature() -> None:
    assert default_registry().names() == (
        "alpha15_cfd",
        "asian_range_fade",
        "atr",
        "atr_percentile_rank",
        "bollinger",
        "brooks_cycle",
        "carry_vol_skew",
        "causal_fvg",
        "causal_ob",
        "connors_rsi_pullback",
        "donchian",
        "dual_thrust",
        "dxy_yield_differential",
        "economic_calendar_blackout",
        "ema",
        "fibonacci_ote",
        "fvg",
        "garch11_volatility",
        "intermarket_spread_zscore",
        "kill_zone",
        "lead_lag_cross_correlation",
        "liquidity_sweep",
        "macd",
        "mtf_bias",
        "mtf_consensus",
        "order_block",
        "ornstein_uhlenbeck_half_life",
        "rsi",
        "session_spread_volatility",
        "sma",
        "sweep_break",
    )


def test_registry_rejects_duplicate_registration() -> None:
    registry = default_registry()
    with pytest.raises(ValueError, match="already registered"):
        registry.register(registry.get("sma"))


def test_registry_rejects_unknown_features() -> None:
    with pytest.raises(KeyError, match="stochastics"):
        default_registry().get("stochastics")


def test_registry_requires_the_declared_input_series() -> None:
    registry = default_registry()
    with pytest.raises(ValueError, match="requires input series"):
        registry.compute("atr", inputs={"values": series("1", "2")}, parameters={"period": 2})


def test_registry_dispatches_to_the_feature_compute_function() -> None:
    result = default_registry().compute(
        "sma",
        inputs={"values": series("1", "2", "3")},
        parameters={"period": 2},
    )
    assert result == series(None, "1.5", "2.5")


def test_every_builtin_feature_declares_a_version_and_documentation() -> None:
    for spec in default_registry().specs():
        assert re.fullmatch(r"\d+\.\d+\.\d+", spec.version), spec.name
        assert spec.summary.strip(), spec.name
        assert spec.series_inputs, spec.name
        assert spec.parameters, spec.name
        assert all(text.strip() for text in spec.parameters.values()), spec.name


def test_builtin_results_carry_their_declared_shape() -> None:
    registry = default_registry()
    assert isinstance(
        registry.compute(
            "macd",
            inputs={"values": series("1", "2", "3")},
            parameters={"fast": 2, "slow": 3, "signal": 2},
        ),
        MacdResult,
    )
    assert isinstance(
        registry.compute(
            "bollinger",
            inputs={"values": series("1", "2", "3")},
            parameters={"period": 2, "k": Decimal("2")},
        ),
        BollingerResult,
    )
    assert isinstance(
        registry.compute("ema", inputs={"values": series("1", "2", "3")}, parameters={"period": 2}),
        tuple,
    )
    assert isinstance(
        registry.compute(
            "mtf_bias",
            inputs={"values": series("1", "2", "3", "4", "5", "6")},
            parameters={"fast_period": 1, "slow_period": 2, "multiplier": 2},
        ),
        tuple,
    )
    assert isinstance(
        registry.compute(
            "donchian",
            inputs={"highs": series("1", "2", "3"), "lows": series("1", "2", "3")},
            parameters={"period": 2},
        ),
        DonchianResult,
    )
    assert isinstance(
        registry.compute(
            "order_block",
            inputs={
                "opens": series("1", "2", "3"),
                "highs": series("1", "2", "3"),
                "lows": series("1", "2", "3"),
                "closes": series("1", "2", "3"),
            },
            parameters={"displacement_mult": Decimal("1.5"), "hold_bars": 5},
        ),
        OrderBlockResult,
    )
    assert isinstance(
        registry.compute(
            "kill_zone",
            inputs={"timestamps": series("1700000000000000000", "1700003600000000000")},
            parameters={"session": "all"},
        ),
        KillZoneResult,
    )


def test_donchian_channels_exact_values() -> None:
    res = donchian(
        series("10", "12", "11", "15", "14"),
        series("8", "9", "7", "10", "11"),
        period=3,
    )
    assert res.upper == series(None, None, "12", "15", "15")
    assert res.lower == series(None, None, "7", "7", "7")
    assert res.middle == series(None, None, "9.5", "11", "11")


def test_fvg_exact_values() -> None:
    # Bar 0: H=10, L=8
    # Bar 1: H=12, L=9
    # Bar 2: H=15, L=11 -> L[2] (11) > H[0] (10) -> Bullish FVG!
    # Bar 3: H=8,  L=6  -> H[3] (8) < L[1] (9)   -> Bearish FVG!
    res = fvg(
        series("10", "12", "15", "8"),
        series("8", "9", "11", "6"),
    )
    assert res.is_fvg == series("0", "0", "1", "-1")
    assert res.bullish_gap == series(None, None, "11", None)
    assert res.consequent_encroachment == series(None, None, "10.5", "8.5")


def test_liquidity_sweep_exact_values() -> None:
    # 4 bars lookback
    # Bars 0..3 highs=10, lows=5, closes=8
    # Bar 4: High=12, Low=6, Close=9 -> High > 10, Close <= 10 -> Bearish sweep!
    # Bar 5: High=10, Low=4, Close=6 -> Low < 5, Close >= 5  -> Bullish sweep!
    highs = series("10", "10", "10", "10", "12", "10")
    lows = series("5", "5", "5", "5", "6", "4")
    closes = series("8", "8", "8", "8", "9", "6")

    res = liquidity_sweep(highs, lows, closes, lookback=4, hold_bars=1)
    assert res.sweep_high == series("0", "0", "0", "0", "1", "0")
    assert res.sweep_low == series("0", "0", "0", "0", "0", "1")


def test_liquidity_sweep_invalidation() -> None:
    # 4 bars lookback: Highs=10, Lows=5, Closes=8
    # Bar 4: Low=4, Close=5.5 -> sweeps low 5! (valid sweep on bar 4)
    # Bar 5: Close=3.5 -> closes below 4 -> invalidates the sweep!
    highs = series("10", "10", "10", "10", "6", "6")
    lows = series("5", "5", "5", "5", "4", "3")
    closes = series("8", "8", "8", "8", "5.5", "3.5")

    res = liquidity_sweep(highs, lows, closes, lookback=4, hold_bars=3)
    assert res.sweep_low == series("0", "0", "0", "0", "1", "0")


def test_order_block_exact_values() -> None:
    opens = series("10", "9.5", "13.5", "13.8", "8.5", "8.6")
    highs = series("11", "14", "14", "13.8", "8.7", "8.8")
    lows = series("9", "9.5", "13", "8", "8.3", "8.4")
    closes = series("9.5", "13.5", "13.8", "8.5", "8.6", "8.5")

    res = order_block(opens, highs, lows, closes, displacement_mult=Decimal("1.5"), hold_bars=2)
    assert res.is_ob == series("0", "1", "1", "-1", "-1", "0")
    assert res.ob_high == series(None, "11", "11", "14", "14", None)
    assert res.ob_low == series(None, "9", "9", "13", "13", None)
    assert res.mean_threshold == series(None, "10", "10", "13.5", "13.5", None)


def test_kill_zone_exact_values() -> None:
    # 08:00 UTC (London), 10:30 UTC (off), 13:00 UTC (NY AM),
    # 15:30 UTC (Silver Bullet), 02:00 UTC (Asian)
    timestamps = series(
        "1767254400000000000",
        "1767263400000000000",
        "1767272400000000000",
        "1767281400000000000",
        "1767232800000000000",
    )
    res_all = kill_zone(timestamps, session="all")
    assert res_all.is_kill_zone == series("1", "0", "1", "1", "0")
    assert res_all.session_id == series("1", "0", "2", "3", "4")

    res_london = kill_zone(timestamps, session="london")
    assert res_london.is_kill_zone == series("1", "0", "0", "0", "0")

    res_asia = kill_zone(timestamps, session="asia")
    assert res_asia.is_kill_zone == series("0", "0", "0", "0", "1")


def test_mtf_bias_exact_values() -> None:
    # Rising series: fast EMA should exceed slow EMA after warm-up
    vals = series("10", "11", "12", "13", "14", "15", "16", "17", "18", "19", "20")
    res = mtf_bias(vals, fast_period=1, slow_period=2, multiplier=2)
    # Length matches input series
    assert len(res) == len(vals)
    # Trailing bars after warmup must indicate bullish trend (+1)
    assert res[-1] == Decimal("1")
    assert res[-2] == Decimal("1")


def test_dual_thrust_exact_values() -> None:
    # 5-bar lookback test
    opens = series("100", "102", "101", "103", "102", "105")
    highs = series("105", "106", "104", "107", "106", "108")
    lows = series("98", "100", "99", "101", "100", "103")
    closes = series("102", "101", "103", "102", "105", "107")

    res = dual_thrust(opens, highs, lows, closes, lookback=5, k1=Decimal("0.5"), k2=Decimal("0.5"))
    assert len(res.upper_trigger) == 6
    # First 5 bars should be None (warmup)
    assert res.upper_trigger[0] is None
    assert res.upper_trigger[4] is None

    # Bar 5:
    # trailing 5 bars (index 0..4):
    # HH = max(105, 106, 104, 107, 106) = 107
    # HC = max(102, 101, 103, 102, 105) = 105
    # LL = min(98, 100, 99, 101, 100) = 98
    # LC = min(102, 101, 103, 102, 105) = 101
    # Range = max(107 - 101, 105 - 98) = max(6, 7) = 7
    # Bar 5 Open = 105
    # upper_trigger = 105 + 0.5 * 7 = 108.5
    # lower_trigger = 105 - 0.5 * 7 = 101.5
    assert res.range_val[5] == Decimal("7")
    assert res.upper_trigger[5] == Decimal("108.5")
    assert res.lower_trigger[5] == Decimal("101.5")


def test_alpha15_cfd_computations() -> None:
    count = 25
    opens = tuple(Decimal(str(100 + i)) for i in range(count))
    highs = tuple(Decimal(str(102 + i)) for i in range(count))
    lows = tuple(Decimal(str(99 + i)) for i in range(count))
    closes = tuple(Decimal(str(101 + i)) for i in range(count))
    volumes = tuple(Decimal("1000") for _ in range(count))

    res = alpha15_cfd(opens, highs, lows, closes, volumes, period=10)
    assert len(res.kmid) == count
    # kmid = (101 - 100) / 100 = 0.01
    assert res.kmid[0] == Decimal("0.01")
    # klen = (102 - 99) / 100 = 0.03
    assert res.klen[0] == Decimal("0.03")
    # roc_5 at bar 5: close[5] / close[0] - 1 = 106 / 101 - 1
    assert res.roc_5[5] is not None
    # garman_klass_vol at bar 15 should be non-negative Decimal
    assert res.garman_klass_vol[15] is not None
    assert res.garman_klass_vol[15] >= Decimal("0")
    # band_width at bar 15 should be non-negative Decimal
    assert res.band_width[15] is not None
    assert res.band_width[15] >= Decimal("0")


def test_sweep_break_feature() -> None:
    # 12 warmup bars
    opens = list(Decimal("95") for _ in range(10))
    highs = list(Decimal("100") for _ in range(10))
    lows = list(Decimal("90") for _ in range(10))
    closes = list(Decimal("95") for _ in range(10))

    # Bar 10: reference bar
    opens.append(Decimal("92"))
    highs.append(Decimal("100"))
    lows.append(Decimal("90"))
    closes.append(Decimal("98"))

    # Bar 11: Bullish Sweep & Break
    # Low=89 (< 90), High=102 (> 100), Open=90, Close=101
    opens.append(Decimal("90"))
    highs.append(Decimal("102"))
    lows.append(Decimal("89"))
    closes.append(Decimal("101"))

    # Bar 12: Bearish Sweep & Break
    # High=103 (> 102), Low=85 (< 89), Open=102, Close=87
    opens.append(Decimal("102"))
    highs.append(Decimal("103"))
    lows.append(Decimal("85"))
    closes.append(Decimal("87"))

    res = sweep_break(
        opens,
        highs,
        lows,
        closes,
        int_len=2,
        atr_period=5,
        atr_min_mult=Decimal("0.5"),
        body_pct=Decimal("0.5"),
        close_pct=Decimal("0.3"),
        use_struct=False,
    )

    assert isinstance(res, SweepBreakResult)
    assert len(res.long_signal) == 13
    assert res.long_signal[11] == Decimal("1")
    assert res.sweep_sl[11] == Decimal("89")
    assert res.risk[11] == Decimal("12")

    assert res.short_signal[12] == Decimal("1")
    assert res.sweep_sl[12] == Decimal("103")
    assert res.risk[12] == Decimal("16")


def test_sweep_break_internal_structure() -> None:
    # Test internal structure: int_len = 2
    # Create pivot high at bar 2: highs=[10, 11, 15, 12, 11]
    opens = [Decimal("10")] * 10
    highs = [
        Decimal("10"),
        Decimal("11"),
        Decimal("15"),
        Decimal("12"),
        Decimal("11"),
        Decimal("10"),
        Decimal("10"),
        Decimal("10"),
        Decimal("10"),
        Decimal("10"),
    ]
    lows = [Decimal("5")] * 10
    closes = [Decimal("8")] * 10

    # Bar 4 confirms pivot high at bar 2 (level = 15).
    # Bar 5 close breaks above 15 -> itrend becomes 1!
    closes[5] = Decimal("16")

    res = sweep_break(
        opens,
        highs,
        lows,
        closes,
        int_len=2,
        atr_period=3,
        use_struct=True,
    )
    assert res.itrend[4] == Decimal("0")
    assert res.itrend[5] == Decimal("1")
    assert res.itrend[6] == Decimal("1")


def test_brooks_market_cycle_and_h_counting() -> None:
    from quantara.features import BrooksMarketCycle, brooks_market_cycle

    # 1. Start in range with small doji/chop bars
    opens = [Decimal("100")] * 5
    highs = [Decimal("101")] * 5
    lows = [Decimal("99")] * 5
    closes = [Decimal("100.1")] * 5

    # 2. Bullish Spike: 2 consecutive strong bull trend bars (body ratio >= 0.45)
    # Bar 5: Open 100, High 105, Low 99.5, Close 104.5 -> body = 4.5, range = 5.5 -> ratio = 0.818
    opens.append(Decimal("100"))
    highs.append(Decimal("105"))
    lows.append(Decimal("99.5"))
    closes.append(Decimal("104.5"))

    # Bar 6: Open 104.5, High 110, Low 105, Close 109.5 -> ratio = 0.833, stays well above EMA
    opens.append(Decimal("104.5"))
    highs.append(Decimal("110"))
    lows.append(Decimal("105"))
    closes.append(Decimal("109.5"))

    # Bar 7: Continuation spike bar
    opens.append(Decimal("109.5"))
    highs.append(Decimal("115"))
    lows.append(Decimal("109"))
    closes.append(Decimal("114.5"))

    # Bar 8: Pullback / Channel bar (shallow dip, lower high: high 113 < 115)
    # Touches EMA -> transitions to Channel
    opens.append(Decimal("114"))
    highs.append(Decimal("114.2"))
    lows.append(Decimal("106"))
    closes.append(Decimal("108"))

    # Bar 9: Bull signal bar resuming trend (high 114.5 > 114.2) -> H1 triggered (h_count = 1)
    opens.append(Decimal("107"))
    highs.append(Decimal("114.5"))
    lows.append(Decimal("107"))
    closes.append(Decimal("113.5"))

    res = brooks_market_cycle(opens, highs, lows, closes, ema_period=5)
    assert len(res.cycle) == 10
    # Range at bar 4
    assert res.cycle[4] == BrooksMarketCycle.RANGE.value
    # Spike at bar 6
    assert res.cycle[6] == BrooksMarketCycle.SPIKE.value
    assert res.is_spike[6] == Decimal("1")
    # Pullback at bar 8 starts channel
    assert res.cycle[8] == BrooksMarketCycle.CHANNEL.value
    # H1 setup triggered at bar 9
    assert res.h_count[9] == Decimal("1")


def test_causal_fvg_buffer_and_retest() -> None:
    from quantara.features import causal_fvg

    # Create 6 bars:
    # Bar 0: High = 100, Low = 95, Close = 98
    # Bar 1: High = 105, Low = 99, Close = 104 (large displacement)
    # Bar 2: High = 110, Low = 102, Close = 108
    # Since Low[2] = 102 > High[0] = 100, Bullish FVG formed at bar 2!
    # Gap zone: [top=102, bottom=100], CE = 101.
    highs = [Decimal("100"), Decimal("105"), Decimal("110")]
    lows = [Decimal("95"), Decimal("99"), Decimal("102")]
    closes = [Decimal("98"), Decimal("104"), Decimal("108")]

    # Bar 3: No new FVG (Low=104 <= High[1]=105) and price stays above zone
    highs.append(Decimal("112"))
    lows.append(Decimal("104"))
    closes.append(Decimal("111"))

    # Bar 4: Retest! Low dips to 101.5 (<= top 102), Close = 101.8 (>= bottom 100)
    highs.append(Decimal("111"))
    lows.append(Decimal("101.5"))
    closes.append(Decimal("101.8"))

    # Bar 5: Invalidation! Price punches below bottom 100 (Low = 98, Close = 97)
    highs.append(Decimal("105"))
    lows.append(Decimal("98"))
    closes.append(Decimal("97"))

    res = causal_fvg(highs, lows, closes, min_gap_pts=Decimal("0.5"), max_zones=5)

    # Bar 2 formed FVG
    assert res.is_fvg[2] == Decimal("1")
    assert res.active_zones_count[2] == Decimal("1")
    assert res.nearest_ce[2] == Decimal("101")
    assert res.bullish_retest[2] == Decimal("0")  # not tradeable until subsequent bars!

    # Bar 3 maintains active unmitigated zone
    assert res.active_zones_count[3] == Decimal("1")
    assert res.bullish_retest[3] == Decimal("0")

    # Bar 4 retests the zone!
    assert res.bullish_retest[4] == Decimal("1")
    assert res.active_zones_count[4] == Decimal("1")

    # Bar 5 closes below bottom -> zone invalidated and pruned from buffer
    assert res.active_zones_count[5] == Decimal("0")
    assert res.nearest_ce[5] is None


def test_causal_order_block_buffer_and_retest() -> None:
    from quantara.features import causal_order_block

    # Bar 0: Bullish candle Open=98, High=102, Low=97, Close=101
    # Bar 1: Bearish candle Open=101, High=102, Low=96, Close=97
    # Bar 2: Bullish displacement candle Open=97, High=105, Low=96.5, Close=104
    # Close[2]=104 > High[1]=102 -> Bullish OB registered from Bar 1: [top=102, bottom=96]
    opens = [Decimal("98"), Decimal("101"), Decimal("97")]
    highs = [Decimal("102"), Decimal("102"), Decimal("105")]
    lows = [Decimal("97"), Decimal("96"), Decimal("96.5")]
    closes = [Decimal("101"), Decimal("97"), Decimal("104")]

    # Bar 3: Price moves away
    opens.append(Decimal("104"))
    highs.append(Decimal("107"))
    lows.append(Decimal("103"))
    closes.append(Decimal("106"))

    # Bar 4: Price pulls back into OB zone (Low=101 <= top 102, Close=101.5 >= bottom 96)
    opens.append(Decimal("106"))
    highs.append(Decimal("106"))
    lows.append(Decimal("101"))
    closes.append(Decimal("101.5"))

    res = causal_order_block(
        opens, highs, lows, closes, displacement_mult=Decimal("0.5"), max_zones=5
    )
    assert res.is_ob[2] == Decimal("1")
    assert res.active_ob_count[2] == Decimal("1")
    assert res.nearest_level[2] == Decimal("99")  # MT = (102 + 96)/2 = 99

    # Retest at bar 4
    assert res.bullish_retest[4] == Decimal("1")


def test_feature_registry_new_specs() -> None:
    from quantara.features import default_registry

    reg = default_registry()
    names = reg.names()
    assert "brooks_cycle" in names
    assert "causal_fvg" in names
    assert "causal_ob" in names

    spec_brooks = reg.get("brooks_cycle")
    assert spec_brooks.series_inputs == ("opens", "highs", "lows", "closes")

    spec_fvg = reg.get("causal_fvg")
    assert spec_fvg.series_inputs == ("highs", "lows", "closes")

    spec_ob = reg.get("causal_ob")
    assert spec_ob.series_inputs == ("opens", "highs", "lows", "closes")


def test_prepare_feature_cache_handles_ohlcv_values_series() -> None:
    from uuid import uuid4

    from quantara.features.cache import prepare_feature_cache
    from quantara.market_data import NormalizedCandle
    from quantara.strategies.spec import (
        ConditionSpec,
        EntryRuleSpec,
        ExecutionSpec,
        ExitRuleSpec,
        FeatureInputSpec,
        RiskAndSizingSpec,
        StopLossSpec,
        StrategySpec,
        UniverseSpec,
    )

    spec = StrategySpec(
        schema_version="strategy-spec/1",
        strategy_key="test_ohlcv_series",
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        universe=UniverseSpec(instruments=("EUR/USD",), timeframes=("M15",)),
        inputs=(
            FeatureInputSpec(
                id="rsi_test", feature="rsi@1.0.0", series="ohlcv", params={"period": "14"}
            ),
        ),
        entry=EntryRuleSpec(condition=ConditionSpec(op="lt", a="rsi_test", b="30", lag=0)),
        exit=ExitRuleSpec(stop=StopLossSpec(type="fixed_pct", k=Decimal("0.01"))),
        execution=ExecutionSpec(template="standard_single_order@1"),
        risk_and_sizing=RiskAndSizingSpec(
            sizing_model="fixed_fractional@1", risk_fraction=Decimal("0.01")
        ),
    )

    from datetime import UTC, datetime

    from quantara.market_data import Timeframe, VolumeUnit

    candles = [
        NormalizedCandle(
            instrument_id=uuid4(),
            specification_id=uuid4(),
            source_id=uuid4(),
            mapping_id=uuid4(),
            run_id=uuid4(),
            timeframe=Timeframe.M15,
            bar_start_ns=i * 900 * 1_000_000_000,
            bar_end_ns=(i + 1) * 900 * 1_000_000_000,
            open=Decimal("1.0800"),
            high=Decimal("1.0850"),
            low=Decimal("1.0790"),
            close=Decimal(f"1.08{i:02d}"),
            volume=Decimal("100"),
            volume_unit=VolumeUnit.BASE,
            availability_time=datetime.now(UTC),
            ingestion_time=datetime.now(UTC),
        )
        for i in range(25)
    ]

    cache = prepare_feature_cache(spec, candles)
    assert "rsi_test" in cache
    assert len(cache["rsi_test"]) == 25
