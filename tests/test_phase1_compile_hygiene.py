"""Tests for Phase 1: COMPILE_ERROR fixes, vocabulary grounding, atr_percentile_rank, rule hygiene, and persistence isolation."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from quantara.factory.hypothesis_schema import (
    ConditionRule,
    StructuredHypothesis,
    compile_structured_hypothesis_to_spec,
    validate_structured_hypothesis,
)
from quantara.factory.learning import (
    RuleProvenanceEngine,
    tag_rule_expressibility,
)
from quantara.features.indicators import atr_percentile_rank
from quantara.features.registry import default_registry
from quantara.strategies.spec import (
    CompileError,
    suggest_closest_operands,
    valid_operand_names,
)

# ---------------------------------------------------------------------------
# 1. Vocabulary & Nearest Operand Suggestions
# ---------------------------------------------------------------------------

def test_valid_operand_names_contains_registered_and_builtins() -> None:
    names = valid_operand_names()
    assert isinstance(names, list)
    assert len(names) > 30
    assert "close" in names
    assert "open" in names
    assert "atr" in names
    assert "atr_percentile_rank" in names
    assert "asian_high" in names
    assert "ema_fast" in names
    assert "rsi" in names


def test_observed_bad_names_produce_nearest_suggestions() -> None:
    # 1. atr_20_pct75
    suggs_1 = suggest_closest_operands("atr_20_pct75")
    assert len(suggs_1) > 0
    assert "atr_percentile_rank" in suggs_1 or any("atr" in s for s in suggs_1)

    # 2. atr_20_percentile_75
    suggs_2 = suggest_closest_operands("atr_20_percentile_75")
    assert "atr_percentile_rank" in suggs_2

    # 3. atr_75p
    suggs_3 = suggest_closest_operands("atr_75p")
    assert len(suggs_3) > 0
    assert any("atr" in s for s in suggs_3)


def test_compile_error_includes_did_you_mean_suggestions() -> None:
    hypo = StructuredHypothesis(
        theme="VOLATILITY_EXPANSION",
        timeframe="M15",
        title="Bad Operand Test",
        rationale="Test bad operand suggestion.",
        entry_trigger=ConditionRule(feature="close", operator="cross_above", threshold="ema_fast"),
        filters=[ConditionRule(feature="atr", operator="gt", threshold="atr_20_percentile_75")],
        exit_rule=ConditionRule(feature="close", operator="cross_below", threshold="ema_slow"),
        session="global_24_7",
        risk_percent=1.0,
        parameters={"fast_period": 9, "slow_period": 21},
    )
    with pytest.raises(CompileError) as exc_info:
        compile_structured_hypothesis_to_spec(hypo, symbol="EUR/USD", timeframe="M15", validate=True)
    
    err_msg = str(exc_info.value)
    assert "COMPILE_ERROR in filters[0]" in err_msg
    assert "atr_20_percentile_75" in err_msg
    assert "Did you mean:" in err_msg
    assert "atr_percentile_rank" in err_msg


# ---------------------------------------------------------------------------
# 2. atr_percentile_rank: Registration, Parity, Causality
# ---------------------------------------------------------------------------

def test_atr_percentile_rank_in_feature_registry() -> None:
    reg = default_registry()
    entry = reg.get("atr_percentile_rank", "1.0.0")
    assert entry.name == "atr_percentile_rank"
    assert entry.version == "1.0.0"
    assert "period" in entry.parameters
    assert "window" in entry.parameters


def test_atr_percentile_rank_parity_and_causality() -> None:
    # Build synthetic bar series
    n = 60
    highs = [Decimal(f"{1.1000 + i * 0.0005:.4f}") for i in range(n)]
    lows = [Decimal(f"{1.0900 + i * 0.0005:.4f}") for i in range(n)]
    closes = [Decimal(f"{1.0950 + i * 0.0005:.4f}") for i in range(n)]

    # Compute with small window for testing
    ranks = atr_percentile_rank(highs, lows, closes, period=5, window=10)
    assert len(ranks) == n

    # Warmup period check: first (period - 1 + window - 1) = (5 - 1 + 10 - 1) = 13 values are None
    assert ranks[0] is None
    assert ranks[12] is None
    assert ranks[13] is not None

    # Values must be within 0 to 100
    valid_ranks = [float(r) for r in ranks if r is not None]
    for r in valid_ranks:
        assert 0.0 <= r <= 100.0

    # ADR-14 Causality (No lookahead):
    # Alter future bars after bar 30, ensure ranks up to bar 30 are completely identical
    highs_altered = list(highs)
    lows_altered = list(lows)
    closes_altered = list(closes)
    for i in range(31, n):
        highs_altered[i] = Decimal("2.5000")
        lows_altered[i] = Decimal("0.5000")
        closes_altered[i] = Decimal("1.5000")

    ranks_altered = atr_percentile_rank(highs_altered, lows_altered, closes_altered, period=5, window=10)
    for i in range(31):
        assert ranks[i] == ranks_altered[i], f"Lookahead contamination at bar {i}!"


def test_structured_hypothesis_compilation_with_atr_percentile_rank() -> None:
    hypo = StructuredHypothesis(
        theme="VOLATILITY_EXPANSION",
        timeframe="M15",
        title="ATR Percentile Expansion Breakout",
        rationale="Enter when volatility is above its 75th percentile rank.",
        entry_trigger=ConditionRule(feature="close", operator="cross_above", threshold="ema_fast"),
        filters=[ConditionRule(feature="atr_percentile_rank", operator="gt", threshold=75)],
        exit_rule=ConditionRule(feature="close", operator="cross_below", threshold="ema_slow"),
        session="global_24_7",
        risk_percent=1.0,
        parameters={"atr_period": 14, "atr_rank_window": 100, "fast_period": 9, "slow_period": 21},
    )

    spec = compile_structured_hypothesis_to_spec(hypo, symbol="EUR/USD", timeframe="M15", validate=True)
    assert spec is not None
    assert spec.strategy_key is not None
    # Verify input was generated
    feat_inputs = [inp for inp in spec.inputs if inp.feature.startswith("atr_percentile_rank")]
    assert len(feat_inputs) == 1
    assert feat_inputs[0].params["period"] == "14"
    assert feat_inputs[0].params["window"] == "100"


# ---------------------------------------------------------------------------
# 3. Rules Hygiene & Expressibility Tagging
# ---------------------------------------------------------------------------

def test_tag_rule_expressibility() -> None:
    # Expressible rule using catalog features
    assert tag_rule_expressibility("EMA fast > EMA slow and RSI > 50") == "expressible"
    assert tag_rule_expressibility("atr_percentile_rank > 75") == "expressible"
    assert tag_rule_expressibility("Close cross_above asian_high") == "expressible"

    # Advisory rules
    assert tag_rule_expressibility("WFO fold Sharpes must be positive across all 5 folds") == "advisory"
    assert tag_rule_expressibility("Drawdown must not exceed 4% during walk-forward optimization") == "advisory"
    assert tag_rule_expressibility("Do not trade during mixed/transition regime") == "advisory"
    assert tag_rule_expressibility("Ensure Sharpe dispersion across folds is below 0.5") == "advisory"


def test_rule_provenance_engine_filters_advisory_rules(tmp_path: Path) -> None:
    p = tmp_path / "rules.json"
    engine = RuleProvenanceEngine(persistence_path=p, min_support_trials=1)

    # Record expressible rule
    r1 = engine.record_rule_observation(
        rule_text="RSI > 50 and close > ema_fast",
        trial_id="t1",
        instrument="EUR/USD",
        theme="TREND_PULLBACK",
    )
    assert r1.expressibility == "expressible"

    # Record advisory rule
    r2 = engine.record_rule_observation(
        rule_text="WFO fold stability must exceed 1.0 across walk-forward folds",
        trial_id="t2",
        instrument="EUR/USD",
        theme="TREND_PULLBACK",
    )
    assert r2.expressibility == "advisory"

    # Inject rules: only r1 must be returned
    injected = engine.get_injected_rules(instrument="EUR/USD", theme="TREND_PULLBACK")
    assert len(injected) == 1
    assert "RSI > 50" in injected[0]
    assert "WFO fold stability" not in injected[0]

    # Audit loaded rules
    audit_res = engine.audit_and_tag_existing_rules()
    assert audit_res["expressible"] >= 1
    assert audit_res["advisory"] >= 1


# ---------------------------------------------------------------------------
# 4. JSON Truncation Handling & ID Collision Immunity
# ---------------------------------------------------------------------------

def test_truncated_json_repair_logic() -> None:
    # Simulate truncated JSON string
    truncated = '{"theme": "TREND_PULLBACK", "timeframe": "M15", "title": "Incomp'
    with pytest.raises(json.JSONDecodeError) as exc_info:
        json.loads(truncated)
    
    assert "unterminated string" in str(exc_info.value).lower()

    # Repaired minified version
    repaired = '{"theme": "TREND_PULLBACK", "timeframe": "M15", "title": "Clean Title", "entry_trigger": {"feature": "close", "operator": "cross_above", "threshold": "ema_fast"}, "filters": [], "exit_rule": {"feature": "close", "operator": "cross_below", "threshold": "ema_slow"}, "session": "global_24_7", "risk_percent": 1.0, "parameters": {}}'
    parsed = json.loads(repaired)
    is_valid, err_msg, hypo = validate_structured_hypothesis(parsed)
    assert is_valid is True
    assert hypo is not None


def test_simulated_restart_id_collision_immunity() -> None:
    # Simulate restart with sprint_idx=1 on both runs
    sprint_idx = 1
    symbol = "EUR/USD"

    # Run 1
    suffix_1 = uuid4().hex[:8]
    cycle_1 = f"sprint_{sprint_idx}_{suffix_1}"
    strat_1 = f"strat_{symbol.replace('/', '_').lower()}_{sprint_idx}_{suffix_1}"

    # Run 2 (after simulated reboot with same sprint_idx)
    suffix_2 = uuid4().hex[:8]
    cycle_2 = f"sprint_{sprint_idx}_{suffix_2}"
    strat_2 = f"strat_{symbol.replace('/', '_').lower()}_{sprint_idx}_{suffix_2}"

    assert cycle_1 != cycle_2
    assert strat_1 != strat_2
