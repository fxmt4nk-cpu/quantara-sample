"""Tests for Milestone M8: Discovery Agent Adapter (OmniRoute LLM Interface & Manifests)."""

from __future__ import annotations

import json
from uuid import uuid4

import pytest

from quantara.discovery import (
    CandidateParsingError,
    DiscoveryAgentAdapter,
    HypothesisRegistration,
    LLMModelConfig,
    MockOmniRouteClient,
    compile_discovery_manifest,
)
from quantara.strategies.spec import StrategySpec


@pytest.fixture
def sample_hypothesis() -> HypothesisRegistration:
    return HypothesisRegistration(
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        title="Momentum Breakout in High Volatility Regimes",
        description="EMA crossover momentum produces positive alpha in trending crypto.",
        target_asset_classes=("crypto",),
        rationale="Empirical momentum persistence following volatility expansion.",
        author="quantara_researcher",
    )


def test_compile_discovery_manifest(sample_hypothesis: HypothesisRegistration) -> None:
    config = LLMModelConfig(model_name="claude-3-7-sonnet", temperature=0.1)
    manifest = compile_discovery_manifest(sample_hypothesis, config)

    assert manifest.hypothesis == sample_hypothesis
    assert "ema@1.0.0" in manifest.allowed_features
    assert "signal.ema_cross@1" in manifest.allowed_templates
    assert len(manifest.prompt_fingerprint) == 64


def test_discovery_agent_adapter_compiles_valid_candidate(
    sample_hypothesis: HypothesisRegistration,
) -> None:
    config = LLMModelConfig(model_name="claude-3-7-sonnet", temperature=0.0)
    manifest = compile_discovery_manifest(sample_hypothesis, config)

    client = MockOmniRouteClient()
    adapter = DiscoveryAgentAdapter(client, config)

    strat_spec, response = adapter.discover_candidate(manifest)

    assert isinstance(strat_spec, StrategySpec)
    assert strat_spec.strategy_key == "ai_ema_cross_candidate"
    assert strat_spec.hypothesis_id == sample_hypothesis.hypothesis_id
    assert strat_spec.hypothesis_lineage_id == sample_hypothesis.hypothesis_lineage_id
    assert response.is_valid_json is True
    assert "fast_period" in response.search_space_json


def test_discovery_agent_adapter_strips_markdown_fences(
    sample_hypothesis: HypothesisRegistration,
) -> None:
    config = LLMModelConfig(model_name="claude-3-7-sonnet")
    manifest = compile_discovery_manifest(sample_hypothesis, config)

    default_client = MockOmniRouteClient()
    valid_json = default_client.generate(manifest, config)
    fenced_output = f"```json\n{valid_json}\n```"

    fenced_client = MockOmniRouteClient(canned_response=fenced_output)
    adapter = DiscoveryAgentAdapter(fenced_client, config)

    strat_spec, response = adapter.discover_candidate(manifest)
    assert isinstance(strat_spec, StrategySpec)
    assert response.is_valid_json is True


def test_discovery_agent_adapter_rejects_malformed_json(
    sample_hypothesis: HypothesisRegistration,
) -> None:
    config = LLMModelConfig(model_name="claude-3-7-sonnet")
    manifest = compile_discovery_manifest(sample_hypothesis, config)

    bad_client = MockOmniRouteClient(canned_response="{malformed_json: true")
    adapter = DiscoveryAgentAdapter(bad_client, config)

    with pytest.raises(CandidateParsingError, match="not valid JSON"):
        adapter.discover_candidate(manifest)


def test_discovery_agent_adapter_rejects_invalid_strategy_schema(
    sample_hypothesis: HypothesisRegistration,
) -> None:
    config = LLMModelConfig(model_name="claude-3-7-sonnet")
    manifest = compile_discovery_manifest(sample_hypothesis, config)

    bad_schema_payload = {
        "strategy_spec": {
            "schema_version": "invalid_version",
            "strategy_key": "bad_strat",
        }
    }
    bad_client = MockOmniRouteClient(canned_response=json.dumps(bad_schema_payload))
    adapter = DiscoveryAgentAdapter(bad_client, config)

    with pytest.raises(CandidateParsingError, match="Failed to compile StrategySpec"):
        adapter.discover_candidate(manifest)


def test_discovery_adapter_sanitizes_ohlcv_feature_and_series(
    sample_hypothesis: HypothesisRegistration,
) -> None:
    config = LLMModelConfig(model_name="claude-3-7-sonnet")
    manifest = compile_discovery_manifest(sample_hypothesis, config)

    payload = {
        "strategy_spec": {
            "strategy_key": "ai_sanitized_strat",
            "inputs": [
                {"id": "spurious_ohlcv", "feature": "ohlcv", "series": "ohlcv"},
                {
                    "id": "rsi_val",
                    "feature": "rsi@1.0.0",
                    "series": "ohlcv",
                    "params": {"period": "14"},
                },
            ],
            "entry": {
                "condition": {"op": "lt", "a": "rsi_val", "b": "30", "lag": 0},
                "filters": [],
            },
            "exit": {
                "signal": {"op": "gt", "a": "rsi_val", "b": "70", "lag": 0},
                "stop": {"type": "fixed_pct", "k": "0.02"},
            },
        }
    }
    client = MockOmniRouteClient(canned_response=json.dumps(payload))
    adapter = DiscoveryAgentAdapter(client, config)
    spec, _ = adapter.discover_candidate(manifest)

    # Should have removed the spurious non-versioned "ohlcv" input
    assert len(spec.inputs) == 1
    assert spec.inputs[0].id == "rsi_val"
    assert spec.inputs[0].series == "close"


def test_discovery_adapter_resolves_compound_indicator_operands(
    sample_hypothesis: HypothesisRegistration,
) -> None:
    config = LLMModelConfig(model_name="claude-3-7-sonnet")
    manifest = compile_discovery_manifest(sample_hypothesis, config)

    payload = {
        "strategy_spec": {
            "strategy_key": "ai_donchian_break",
            "inputs": [
                {
                    "id": "donchian_val",
                    "feature": "donchian@1.0.0",
                    "series": "close",
                    "params": {"high_period": "20", "low_period": "20"},
                },
            ],
            "entry": {
                "condition": {"op": "cross_above", "a": "close", "b": "donchian_upper", "lag": 0},
                "filters": [
                    {"op": "gt", "a": "close", "b": "donchian_val_middle", "lag": 0},
                ],
            },
            "exit": {
                "signal": {"op": "cross_below", "a": "close", "b": "donchian.lower", "lag": 0},
                "stop": {"type": "fixed_pct", "k": "0.02"},
            },
        }
    }
    client = MockOmniRouteClient(canned_response=json.dumps(payload))
    adapter = DiscoveryAgentAdapter(client, config)
    spec, _ = adapter.discover_candidate(manifest)

    # All compound operands must be normalized to donchian_val.<field>
    assert spec.entry.condition is not None
    assert spec.entry.condition.b == "donchian_val.upper"
    assert len(spec.entry.filters) == 1
    assert spec.entry.filters[0].b == "donchian_val.middle"
    assert spec.exit.signal is not None
    assert spec.exit.signal.b == "donchian_val.lower"


def test_discovery_adapter_auto_heals_versioned_feature_operands(
    sample_hypothesis: HypothesisRegistration,
) -> None:
    config = LLMModelConfig(model_name="claude-3-7-sonnet")
    manifest = compile_discovery_manifest(sample_hypothesis, config)

    payload = {
        "strategy_spec": {
            "strategy_key": "ai_ema_versioned_heal",
            "inputs": [
                {
                    "id": "atr_val",
                    "feature": "atr@1.0.0",
                    "series": "close",
                    "params": {"period": "14"},
                },
            ],
            "entry": {
                "condition": {"op": "cross_above", "a": "close", "b": "ema@1.0.0", "lag": 0},
                "filters": [],
            },
            "exit": {
                "signal": {"op": "cross_below", "a": "close", "b": "ema@1.0.0", "lag": 0},
                "stop": {"type": "fixed_pct", "k": "0.02"},
            },
        }
    }
    client = MockOmniRouteClient(canned_response=json.dumps(payload))
    adapter = DiscoveryAgentAdapter(client, config)
    spec, _ = adapter.discover_candidate(manifest)

    assert spec.entry.condition is not None
    assert spec.entry.condition.b == "ema_val"
    assert spec.exit.signal is not None
    assert spec.exit.signal.b == "ema_val"
    assert any(inp.id == "ema_val" for inp in spec.inputs)


def test_discovery_adapter_auto_heals_undeclared_donchian_and_atr_stop(
    sample_hypothesis: HypothesisRegistration,
) -> None:
    config = LLMModelConfig(model_name="claude-3-7-sonnet")
    manifest = compile_discovery_manifest(sample_hypothesis, config)

    payload = {
        "strategy_spec": {
            "strategy_key": "ai_donchian_auto_heal",
            "inputs": [],
            "entry": {
                "condition": {"op": "cross_above", "a": "close", "b": "donchian@1.0.0", "lag": 0},
                "filters": [],
            },
            "exit": {
                "signal": {
                    "op": "cross_below",
                    "a": "close",
                    "b": "donchian@1.0.0.lower",
                    "lag": 0,
                },
                "stop": {"type": "atr_multiple", "atr_id": "atr@1.0.0", "k": "1.5"},
            },
        }
    }
    client = MockOmniRouteClient(canned_response=json.dumps(payload))
    adapter = DiscoveryAgentAdapter(client, config)
    spec, _ = adapter.discover_candidate(manifest)

    assert spec.entry.condition is not None
    assert spec.entry.condition.b == "donchian_val.upper"
    assert spec.exit.signal is not None
    assert spec.exit.signal.b == "donchian_val.lower"
    assert any(inp.id == "donchian_val" for inp in spec.inputs)
    assert spec.exit.stop is not None
    assert spec.exit.stop.atr_id == "atr_val"
    assert any(inp.id == "atr_val" for inp in spec.inputs)


def test_discovery_adapter_auto_heals_fast_slow_series_shorthands(
    sample_hypothesis: HypothesisRegistration,
) -> None:
    config = LLMModelConfig(model_name="claude-3-7-sonnet")
    manifest = compile_discovery_manifest(sample_hypothesis, config)

    payload = {
        "strategy_spec": {
            "strategy_key": "ai_fast_slow_heal",
            "inputs": [],
            "entry": {
                "condition": {
                    "op": "cross_above",
                    "a": "fast_series",
                    "b": "slow_series",
                    "lag": 0,
                },
                "filters": [],
            },
            "exit": {
                "signal": {"op": "cross_below", "a": "fast_series", "b": "slow_series", "lag": 0},
                "stop": {"type": "fixed_pct", "k": "0.02"},
            },
        }
    }
    client = MockOmniRouteClient(canned_response=json.dumps(payload))
    adapter = DiscoveryAgentAdapter(client, config)
    spec, _ = adapter.discover_candidate(manifest)

    assert spec.entry.condition is not None
    assert spec.entry.condition.a == "fast_ema"
    assert spec.entry.condition.b == "slow_ema"
    assert spec.exit.signal is not None
    assert spec.exit.signal.a == "fast_ema"
    assert spec.exit.signal.b == "slow_ema"
    assert any(inp.id == "fast_ema" for inp in spec.inputs)
    assert any(inp.id == "slow_ema" for inp in spec.inputs)


def test_discovery_adapter_parses_concatenated_thought_and_strategy_objects(
    sample_hypothesis: HypothesisRegistration,
) -> None:
    config = LLMModelConfig(model_name="claude-3-7-sonnet")
    manifest = compile_discovery_manifest(sample_hypothesis, config)

    # Mimics LLM outputting thought JSON object followed immediately by strategy_spec JSON object
    raw_response = (
        '{"thought": "I will construct a momentum strategy with trailing commas."}\n'
        "{\n"
        '  "strategy_spec": {\n'
        '    "strategy_key": "ai_concatenated_parse",\n'
        '    "inputs": [\n'
        '      {"id": "atr_val", "feature": "atr@1.0.0", "series": "close", '
        '"params": {"period": "14"}},\n'
        "    ],\n"
        '    "entry": {\n'
        '      "condition": {"op": "gt", "a": "close", "b": "open", "lag": 0},\n'
        '      "filters": [],\n'
        "    },\n"
        '    "exit": {\n'
        '      "signal": {"op": "lt", "a": "close", "b": "open", "lag": 0},\n'
        '      "stop": {"type": "atr_multiple", "atr_id": "atr_val", "k": "1.5"},\n'
        "    },\n"
        "  },\n"
        '  "search_space": {},\n'
        '  "reasoning": "Valid reasoning",\n'
        "}\n"
    )
    client = MockOmniRouteClient(canned_response=raw_response)
    adapter = DiscoveryAgentAdapter(client, config)
    spec, response = adapter.discover_candidate(manifest)

    assert spec.strategy_key == "ai_concatenated_parse"
    assert response.is_valid_json is True


def test_discovery_adapter_heals_missing_commas_in_json(
    sample_hypothesis: HypothesisRegistration,
) -> None:
    config = LLMModelConfig(model_name="claude-3-7-sonnet")
    manifest = compile_discovery_manifest(sample_hypothesis, config)

    # Missing commas between line items
    raw_response = (
        "{\n"
        '  "strategy_spec": {\n'
        '    "strategy_key": "ai_missing_commas_heal"\n'
        '    "inputs": [\n'
        '      {"id": "atr_val", "feature": "atr@1.0.0", "series": "close", '
        '"params": {"period": "14"}}\n'
        "    ]\n"
        '    "entry": {\n'
        '      "condition": {"op": "gt", "a": "close", "b": "open", "lag": 0}\n'
        '      "filters": []\n'
        "    }\n"
        '    "exit": {\n'
        '      "signal": {"op": "lt", "a": "close", "b": "open", "lag": 0}\n'
        '      "stop": {"type": "atr_multiple", "atr_id": "atr_val", "k": "1.5"}\n'
        "    }\n"
        "  }\n"
        '  "search_space": {}\n'
        '  "reasoning": "Missing commas healed"\n'
        "}\n"
    )
    client = MockOmniRouteClient(canned_response=raw_response)
    adapter = DiscoveryAgentAdapter(client, config)
    spec, response = adapter.discover_candidate(manifest)

    assert spec.strategy_key == "ai_missing_commas_heal"
    assert response.is_valid_json is True


def test_discovery_adapter_heals_internal_quotes_in_reasoning(
    sample_hypothesis: HypothesisRegistration,
) -> None:
    config = LLMModelConfig(model_name="claude-3-7-sonnet")
    manifest = compile_discovery_manifest(sample_hypothesis, config)

    # Internal quotes in reasoning string
    raw_response = (
        "{\n"
        '  "strategy_spec": {\n'
        '    "strategy_key": "ai_internal_quotes_heal",\n'
        '    "inputs": [\n'
        '      {"id": "atr_val", "feature": "atr@1.0.0", "series": "close", '
        '"params": {"period": "14"}}\n'
        "    ],\n"
        '    "entry": {\n'
        '      "condition": {"op": "gt", "a": "close", "b": "open", "lag": 0},\n'
        '      "filters": []\n'
        "    },\n"
        '    "exit": {\n'
        '      "signal": {"op": "lt", "a": "close", "b": "open", "lag": 0},\n'
        '      "stop": {"type": "atr_multiple", "atr_id": "atr_val", "k": "1.5"}\n'
        "    }\n"
        "  },\n"
        '  "search_space": {},\n'
        '  "reasoning": "This strategy trades "breakouts" when market expands."\n'
        "}\n"
    )
    client = MockOmniRouteClient(canned_response=raw_response)
    adapter = DiscoveryAgentAdapter(client, config)
    spec, response = adapter.discover_candidate(manifest)

    assert spec.strategy_key == "ai_internal_quotes_heal"
    assert response.is_valid_json is True
    assert "breakouts" in response.reasoning
