"""Unit tests for Phase 7 - Rule provenance, support thresholds, deduplication, and A/B control testing."""

from __future__ import annotations

from pathlib import Path

from quantara.factory.learning import (
    RuleProvenanceEngine,
    build_structured_failure_features,
    normalize_rule_text,
)


def test_rule_normalization_and_deduplication() -> None:
    r1 = "• Add an RSI filter below 35 before London open."
    r2 = "  add an rsi filter below 35 before london open.  "
    r3 = "- Add an RSI filter below 35 before London open."

    assert normalize_rule_text(r1) == normalize_rule_text(r2)
    assert normalize_rule_text(r1) == normalize_rule_text(r3)


def test_rule_provenance_and_support_threshold_promotion(tmp_path: Path) -> None:
    rules_path = tmp_path / "rules.json"
    engine = RuleProvenanceEngine(min_support_trials=3, persistence_path=rules_path)

    rule_text = "Require minimum ATR threshold > 0.0012 to avoid low volatility chop"

    # Trial 1: Candidate
    r1 = engine.record_rule_observation(rule_text, "trial_001", "EUR/USD", "LONDON_SWEEP")
    assert r1.status == "candidate"
    assert r1.support_count == 1
    assert "trial_001" in r1.supporting_trial_ids

    # Same trial ID does not duplicate
    engine.record_rule_observation(rule_text, "trial_001", "EUR/USD", "LONDON_SWEEP")
    assert engine.rules[r1.rule_id].support_count == 1

    # Trial 2: Still Candidate
    r2 = engine.record_rule_observation(rule_text, "trial_002", "EUR/USD", "LONDON_SWEEP")
    assert r2.status == "candidate"
    assert r2.support_count == 2

    # Trial 3: Promoted to Supported
    r3 = engine.record_rule_observation(rule_text, "trial_003", "EUR/USD", "LONDON_SWEEP")
    assert r3.status == "supported"
    assert r3.support_count == 3

    # Reload from disk and verify persistence
    engine_reloaded = RuleProvenanceEngine(min_support_trials=3, persistence_path=rules_path)
    assert r1.rule_id in engine_reloaded.rules
    assert engine_reloaded.rules[r1.rule_id].status == "supported"


def test_injected_rules_and_ab_control_suppression(tmp_path: Path) -> None:
    engine = RuleProvenanceEngine(min_support_trials=2, persistence_path=tmp_path / "rules.json")

    rule_text = "Use 30m ATR stop loss multiplier of 2.5 during London open"
    engine.record_rule_observation(rule_text, "trial_a", "EUR/USD", "LONDON_SWEEP")
    engine.record_rule_observation(rule_text, "trial_b", "EUR/USD", "LONDON_SWEEP")

    # Treatment group: gets supported rules
    injected = engine.get_injected_rules("EUR/USD", "LONDON_SWEEP", is_control=False)
    assert len(injected) == 1
    assert "30m ATR stop loss" in injected[0]

    # Different theme: returns empty
    injected_diff_theme = engine.get_injected_rules("EUR/USD", "SESSION_EXHAUSTION", is_control=False)
    assert len(injected_diff_theme) == 0

    # Control group: returns empty even for matching theme
    injected_control = engine.get_injected_rules("EUR/USD", "LONDON_SWEEP", is_control=True)
    assert len(injected_control) == 0

    # Wildcard theme="ALL" returns supported expressible rules across themes while excluding advisory ones
    adv_rule = "[ADVISORY] Require WFO fold Sharpe >= 1.0 across all folds"
    engine.record_rule_observation(adv_rule, "trial_a", "EUR/USD", "TREND_PULLBACK")
    engine.record_rule_observation(adv_rule, "trial_b", "EUR/USD", "TREND_PULLBACK")
    injected_all = engine.get_injected_rules("EUR/USD", "ALL", is_control=False)
    assert len(injected_all) == 1
    assert "30m ATR stop loss" in injected_all[0]


def test_deterministic_ab_control_assignment() -> None:
    # 20% control rate -> 1 out of 5 sprints is control
    controls = [RuleProvenanceEngine.is_control_sprint(i, control_fraction=0.20) for i in range(1, 21)]
    assert sum(controls) == 4  # 4 out of 20 = 20%
    assert RuleProvenanceEngine.is_control_sprint(5) is True
    assert RuleProvenanceEngine.is_control_sprint(10) is True
    assert RuleProvenanceEngine.is_control_sprint(7) is False


def test_build_structured_failure_features() -> None:
    metrics = {
        "mean_test_sharpe": 1.45,
        "holdout_sharpe": 1.10,
        "generalization_ratio": 0.72,
        "total_trades": 45,
    }
    params = {"fast_period": 10, "slow_period": 30}
    fold_sharpes = [1.2, 1.6, 1.4, 1.8, 1.25]

    features = build_structured_failure_features(
        outcome_class="WFO_DECAY",
        metrics=metrics,
        parameters=params,
        fold_sharpes=fold_sharpes,
    )
    assert features["outcome_class"] == "WFO_DECAY"
    assert features["mean_test_sharpe"] == 1.45
    assert features["fold_sharpe_dispersion"] > 0.0
    assert features["parameters"] == params
