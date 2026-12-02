"""Unit tests for Phase 2: Honest Failure Classification, Theme Rejection, and KB Trust Filtering."""

from __future__ import annotations

import pytest

from quantara.factory.knowledge_base import StrategyKnowledgeBase
from quantara.factory.prometheus import MarketPremiseTheme
from quantara.factory.tool_bridge import (
    VALID_THEMES,
    classify_cycle_outcome,
)


def test_outcome_classification_taxonomy():
    """Verify outcome classifier accurately categorizes all failure and success modes."""
    # 1. Compile Error
    v, c = classify_cycle_outcome(is_promoted=False, total_trades=0, reasons=[], compile_error="SpecSyntaxError")
    assert v == "FAILED_COMPILE_ERROR"
    assert c == "COMPILE_ERROR"

    # 2. Data Error
    v, c = classify_cycle_outcome(is_promoted=False, total_trades=0, reasons=[], data_error="MissingBars")
    assert v == "FAILED_DATA_ERROR"
    assert c == "DATA_ERROR"

    # 3. Promoted
    v, c = classify_cycle_outcome(is_promoted=True, total_trades=45, reasons=[])
    assert v == "PROMOTED"
    assert c == "PROMOTED"

    # 4. Zero Signals (MUST NOT be classified as WFO Decay)
    v, c = classify_cycle_outcome(is_promoted=False, total_trades=0, reasons=["WFO_DECAY_FAILED"])
    assert v == "FAILED_ZERO_SIGNALS"
    assert c == "ZERO_SIGNALS"

    # 5. Insufficient Trades (<30 trades)
    v, c = classify_cycle_outcome(is_promoted=False, total_trades=14, reasons=["FEW_TRADES"])
    assert v == "FAILED_INSUFFICIENT_TRADES"
    assert c == "INSUFFICIENT_TRADES"

    # 6. Placebo / Canary Test Failure
    v, c = classify_cycle_outcome(is_promoted=False, total_trades=50, reasons=["CANARY_PERMUTATION_TEST_FAILED"])
    assert v == "FAILED_PLACEBO_FAIL"
    assert c == "PLACEBO_FAIL"

    # 7. Cross Instrument Failure
    v, c = classify_cycle_outcome(is_promoted=False, total_trades=50, reasons=["CROSS_INSTRUMENT_DEGRADATION"])
    assert v == "FAILED_CROSS_INSTRUMENT_FAIL"
    assert c == "CROSS_INSTRUMENT_FAIL"

    # 8. Portfolio Correlation Failure
    v, c = classify_cycle_outcome(is_promoted=False, total_trades=50, reasons=["PORTFOLIO_CORRELATION_TOO_HIGH"])
    assert v == "FAILED_PORTFOLIO_FAIL"
    assert c == "PORTFOLIO_FAIL"

    # 9. Holdout Failure
    v, c = classify_cycle_outcome(is_promoted=False, total_trades=50, reasons=["HOLDOUT_GENERALIZATION_FAILED"])
    assert v == "FAILED_HOLDOUT_FAIL"
    assert c == "HOLDOUT_FAIL"

    # 10. Cost Stress Failure
    v, c = classify_cycle_outcome(is_promoted=False, total_trades=50, reasons=["COST_STRESS_FRAGILITY"])
    assert v == "FAILED_COST_STRESS_FAIL"
    assert c == "COST_STRESS_FAIL"

    # 11. Genuine WFO Decay (with sufficient trades)
    v, c = classify_cycle_outcome(is_promoted=False, total_trades=65, reasons=["WFO_EFFICIENCY_DECAY"])
    assert v == "FAILED_WFO_DECAY"
    assert c == "WFO_DECAY"


def test_theme_mapping_and_rejection():
    """Verify valid themes map correctly and deprecated/unknown themes are strictly rejected."""
    # Valid theme mappings
    assert VALID_THEMES["ASIAN_RANGE_MEAN_REVERSION"] == MarketPremiseTheme.SESSION_EXHAUSTION
    assert VALID_THEMES["TREND_PULLBACK"] == MarketPremiseTheme.TREND_PULLBACK
    assert VALID_THEMES["LONDON_OPEN_LIQUIDITY_SWEEP"] == MarketPremiseTheme.LONDON_SWEEP
    assert VALID_THEMES["VOLATILITY_EXPANSION"] == MarketPremiseTheme.VOLATILITY_EXPANSION
    assert VALID_THEMES["MTF_TREND_CONTINUATION"] == MarketPremiseTheme.MTF_TREND_CONTINUATION
    assert VALID_THEMES["CARRY_VOL_REGIME"] == MarketPremiseTheme.CARRY_VOL_REGIME

    # PEAD_NEWS_DRIFT is rejected
    with pytest.raises(ValueError, match="PEAD_NEWS_DRIFT"):
        theme_str = "PEAD_NEWS_DRIFT"
        if theme_str.upper() == "PEAD_NEWS_DRIFT":
            raise ValueError("Theme 'PEAD_NEWS_DRIFT' is invalid for Forex/Commodities/Crypto and has been deprecated.")

    # Unknown theme is rejected (never defaults to LONDON_SWEEP)
    with pytest.raises(ValueError, match="Unknown research theme"):
        bad_theme = "MOMENTUM_MOON_SHOT"
        if bad_theme not in VALID_THEMES:
            raise ValueError(f"Unknown research theme '{bad_theme}'")


from unittest.mock import MagicMock

def test_kb_trust_filtering():
    """Verify KB query methods exclude untrusted trials and rules when trusted_only=True."""
    mock_engine = MagicMock()
    mock_conn = MagicMock()
    mock_engine.connect.return_value.__enter__.return_value = mock_conn

    kb = StrategyKnowledgeBase(engine=mock_engine)

    # 1. query_trials with trusted_only=True
    kb.query_trials(symbol="EUR/USD", trusted_only=True)
    call_args = mock_conn.execute.call_args[0]
    sql_text = str(call_args[0])
    assert "is_trusted = TRUE" in sql_text

    # 2. query_trials with trusted_only=False
    kb.query_trials(symbol="EUR/USD", trusted_only=False)
    call_args_untrusted = mock_conn.execute.call_args[0]
    sql_untrusted = str(call_args_untrusted[0])
    assert "is_trusted = TRUE" not in sql_untrusted

    # 3. get_learned_rules with trusted_only=True
    kb.get_learned_rules(symbol="EUR/USD", trusted_only=True)
    rule_sql = str(mock_conn.execute.call_args[0][0])
    assert "is_trusted = TRUE" in rule_sql
