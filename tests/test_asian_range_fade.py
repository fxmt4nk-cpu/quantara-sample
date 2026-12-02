"""Unit tests for Asian Range Limit Fade (ARLF) technical feature (ADR-12, ADR-14)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from quantara.features.indicators import AsianRangeFadeResult, asian_range_fade
from quantara.features.registry import default_registry


def test_asian_range_fade_feature_registered() -> None:
    """Ensure asian_range_fade is registered in default_registry."""
    reg = default_registry()
    assert "asian_range_fade" in reg.names()
    spec = reg.get("asian_range_fade")
    assert spec.name == "asian_range_fade"
    assert "timestamps" in spec.series_inputs


def test_asian_range_fade_calculation() -> None:
    """Test 2-tier limit fade levels and session boundaries."""
    # 24 M15 bars covering one day (00:00 to 23:45 UTC on 2026-10-31)
    base_dt = datetime(2026, 10, 31, 0, 0, tzinfo=UTC)
    timestamps = [int((base_dt.timestamp() + i * 3600) * 1000) for i in range(24)]

    # Asian session: 00:00 to 07:00 (hours 0..7) -> Range High = 2700.0, Low = 2680.0
    # Post-session: sell limit 1 = 2700 + 5.0 = 2705.0, buy limit 1 = 2680 - 5.0 = 2675.0
    highs: list[Decimal | None] = []
    lows: list[Decimal | None] = []
    closes: list[Decimal | None] = []

    for i in range(24):
        if i < 8:
            # In Asian session: high touches 2700 at i=4, low touches 2680 at i=2
            high_val = Decimal("2700.0") if i == 4 else Decimal("2695.0")
            low_val = Decimal("2680.0") if i == 2 else Decimal("2685.0")
            close_val = Decimal("2690.0")
        elif i == 10:
            # Post Asian (10:00 UTC): spikes up to 2706.0 -> triggers SELL L1 (2705.0)!
            high_val = Decimal("2706.0")
            low_val = Decimal("2695.0")
            close_val = Decimal("2702.0")
        elif i == 12:
            # Post Asian (12:00 UTC): drops down to 2674.0 -> triggers BUY L1 (2675.0)!
            high_val = Decimal("2690.0")
            low_val = Decimal("2674.0")
            close_val = Decimal("2678.0")
        else:
            high_val = Decimal("2698.0")
            low_val = Decimal("2685.0")
            close_val = Decimal("2690.0")

        highs.append(high_val)
        lows.append(low_val)
        closes.append(close_val)

    res: AsianRangeFadeResult = asian_range_fade(
        timestamps=timestamps,
        highs=highs,
        lows=lows,
        closes=closes,
        pip_size=Decimal("0.1"),
        off1=Decimal("50.0"),
        off2=Decimal("100.0"),
        sl_pips=Decimal("50.0"),
        rr_mult=Decimal("2.0"),
    )

    # In Asian session: no triggers
    for i in range(8):
        assert res.long_signal[i] == Decimal("0")
        assert res.short_signal[i] == Decimal("0")

    # Frozen Asian range after session close
    assert res.asian_high[8] == Decimal("2700.0")
    assert res.asian_low[8] == Decimal("2680.0")

    # Levels
    assert res.sell_l1[8] == Decimal("2705.0")  # 2700 + 5.0
    assert res.buy_l1[8] == Decimal("2675.0")  # 2680 - 5.0

    # Triggers
    assert res.short_signal[10] == Decimal("1")  # High touched 2706 >= 2705
    assert res.long_signal[12] == Decimal("1")  # Low touched 2674 <= 2675


def test_prepare_feature_cache_arlf() -> None:
    """Ensure prepare_feature_cache correctly unpacks AsianRangeFadeResult."""
    import json
    from pathlib import Path

    from quantara.factory.data_feed import load_market_candles
    from quantara.features.cache import prepare_feature_cache
    from quantara.strategies.spec import parse_strategy_spec

    spec_data = json.loads(Path("src/quantara/strategies/specs/arlf_xauusd_long.json").read_text())
    spec = parse_strategy_spec(spec_data)
    candles, _ = load_market_candles("XAU/USD", count=50, holdout_ratio=0.1)

    cache = prepare_feature_cache(spec, candles)
    assert "arlf_val.long_signal" in cache
    assert "arlf_val.short_signal" in cache
    assert "arlf_val.asian_high" in cache
    assert "arlf_val.asian_low" in cache
    assert len(cache["arlf_val.long_signal"]) == len(candles)
