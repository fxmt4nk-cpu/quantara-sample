"""Unit and empirical smoke tests for all 8 institutional fallback templates (Phase 3)."""

from __future__ import annotations

from pathlib import Path

import pytest

from quantara.factory.data_feed import get_instrument_specification, load_market_candles
from quantara.factory.hypothesis_schema import (
    compile_structured_hypothesis_to_spec,
    create_fallback_structured_hypothesis,
)
from quantara.factory.preflight import evaluate_preflight_signal_density

THEMES = [
    "LONDON_OPEN_LIQUIDITY_SWEEP",
    "ASIAN_RANGE_MEAN_REVERSION",
    "TREND_PULLBACK",
    "VOLATILITY_EXPANSION",
    "MTF_TREND_CONTINUATION",
    "CARRY_VOL_REGIME",
    "SWEEP_BREAK",
    "ASIAN_LIMIT_FADE",
]

INSTRUMENTS = ["EUR/USD", "GBP/USD", "XAU/USD"]


@pytest.mark.parametrize("theme", THEMES)
def test_all_templates_compile_cleanly(theme: str):
    """Assert every fallback template compiles to a valid StrategySpec with closed conditions."""
    for symbol in ["EUR/USD", "BTC/USD"]:
        hypo = create_fallback_structured_hypothesis(theme, symbol=symbol, timeframe="M15")
        spec = compile_structured_hypothesis_to_spec(hypo, symbol=symbol, timeframe="M15", validate=True)

        assert spec is not None
        assert spec.entry is not None
        assert spec.entry.condition is not None
        assert len(spec.entry.filters) <= 2
        assert spec.exit is not None
        assert spec.exit.signal is not None


@pytest.mark.parametrize("theme", THEMES)
def test_templates_yield_sufficient_signals_on_eurusd(theme: str):
    """Empirical smoke test: assert each template produces >= 30 trades on real EUR/USD data."""
    symbol = "EUR/USD"
    parquet_path = Path(__file__).resolve().parents[1] / "data/historical/eur_usd_15m.parquet"
    if not parquet_path.exists():
        pytest.skip(f"Historical parquet data not found at {parquet_path}")

    candles_tuple, _ = load_market_candles(symbol, count=9800, allow_stale_data=True)
    candles = list(candles_tuple)
    inst = get_instrument_specification(symbol)

    hypo = create_fallback_structured_hypothesis(theme, symbol=symbol, timeframe="M15")
    spec = compile_structured_hypothesis_to_spec(hypo, symbol=symbol, timeframe="M15", validate=True)
    res = evaluate_preflight_signal_density(spec, candles, inst, min_signals_total=30)

    assert res.passed, f"Template {theme} failed preflight on {symbol}: trades={res.trade_count}, reason={res.reason}, funnel={res.funnel.compact_str()}"
    assert res.trade_count >= 30, f"Template {theme} produced only {res.trade_count} trades on {symbol}"
    assert res.funnel.total_bars == len(candles)
    assert res.funnel.trades_count == res.trade_count


@pytest.mark.parametrize("theme", THEMES)
def test_crypto_templates_use_global_session(theme: str):
    """Assert crypto assets (BTC, ETH) default to global_24_7 session to prevent weekend starvation."""
    for crypto_sym in ["BTC/USD", "ETH/USD"]:
        hypo = create_fallback_structured_hypothesis(theme, symbol=crypto_sym, timeframe="M15")
        assert hypo.session == "global_24_7", f"{theme} on {crypto_sym} has session {hypo.session}, expected global_24_7"
