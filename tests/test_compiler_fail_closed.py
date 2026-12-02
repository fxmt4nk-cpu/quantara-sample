"""Unit tests verifying compiler fail-closed validation on unresolvable conditions (Phase 2)."""

from __future__ import annotations

from uuid import uuid4

import pytest

from quantara.factory.hypothesis_schema import (
    ConditionRule,
    StructuredHypothesis,
    compile_structured_hypothesis_to_spec,
)
from quantara.strategies.errors import CompileError
from quantara.strategies.spec import (
    ConditionSpec,
    EntryRuleSpec,
    ExecutionSpec,
    ExitRuleSpec,
    FeatureInputSpec,
    RiskAndSizingSpec,
    StrategySpec,
    UniverseSpec,
)


def test_compiler_fails_on_unregistered_feature():
    """Assert compiler raises CompileError when feature is not in FeatureRegistry."""
    hypo = StructuredHypothesis(
        theme="TREND_PULLBACK",
        timeframe="M15",
        title="Unknown Feature Hypothesis",
        rationale="Testing fail closed on invalid feature",
        entry_trigger=ConditionRule(
            feature="unregistered_mystery_indicator",
            operator="gt",
            threshold=50,
        ),
        filters=[],
    )

    with pytest.raises(CompileError) as exc_info:
        compile_structured_hypothesis_to_spec(hypo, symbol="EUR/USD", timeframe="M15")

    assert "Feature 'unregistered_mystery_indicator' does not resolve to any declared" in str(
        exc_info.value
    )


def test_compiler_fails_on_unresolvable_string_threshold():
    """Assert compiler raises CompileError when threshold cannot be resolved."""
    hypo = StructuredHypothesis(
        theme="VOLATILITY_EXPANSION",
        timeframe="M15",
        title="Unresolvable Threshold Hypothesis",
        rationale="Testing fail closed on unmapped string threshold",
        entry_trigger=ConditionRule(
            feature="rsi",
            operator="gt",
            threshold="non_existent_moving_average_line",
        ),
        filters=[],
    )

    with pytest.raises(CompileError) as exc_info:
        compile_structured_hypothesis_to_spec(hypo, symbol="EUR/USD", timeframe="M15")

    assert "Threshold operand 'non_existent_moving_average_line' does not resolve" in str(
        exc_info.value
    )


def test_compiler_fails_on_cross_operator_with_boolean_flag():
    """Assert compiler raises CompileError when cross_* is applied to a boolean indicator flag."""
    hypo = StructuredHypothesis(
        theme="SWEEP_BREAK",
        timeframe="M15",
        title="Cross on Boolean Flag",
        rationale="Testing fail closed on cross operator with boolean series",
        entry_trigger=ConditionRule(
            feature="is_ob",
            operator="cross_above",
            threshold=0,
        ),
        filters=[],
    )

    with pytest.raises(CompileError) as exc_info:
        compile_structured_hypothesis_to_spec(hypo, symbol="EUR/USD", timeframe="M15")

    assert "requires numeric series; 'is_ob' is a boolean indicator flag" in str(exc_info.value)


def test_strategy_spec_fails_on_undeclared_operand():
    """Assert StrategySpec.__post_init__ raises CompileError when operand is undeclared."""
    with pytest.raises(CompileError) as exc_info:
        StrategySpec(
            schema_version="strategy-spec/2",
            strategy_key="test_spec_undeclared",
            hypothesis_id=uuid4(),
            hypothesis_lineage_id=uuid4(),
            universe=UniverseSpec(
                instruments=("EUR/USD",),
                timeframes=("M15",),
                allowed_sides=("long", "short"),
            ),
            inputs=(
                FeatureInputSpec(
                    id="ema_fast",
                    feature="ema@1.0.0",
                    series="close",
                    params={"period": "9"},
                ),
            ),
            entry=EntryRuleSpec(
                condition=ConditionSpec(
                    op="cross_above",
                    a="ema_fast",
                    b="phantom_slow_line",  # Not in declared inputs!
                )
            ),
            exit=ExitRuleSpec(),
            execution=ExecutionSpec(),
            risk_and_sizing=RiskAndSizingSpec(),
            origin="production",
        )

    assert "Threshold operand 'phantom_slow_line' does not resolve" in str(exc_info.value)


def test_known_good_hypothesis_compiles_cleanly():
    """Assert valid structured hypothesis with registered indicators compiles cleanly."""
    hypo = StructuredHypothesis(
        theme="TREND_PULLBACK",
        timeframe="M15",
        title="Valid Trend Pullback Spec",
        rationale="Valid test specification",
        entry_trigger=ConditionRule(
            feature="close",
            operator="gt",
            threshold="ema_slow",
        ),
        filters=[
            ConditionRule(
                feature="rsi",
                operator="lt",
                threshold=35,
            )
        ],
        parameters={"ema_slow_period": 50, "rsi_period": 14},
    )

    spec = compile_structured_hypothesis_to_spec(hypo, symbol="EUR/USD", timeframe="M15")
    assert spec is not None
    assert spec.strategy_key.startswith("strat_eur_usd_")
    assert len(spec.inputs) >= 2
    assert spec.entry.condition.op == "gt"
    assert len(spec.entry.filters) == 1
