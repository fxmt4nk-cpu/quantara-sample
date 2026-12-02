"""Tests for live signal coverage, dynamic fetch planning, fail-closed warmup, and research/live parity (Phase A)."""

from __future__ import annotations

import logging
import shutil
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from quantara.features.cache import prepare_feature_cache
from quantara.features.series import feature_context
from quantara.market_data import NormalizedCandle, Timeframe, VolumeUnit
from quantara.strategies.dsl import evaluate_entry_rule
from quantara.strategies.spec import parse_strategy_spec
from quantara.strategies.templates import build_rsi_reversion_spec
from quantara.trading.coverage import (
    CoverageClassification,
    audit_strategy_coverage,
    build_live_fetch_plan,
    compute_feature_warmup_bars,
    compute_spec_warmup_requirements,
    is_bar_stale_for_timeframe,
)
from quantara.trading.spec_evaluator import DynamicSpecEvaluator


def _make_trend_spec(strategy_key: str, instrument: str, timeframe: str, feature_ref: str, params: dict[str, str]):
    raw = {
        "schema_version": "strategy-spec/2",
        "strategy_key": strategy_key,
        "hypothesis_id": str(uuid4()),
        "hypothesis_lineage_id": str(uuid4()),
        "universe": {
            "instruments": [instrument],
            "timeframes": [timeframe],
            "allowed_sides": ["long"],
        },
        "inputs": [
            {
                "id": "feat_main",
                "feature": feature_ref,
                "series": "close",
                "params": params,
            },
            {
                "id": "atr_val",
                "feature": "atr@1.0.0",
                "series": "ohlcv",
                "params": {"period": "14"},
            },
        ],
        "entry": {
            "condition": {"op": "gt", "a": "feat_main", "b": "0", "lag": 0},
            "filters": [],
        },
        "exit": {
            "time_stop_bars": 24,
            "stop": {"type": "atr_multiple", "k": "1.5", "atr_id": "atr_val"},
            "target_r": "2.0",
        },
        "execution": {"template": "standard_single_order@1", "intrabar_policy": "pessimistic"},
        "risk_and_sizing": {
            "sizing_model": "fixed_fractional@1",
            "risk_fraction": "0.01",
            "max_volume_participation_pct": "0.02",
        },
        "parameters": {},
    }
    import json

    return parse_strategy_spec(json.dumps(raw))


def _synthetic_bars(count: int, tf_minutes: int = 15, rsi_dip: bool = False) -> list[list]:
    bars: list[list] = []
    base_ms = 1_700_000_000_000
    price = Decimal("2000.0")
    for i in range(count):
        s_ms = base_ms + i * tf_minutes * 60_000
        e_ms = s_ms + tf_minutes * 60_000 - 1
        if rsi_dip and i == count - 1:
            price -= Decimal("120.0")
        else:
            price += Decimal("1.5")
        o = price - Decimal("0.5")
        h = max(o, price) + Decimal("2.0")
        low = min(o, price) - Decimal("2.0")
        c = price
        bars.append([s_ms, float(o), float(h), float(low), float(c), 100.0, e_ms])
    return bars


def test_coverage_classification_cases():
    spec_ok = build_rsi_reversion_spec(
        strategy_key="ok_strat",
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        instruments=("EUR/USD",),
        timeframes=("M15",),
        rsi_period=14,
    )
    spec_eth = build_rsi_reversion_spec(
        strategy_key="eth_strat",
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        instruments=("ETH/USD",),
        timeframes=("M15",),
    )
    spec_h4 = build_rsi_reversion_spec(
        strategy_key="h4_strat",
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        instruments=("GBP/USD",),
        timeframes=("H4",),
    )
    spec_mtf = _make_trend_spec(
        "mtf_bias_strat",
        "EUR/USD",
        "M15",
        "mtf_bias@1.0.0",
        {"fast_period": "20", "slow_period": "50", "multiplier": "4"},
    )
    spec_bad_inst = build_rsi_reversion_spec(
        strategy_key="bad_inst",
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        instruments=("EUR",),
        timeframes=("H1",),
    )

    fetched_syms = ("EUR/USD", "GBP/USD")
    fetched_tfs = {15: 150, 60: 100}

    assert (
        audit_strategy_coverage("ok_strat", "production", spec_ok, fetched_symbols=fetched_syms, fetched_bars_by_tf_minutes=fetched_tfs).classification
        == CoverageClassification.OK
    )
    assert (
        audit_strategy_coverage("eth_strat", "production", spec_eth, fetched_symbols=fetched_syms, fetched_bars_by_tf_minutes=fetched_tfs).classification
        == CoverageClassification.SYMBOL_NOT_FETCHED
    )
    assert (
        audit_strategy_coverage("h4_strat", "production", spec_h4, fetched_symbols=fetched_syms, fetched_bars_by_tf_minutes=fetched_tfs).classification
        == CoverageClassification.TIMEFRAME_NOT_SUPPORTED_LIVE
    )
    assert (
        audit_strategy_coverage("mtf_bias_strat", "production", spec_mtf, fetched_symbols=fetched_syms, fetched_bars_by_tf_minutes=fetched_tfs).classification
        == CoverageClassification.INSUFFICIENT_WARMUP
    )
    assert (
        audit_strategy_coverage("bad_inst", "production", spec_bad_inst, fetched_symbols=fetched_syms, fetched_bars_by_tf_minutes=fetched_tfs).classification
        == CoverageClassification.UNKNOWN
    )
    assert (
        audit_strategy_coverage("missing", "production", None, fetched_symbols=fetched_syms, fetched_bars_by_tf_minutes=fetched_tfs).classification
        == CoverageClassification.UNKNOWN
    )


def test_compute_feature_warmup_lookbacks():
    assert compute_feature_warmup_bars("mtf_consensus@1.0.0", {"slow_period": "21", "m4_mult": "64"}) == 1344
    assert compute_feature_warmup_bars("mtf_bias@1.0.0", {"slow_period": "50", "multiplier": "4"}) == 200
    assert compute_feature_warmup_bars("atr_percentile_rank@1.0.0", {"period": "14", "window": "100"}) == 113
    assert compute_feature_warmup_bars("asian_range_fade@1.0.0", {}, timeframe_minutes=15) == 96


def test_dynamic_fetch_plan_derives_symbols_timeframes_counts_and_bans_sol():
    spec_eth_mtf = _make_trend_spec(
        "eth_mtf",
        "ETH/USD",
        "M15",
        "mtf_consensus@1.0.0",
        {"fast_period": "8", "slow_period": "21", "m4_mult": "64"},
    )
    spec_aud_h4 = build_rsi_reversion_spec(
        strategy_key="aud_h4",
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        instruments=("AUD/USD",),
        timeframes=("H4",),
    )
    spec_sol = build_rsi_reversion_spec(
        strategy_key="sol_banned",
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        instruments=("SOL/USD",),
        timeframes=("M15",),
    )

    plan = build_live_fetch_plan(
        {"eth_mtf": spec_eth_mtf, "aud_h4": spec_aud_h4, "sol_banned": spec_sol},
        config_symbols=("EUR/USD",),
        max_fetch_count=2500,
    )
    assert "ETH/USD" in plan
    assert "AUD/USD" in plan
    assert "SOL/USD" not in plan
    assert plan["ETH/USD"]["M15"] == 1680  # 1344 + 25% margin
    assert "H4" in plan["AUD/USD"]
    assert plan["AUD/USD"]["H4"] >= 100


def test_evaluator_fail_closed_warmup_and_no_tf_fallback(caplog):
    spec_mtf = _make_trend_spec(
        "mtf_bias_eur",
        "EUR/USD",
        "M15",
        "mtf_bias@1.0.0",
        {"fast_period": "20", "slow_period": "50", "multiplier": "4"},
    )
    spec_h4 = build_rsi_reversion_spec(
        strategy_key="h4_gold",
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        instruments=("XAU/USD",),
        timeframes=("H4",),
    )

    with TemporaryDirectory() as tmpdir:
        d = Path(tmpdir)
        (d / "mtf_bias_eur.json").write_text(spec_mtf.to_json(), encoding="utf-8")
        (d / "h4_gold.json").write_text(spec_h4.to_json(), encoding="utf-8")

        ev = DynamicSpecEvaluator(specs_dir=d)
        ev.reset_cycle_counters()

        with caplog.at_level(logging.WARNING):
            # Only 150 M15 bars (needs 200) -> fail closed
            setups_eur = ev.evaluate("EUR/USD", {15: _synthetic_bars(150, 15)}, Decimal("10000"))
            assert setups_eur == []
            # Provide M15 only for an H4 strategy -> MUST NOT fall back to M15
            setups_xau = ev.evaluate("XAU/USD", {15: _synthetic_bars(200, 15, rsi_dip=True)}, Decimal("10000"))
            assert setups_xau == []

        assert ev.insufficient_warmup_count == 2
        assert "mtf_bias_eur:EURUSD:15m" in ev.insufficient_warmup_details
        assert "h4_gold:XAUUSD:240m" in ev.insufficient_warmup_details
        assert "Fail-closed insufficient_warmup" in caplog.text


def test_timeframe_aware_stale_bar_detection():
    broker_ts = datetime(2026, 11, 26, 10, 30, 0, tzinfo=UTC)
    h1_bar_close = datetime(2026, 11, 26, 9, 59, 59, tzinfo=UTC)  # 30m old -> valid for H1 (120m limit)
    m5_bar_close = datetime(2026, 11, 26, 10, 15, 0, tzinfo=UTC)  # 15m old -> stale for M5 (10m limit)
    m15_bar_close = datetime(2026, 11, 26, 10, 14, 59, tzinfo=UTC)  # 15m old -> valid for M15 (30m limit)

    assert is_bar_stale_for_timeframe(broker_ts, h1_bar_close, 60) is False
    assert is_bar_stale_for_timeframe(broker_ts, m15_bar_close, 15) is False
    assert is_bar_stale_for_timeframe(broker_ts, m5_bar_close, 5) is True


def test_research_live_signal_parity_across_three_strategies():
    """Phase A3: Verify identical signals between Research evaluator and Live DynamicSpecEvaluator."""
    specs_dir = Path(__file__).resolve().parent.parent / "src" / "quantara" / "strategies" / "specs"
    data_dir = Path(__file__).resolve().parent.parent / "data" / "historical"

    cases = [
        ("eurusd_london_breakout", "EUR/USD", "eur_usd_15m.parquet", 15, Timeframe.M15),
        ("macro_gold_cross_breakout_xauusd", "XAU/USD", "xau_usd_1h.parquet", 60, Timeframe.H1),
        ("macro_usdjpy_yield_carry_usdjpy", "USD/JPY", "usd_jpy_1h.parquet", 60, Timeframe.H1),
    ]

    import pandas as pd

    for strat_key, sym, parquet_name, tf_mins, tf_enum in cases:
        spec_path = specs_dir / f"{strat_key}.json"
        if not spec_path.exists() or not (data_dir / parquet_name).exists():
            continue

        spec = parse_strategy_spec(spec_path.read_text(encoding="utf-8"))
        win = compute_spec_warmup_requirements(spec)["recommended_fetch_bars"]
        df = pd.read_parquet(data_dir / parquet_name).iloc[-(win + 20) :]
        raw_bars = [
            [
                int(r["bar_start_ns"] // 1_000_000),
                float(r["open"]),
                float(r["high"]),
                float(r["low"]),
                float(r["close"]),
                float(r["volume"]),
                int(r["bar_end_ns"] // 1_000_000),
            ]
            for _, r in df.iterrows()
        ]

        with TemporaryDirectory() as td:
            shutil.copy(spec_path, Path(td) / f"{strat_key}.json")
            ev = DynamicSpecEvaluator(specs_dir=Path(td))
            for offset in range(15):
                window_bars = raw_bars[offset : offset + win]
                candles = [
                    NormalizedCandle(
                        instrument_id=uuid4(),
                        specification_id=uuid4(),
                        source_id=uuid4(),
                        mapping_id=uuid4(),
                        run_id=uuid4(),
                        timeframe=tf_enum,
                        bar_start_ns=int(b[0]) * 1_000_000,
                        bar_end_ns=int(b[6]) * 1_000_000,
                        open=Decimal(str(b[1])),
                        high=Decimal(str(b[2])),
                        low=Decimal(str(b[3])),
                        close=Decimal(str(b[4])),
                        volume=Decimal(str(b[5])),
                        volume_unit=VolumeUnit.BASE,
                        availability_time=datetime.fromtimestamp(int(b[6]) / 1000, tz=UTC),
                        ingestion_time=datetime.fromtimestamp(int(b[6]) / 1000, tz=UTC),
                    )
                    for b in window_bars
                ]
                with feature_context():
                    fc = prepare_feature_cache(spec, candles, ev.registry)
                research_signal = bool(evaluate_entry_rule(spec.entry, fc, len(candles) - 1))
                live_setups = ev.evaluate(sym, {tf_mins: window_bars}, account_balance=Decimal("100000"))
                live_signal = any(s.strategy_key == strat_key for s in live_setups)
                assert research_signal == live_signal, (
                    f"Parity mismatch for {strat_key} at offset={offset}: "
                    f"research={research_signal} vs live={live_signal}"
                )
