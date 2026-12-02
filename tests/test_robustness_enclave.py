"""Unit tests for Parameter Plateau Stress and Placebo Shuffler (Gates B & C)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch
from uuid import uuid4

from quantara.control.discord_transport import DiscordTransport
from quantara.market_data import (
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    Timeframe,
    VolumeUnit,
)
from quantara.strategies.templates import build_ema_cross_spec
from quantara.validation.neighborhood import (
    evaluate_multi_parameter_plateau,
)
from quantara.validation.placebo import evaluate_placebo_suite


def _make_test_candles(count: int = 120) -> list[NormalizedCandle]:
    candles = []
    base_dt = datetime(2026, 1, 1, 8, 0, tzinfo=UTC)
    price = Decimal("150.0")

    for i in range(count):
        if (i // 6) % 2 == 0:
            price += Decimal("0.50")
        else:
            price -= Decimal("0.25")

        bar_start = base_dt + timedelta(minutes=5 * i)
        bar_end = bar_start + timedelta(minutes=5)

        c = NormalizedCandle(
            instrument_id="USD/JPY",
            specification_id="SPEC-1",
            source_id="SRC-1",
            mapping_id="MAP-1",
            run_id="RUN-1",
            timeframe=Timeframe.M5,
            bar_start_ns=int(bar_start.timestamp() * 1_000_000_000),
            bar_end_ns=int(bar_end.timestamp() * 1_000_000_000),
            open=price,
            high=price + Decimal("0.30"),
            low=price - Decimal("0.20"),
            close=price + Decimal("0.10"),
            volume=Decimal("100"),
            volume_unit=VolumeUnit.CONTRACT,
            availability_time=bar_end,
            ingestion_time=bar_end,
        )
        candles.append(c)
    return candles


def test_evaluate_multi_parameter_plateau():
    candles = _make_test_candles(60)
    inst = InstrumentSpecification(
        venue="VANTAGE",
        product_type=ProductType.FOREX,
        base="USD",
        quote="JPY",
    )
    spec = build_ema_cross_spec(
        "test_strat",
        uuid4(),
        uuid4(),
        ("USD/JPY",),
        timeframes=("M5",),
        fast_period=8,
        slow_period=20,
    )

    results = evaluate_multi_parameter_plateau(spec, candles, inst)
    assert len(results) >= 1
    # Check that plateau results contain tested values and drops
    for r in results:
        assert r.parameter_name != ""
        assert len(r.tested_values) > 0
        assert r.cliff_drop_pct >= Decimal("0")


def test_evaluate_placebo_suite_statistical_properties():
    candles = _make_test_candles(60)
    inst = InstrumentSpecification(
        venue="VANTAGE",
        product_type=ProductType.FOREX,
        base="USD",
        quote="JPY",
    )
    spec = build_ema_cross_spec(
        "test_placebo_strat",
        uuid4(),
        uuid4(),
        ("USD/JPY",),
        timeframes=("M5",),
        fast_period=6,
        slow_period=16,
    )

    # Run with small trial count for fast unit test execution
    placebo_res = evaluate_placebo_suite(spec, candles, inst, num_trials=20, seed=123)

    assert placebo_res.num_trials == 20
    assert len(placebo_res.placebo_net_expectancies) == 20
    assert Decimal("0") <= placebo_res.percentile_rank <= Decimal("1")
    assert Decimal("0") <= placebo_res.p_value <= Decimal("1")
    assert placebo_res.passes_placebo in (True, False)

    # Verify AuthoritativeSimulator produces identical returns with/without precomputed feature cache
    from quantara.backtesting.engine import AuthoritativeSimulator, prepare_feature_cache

    sim = AuthoritativeSimulator()
    fc = prepare_feature_cache(spec, candles, sim.registry)
    res_cold = sim.run(spec, candles, inst, signal_shift=7)
    res_cached = sim.run(spec, candles, inst, signal_shift=7, feature_cache=fc)
    assert res_cold.trade_returns == res_cached.trade_returns
    assert res_cold.metrics.net_pnl == res_cached.metrics.net_pnl


def test_discord_overfitting_audit_broadcast():
    mock_discord = MagicMock(spec=DiscordTransport)
    mock_discord.post_embed.return_value = True

    transport = DiscordTransport()
    transport._webhooks["overfitting-audits"] = "https://discord.com/api/webhooks/YOUR_WEBHOOK_ID/YOUR_WEBHOOK_TOKEN"

    with patch("urllib.request.urlopen") as mock_urlopen:
        mock_resp = MagicMock()
        mock_resp.status = 204
        mock_resp.__enter__.return_value = mock_resp
        mock_urlopen.return_value = mock_resp

        success = transport.post_overfitting_audit(
            strategy_key="prometheus_london_sweep",
            wfo_passed=True,
            wfo_efficiency=Decimal("0.78"),
            placebo_passed=True,
            placebo_p_value=Decimal("0.0240"),
            plateau_passed=True,
            max_cliff_drop=Decimal("0.18"),
            cost_stress_passed=True,
            canary_passed=True,
            all_passed=True,
        )
        assert success is True
        mock_urlopen.assert_called_once()
