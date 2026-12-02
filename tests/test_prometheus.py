"""Unit tests for PROMETHEUS hypothesis engine and NIM discovery adapter."""

from __future__ import annotations

import json
from unittest.mock import MagicMock
from uuid import uuid4

from quantara.ai.nim_client import NimClient
from quantara.control.discord_transport import DiscordTransport
from quantara.discovery.nim_adapter import NimDiscoveryClient
from quantara.discovery.types import (
    DiscoveryPromptManifest,
    HypothesisRegistration,
    LLMModelConfig,
)
from quantara.factory.prometheus import (
    MarketPremiseTheme,
    PrometheusHypothesisEngine,
)
from quantara.strategies.spec import parse_strategy_spec


def test_nim_discovery_client_fallback():
    client = NimDiscoveryClient(nim_client=NimClient(api_key=""))

    hypo = HypothesisRegistration(
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        title="Test Sweep",
        description="Test desc",
        target_asset_classes=("FX",),
        rationale="Liquidity sweep rationale",
        author="TEST",
    )
    manifest = DiscoveryPromptManifest(
        hypothesis=hypo,
        allowed_features=("ema@1.0.0", "atr@1.0.0"),
        allowed_templates=("standard_single_order@1",),
        allowed_instruments=("USD/JPY",),
        allowed_timeframes=("M5",),
        system_rules="Rules",
        prompt_fingerprint="fp123",
    )
    config = LLMModelConfig(model_name="mock", temperature=0.0)

    raw_json = client.generate(manifest, config)
    parsed = json.loads(raw_json)

    assert "strategy_spec" in parsed
    assert parsed["strategy_spec"]["schema_version"] == "strategy-spec/1"
    assert parsed["strategy_spec"]["hypothesis_id"] == str(hypo.hypothesis_id)


def test_nim_discovery_client_with_live_response():
    mock_nim = MagicMock()
    canned_payload = {
        "strategy_spec": {
            "schema_version": "strategy-spec/1",
            "strategy_key": "nim_generated_sweep",
            "hypothesis_id": "11111111-1111-1111-1111-111111111111",
            "hypothesis_lineage_id": "22222222-2222-2222-2222-222222222222",
            "universe": {
                "instruments": ["USD/JPY"],
                "timeframes": ["M5"],
                "allowed_sides": ["long"],
            },
            "inputs": [
                {
                    "id": "fast_ema",
                    "feature": "ema@1.0.0",
                    "series": "close",
                    "params": {"period": "9"},
                },
                {
                    "id": "atr_val",
                    "feature": "atr@1.0.0",
                    "series": "ohlcv",
                    "params": {"period": "14"},
                },
            ],
            "entry": {
                "condition": {"op": "gt", "a": "fast_ema", "b": "150.0", "lag": 0},
                "filters": [],
            },
            "exit": {
                "stop": {"type": "atr_multiple", "atr_id": "atr_val", "k": "1.5"},
                "time_stop_bars": 24,
            },
            "execution": {"template": "standard_single_order@1"},
            "risk_and_sizing": {"sizing_model": "fixed_fractional@1"},
            "parameters": {"fast_period": "9"},
        },
        "search_space": {"fast_period": [8, 9, 10]},
        "reasoning": "Valid test candidate.",
    }
    # Simulate NIM wrapping in markdown fences
    mock_nim.is_configured.return_value = True
    mock_nim.chat_completion_sync.return_value = f"```json\n{json.dumps(canned_payload)}\n```"

    client = NimDiscoveryClient(nim_client=mock_nim)
    hypo = HypothesisRegistration(
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        title="Test",
        description="Desc",
        target_asset_classes=("FX",),
        rationale="Rat",
        author="TEST",
    )
    manifest = DiscoveryPromptManifest(
        hypothesis=hypo,
        allowed_features=("ema@1.0.0",),
        allowed_templates=("standard_single_order@1",),
        allowed_instruments=("USD/JPY",),
        allowed_timeframes=("M5",),
        system_rules="Rules",
        prompt_fingerprint="fp123",
    )
    res_str = client.generate(manifest, LLMModelConfig(model_name="mock"))
    parsed = json.loads(res_str)
    assert parsed["strategy_spec"]["strategy_key"] == "nim_generated_sweep"


def test_prometheus_formulate_hypothesis():
    engine = PrometheusHypothesisEngine()
    hypo = engine.formulate_hypothesis(
        theme=MarketPremiseTheme.LONDON_SWEEP,
        instrument="XAU/USD",
        timeframe="M5",
    )
    assert "London Open Liquidity Sweep" in hypo.title
    assert "XAU/USD" in hypo.title
    assert "Liquidity vacuum sweep" in hypo.rationale
    assert hypo.author == "PROMETHEUS-NIM-AI"


def test_prometheus_synthesize_and_save(tmp_path):
    mock_discord = MagicMock(spec=DiscordTransport)
    mock_discord.post_embed.return_value = True

    engine = PrometheusHypothesisEngine(discord_transport=mock_discord)
    result = engine.synthesize_candidate(
        theme=MarketPremiseTheme.VOLATILITY_EXPANSION,
        instrument="USD/JPY",
        timeframe="M5",
    )

    assert result.strategy_spec is not None
    assert result.strategy_spec.schema_version == "strategy-spec/1"
    assert result.strategy_spec.structure_hash != ""

    # Verify Discord broadcast was triggered
    mock_discord.post_embed.assert_called_once()
    args, kwargs = mock_discord.post_embed.call_args
    assert args[0] == "hypothesis-intake"
    assert "PROMETHEUS // Hypothesis Registered" in args[1]["title"]

    # Verify saving to disk
    out_file = engine.save_spec_to_disk(result.strategy_spec, tmp_path)
    assert out_file.exists()

    # Verify reloaded spec
    with open(out_file, encoding="utf-8") as f:
        reloaded = parse_strategy_spec(f.read())
    assert reloaded.strategy_key == result.strategy_spec.strategy_key
