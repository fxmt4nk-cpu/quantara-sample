"""Tests for QuantaraContextProvider (Context7 architectural pattern)."""

import pytest
from quantara.discovery.context_provider import QuantaraContextProvider


def test_feature_documentation_generation():
    """Verify targeted documentation generation for built-in features."""
    features = ["donchian@1.0.0", "bollinger@1.0.0", "intermarket_spread_zscore@1.0.0"]
    doc = QuantaraContextProvider.get_feature_documentation(features)

    assert "donchian@1.0.0" in doc
    assert ".upper" in doc
    assert "bollinger@1.0.0" in doc
    assert "intermarket_spread_zscore@1.0.0" in doc
    assert ".z_score" in doc
    assert "Causality Rule" in doc


def test_theme_blueprint_selection():
    """Verify appropriate few-shot blueprint selection for hypothesis themes."""
    bp_trend = QuantaraContextProvider.get_blueprint_for_theme("TREND_PULLBACK")
    assert bp_trend["strategy_spec"]["strategy_key"] == "trend_pullback_blueprint"
    assert "search_space" in bp_trend
    assert "fast_period" in bp_trend["search_space"]

    bp_vol = QuantaraContextProvider.get_blueprint_for_theme("VOLATILITY_EXPANSION")
    assert bp_vol["strategy_spec"]["strategy_key"] == "volatility_breakout_blueprint"
    assert "search_space" in bp_vol
    assert "period" in bp_vol["search_space"]

    bp_reversion = QuantaraContextProvider.get_blueprint_for_theme("ASIAN_RANGE_MEAN_REVERSION")
    assert bp_reversion["strategy_spec"]["strategy_key"] == "asian_range_reversion_blueprint"
    assert "search_space" in bp_reversion
    assert "rsi_oversold" in bp_reversion["search_space"]
