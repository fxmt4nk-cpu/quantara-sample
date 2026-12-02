"""Unit tests for StrategySpec format, validation, and serialization (ADR-11)."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest

from quantara.strategies.errors import (
    ForbiddenFieldError,
    InvalidFeatureRefError,
    SchemaValidationError,
)
from quantara.strategies.identity import canonical_json
from quantara.strategies.spec import (
    ConditionSpec,
    EntryRuleSpec,
    ExecutionSpec,
    ExitRuleSpec,
    FeatureInputSpec,
    RiskAndSizingSpec,
    StopLossSpec,
    StrategySpec,
    TrailingStopSpec,
    UniverseSpec,
    parse_strategy_spec,
    validate_spec_dict,
)


@pytest.fixture
def sample_spec() -> StrategySpec:
    hyp_id = uuid4()
    lineage_id = uuid4()
    return StrategySpec(
        schema_version="strategy-spec/1",
        strategy_key="btc_ema_cross",
        hypothesis_id=hyp_id,
        hypothesis_lineage_id=lineage_id,
        universe=UniverseSpec(
            instruments=("BTC/USD",),
            timeframes=("H1",),
            allowed_sides=("long",),
        ),
        inputs=(
            FeatureInputSpec(
                id="fast",
                feature="ema@1.0.0",
                series="close",
                params={"period": "20"},
            ),
            FeatureInputSpec(
                id="slow",
                feature="ema@1.0.0",
                series="close",
                params={"period": "50"},
            ),
            FeatureInputSpec(
                id="atr_val",
                feature="atr@1.0.0",
                series="ohlcv",
                params={"period": "14"},
            ),
        ),
        entry=EntryRuleSpec(condition=ConditionSpec(op="cross_above", a="fast", b="slow", lag=0)),
        exit=ExitRuleSpec(
            signal=ConditionSpec(op="cross_below", a="fast", b="slow", lag=0),
            stop=StopLossSpec(type="atr_multiple", k=Decimal("2.0"), atr_id="atr_val"),
            trailing_stop=TrailingStopSpec(type="atr_trail", k=Decimal("3.0"), atr_id="atr_val"),
            time_stop_bars=120,
        ),
        execution=ExecutionSpec(template="standard_single_order@1", intrabar_policy="pessimistic"),
        risk_and_sizing=RiskAndSizingSpec(
            sizing_model="fixed_fractional@1",
            risk_fraction=Decimal("0.01"),
            max_volume_participation_pct=Decimal("0.02"),
        ),
        parameters={"fast.period": "20", "slow.period": "50"},
    )


def test_strategy_spec_roundtrip(sample_spec: StrategySpec) -> None:
    json_str = sample_spec.to_json()
    parsed = parse_strategy_spec(json_str)

    assert parsed.strategy_key == sample_spec.strategy_key
    assert parsed.hypothesis_id == sample_spec.hypothesis_id
    assert parsed.hypothesis_lineage_id == sample_spec.hypothesis_lineage_id
    assert parsed.universe.instruments == ("BTC/USD",)
    assert len(parsed.inputs) == 3
    assert parsed.entry.condition.op == "cross_above"
    assert parsed.exit.stop is not None
    assert parsed.exit.stop.k == Decimal("2.0")
    assert parsed.structure_hash == sample_spec.structure_hash
    assert parsed.params_hash == sample_spec.params_hash
    assert parsed.strategy_id == sample_spec.strategy_id


def test_structure_hash_invariance_under_param_change(sample_spec: StrategySpec) -> None:
    initial_struct_hash = sample_spec.structure_hash
    initial_strat_id = sample_spec.strategy_id

    # Mutate parameters only
    modified_dict = sample_spec.to_dict()
    modified_dict["parameters"] = {"fast.period": "25", "slow.period": "60"}
    modified_spec = parse_strategy_spec(modified_dict)

    # Structure hash must remain bit-exact identical
    assert modified_spec.structure_hash == initial_struct_hash
    # But params hash and overall strategy_id must change
    assert modified_spec.params_hash != sample_spec.params_hash
    assert modified_spec.strategy_id != initial_strat_id


def test_canonical_json_key_order_invariance() -> None:
    dict_a = {"b": 2, "a": 1, "c": {"y": "yes", "x": "no"}}
    dict_b = {"a": 1, "c": {"x": "no", "y": "yes"}, "b": 2}

    assert canonical_json(dict_a) == canonical_json(dict_b)


def test_forbidden_fields_rejected() -> None:
    base_dict = {
        "schema_version": "strategy-spec/1",
        "strategy_key": "test_strat",
        "hypothesis_id": str(uuid4()),
        "hypothesis_lineage_id": str(uuid4()),
        "universe": {"instruments": ["BTC/USD"], "timeframes": ["H1"]},
        "inputs": [{"id": "x", "feature": "ema@1.0.0"}],
        "entry": {"condition": {"op": "gt", "a": "x", "b": "0"}},
        "exit": {},
    }

    forbidden_variants = [
        {"target_return": "0.02"},
        {"daily_quota": 5},
        {"daily_target": "100USD"},
        {"min_trades_per_day": 10},
        {"code": "def run(): pass"},
        {"callback": "my_function"},
        {"script": "import os"},
    ]

    for variant in forbidden_variants:
        bad_dict = dict(base_dict)
        bad_dict.update(variant)
        with pytest.raises(ForbiddenFieldError):
            validate_spec_dict(bad_dict)


def test_invalid_feature_ref_format(sample_spec: StrategySpec) -> None:
    bad_dict = sample_spec.to_dict()
    bad_dict["inputs"][0]["feature"] = "ema_invalid_version"

    with pytest.raises(InvalidFeatureRefError):
        parse_strategy_spec(bad_dict)


def test_negative_lag_rejected(sample_spec: StrategySpec) -> None:
    bad_dict = sample_spec.to_dict()
    bad_dict["entry"]["condition"]["lag"] = -1

    with pytest.raises(SchemaValidationError, match="lag cannot be negative"):
        parse_strategy_spec(bad_dict)


def test_invalid_side_rejected(sample_spec: StrategySpec) -> None:
    bad_dict = sample_spec.to_dict()
    bad_dict["universe"]["allowed_sides"] = ["both"]

    with pytest.raises(SchemaValidationError, match="must be 'long' or 'short'"):
        parse_strategy_spec(bad_dict)


def test_float_rejected_in_canonical_json() -> None:
    payload = {"price": 100.5}  # binary float
    with pytest.raises(SchemaValidationError, match="Floats prohibited"):
        canonical_json(payload)


def test_trailing_stop_activation_r_validation() -> None:
    # Default activation_r is 1.0
    spec_default = TrailingStopSpec(type="atr_trail", k=Decimal("2.0"), atr_id="atr_val")
    assert spec_default.activation_r == Decimal("1.0")

    # Explicit positive activation_r
    spec_custom = TrailingStopSpec(
        type="atr_trail", k=Decimal("2.0"), activation_r=Decimal("1.5"), atr_id="atr_val"
    )
    assert spec_custom.activation_r == Decimal("1.5")

    # Negative activation_r rejected
    with pytest.raises(
        SchemaValidationError, match="Trailing stop activation_r cannot be negative"
    ):
        TrailingStopSpec(
            type="atr_trail", k=Decimal("2.0"), activation_r=Decimal("-0.1"), atr_id="atr_val"
        )


def test_trailing_stop_activation_r_parsing_and_serialization(sample_spec: StrategySpec) -> None:
    spec_dict = sample_spec.to_dict()
    assert spec_dict["exit"]["trailing_stop"]["activation_r"] == "1.0"

    # Roundtrip retains activation_r
    parsed = parse_strategy_spec(spec_dict)
    assert parsed.exit.trailing_stop is not None
    assert parsed.exit.trailing_stop.activation_r == Decimal("1.0")

    # Explicit custom activation_r parsed correctly
    spec_dict["exit"]["trailing_stop"]["activation_r"] = "2.5"
    parsed_custom = parse_strategy_spec(spec_dict)
    assert parsed_custom.exit.trailing_stop is not None
    assert parsed_custom.exit.trailing_stop.activation_r == Decimal("2.5")

    # Omitting activation_r defaults to 1.0
    del spec_dict["exit"]["trailing_stop"]["activation_r"]
    parsed_default = parse_strategy_spec(spec_dict)
    assert parsed_default.exit.trailing_stop is not None
    assert parsed_default.exit.trailing_stop.activation_r == Decimal("1.0")


def test_sequential_then_rule_parsing_and_serialization(sample_spec: StrategySpec) -> None:
    # Update entry condition to sequential then rule
    spec_dict = sample_spec.to_dict()
    spec_dict["entry"]["condition"] = {
        "op": "then",
        "setup": {"op": "gt", "a": "fast", "b": "slow", "lag": 0},
        "trigger": {"op": "lt", "a": "rsi", "b": "30", "lag": 0},
        "max_lag": 4,
    }

    parsed = parse_strategy_spec(spec_dict)
    assert parsed.entry.condition.op == "then"
    assert parsed.entry.condition.max_lag == 4
    assert parsed.entry.condition.setup is not None
    assert parsed.entry.condition.setup.op == "gt"
    assert parsed.entry.condition.trigger is not None
    assert parsed.entry.condition.trigger.op == "lt"

    # Verify JSON roundtrip
    roundtripped = parse_strategy_spec(parsed.to_json())
    assert roundtripped.entry.condition.op == "then"
    assert roundtripped.entry.condition.max_lag == 4
    assert roundtripped.entry.condition.setup is not None
    assert roundtripped.entry.condition.setup.a == "fast"


def test_exit_target_r_validation_and_serialization(sample_spec: StrategySpec) -> None:
    # Validation: target_r <= 0 is rejected
    with pytest.raises(SchemaValidationError, match="target_r must be positive"):
        ExitRuleSpec(target_r=Decimal("0"))

    with pytest.raises(SchemaValidationError, match="target_r must be positive"):
        ExitRuleSpec(target_r=Decimal("-1.5"))

    # Serialization and Parsing
    spec_dict = sample_spec.to_dict()
    spec_dict["exit"]["target_r"] = "2.0"

    parsed = parse_strategy_spec(spec_dict)
    assert parsed.exit.target_r == Decimal("2.0")

    roundtripped = parse_strategy_spec(parsed.to_json())
    assert roundtripped.exit.target_r == Decimal("2.0")
    assert roundtripped.to_dict()["exit"]["target_r"] == "2.0"
