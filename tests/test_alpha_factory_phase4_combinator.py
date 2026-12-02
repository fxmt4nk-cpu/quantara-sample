"""Unit tests for Phase 4: Combinator Theme Generator, Novelty Filters & Mutation."""

from __future__ import annotations

import os
from decimal import Decimal
from uuid import uuid4

import pytest

from quantara.discovery.adapter import MockOmniRouteClient
from quantara.discovery.types import DiscoveryPromptManifest, HypothesisRegistration, LLMModelConfig
from quantara.factory.prometheus import (
    ALLOWED_ROTATION_INSTRUMENTS,
    CombinatorThemeGenerator,
    ExitComponent,
    FilterComponent,
    PrometheusHypothesisEngine,
    SessionComponent,
    TriggerComponent,
    _validate_symbol_allowed,
    check_candidate_novelty,
    get_rotation_parameters,
)
from quantara.strategies.templates import build_mtf_consensus_spec


def test_absolute_sol_ban_in_prometheus():
    for banned in ("SOL/USD", "SOLUSDT", "sol/usd", "SOL", "SOL_USD"):
        with pytest.raises(ValueError, match="strictly excluded"):
            _validate_symbol_allowed(banned)


def test_combinator_economic_coherence():
    # 1. Asian session: breakouts prohibited
    assert not CombinatorThemeGenerator.is_coherent(
        trigger=TriggerComponent.DONCHIAN_BREAKOUT,
        filters=(),
        exit_comp=ExitComponent.TRAILING_STOP_ATR,
        session=SessionComponent.ASIAN,
    )
    # Asian session: mean-reversion allowed
    assert CombinatorThemeGenerator.is_coherent(
        trigger=TriggerComponent.MEAN_REVERSION_BAND,
        filters=(),
        exit_comp=ExitComponent.TRAILING_STOP_ATR,
        session=SessionComponent.ASIAN,
    )

    # 2. London open: mean-reversion prohibited
    assert not CombinatorThemeGenerator.is_coherent(
        trigger=TriggerComponent.MEAN_REVERSION_BAND,
        filters=(),
        exit_comp=ExitComponent.TRAILING_STOP_ATR,
        session=SessionComponent.LONDON_OPEN,
    )
    # London open: sweep allowed
    assert CombinatorThemeGenerator.is_coherent(
        trigger=TriggerComponent.LIQUIDITY_SWEEP,
        filters=(),
        exit_comp=ExitComponent.TRAILING_STOP_ATR,
        session=SessionComponent.LONDON_OPEN,
    )

    # 3. Complexity cap: > 2 filters prohibited (total > 3)
    assert not CombinatorThemeGenerator.is_coherent(
        trigger=TriggerComponent.LIQUIDITY_SWEEP,
        filters=(
            FilterComponent.MTF_TREND_BIAS,
            FilterComponent.VOLATILITY_EXPANSION,
            FilterComponent.REGIME_FILTER,
        ),
        exit_comp=ExitComponent.TRAILING_STOP_ATR,
        session=SessionComponent.LONDON_NY_OVERLAP,
    )


def test_combinator_theme_generation():
    theme = CombinatorThemeGenerator.generate_combinator_theme(seed=42)
    assert theme is not None
    assert theme.complexity <= 4
    assert theme.trigger in TriggerComponent
    assert theme.session in SessionComponent


def test_rotation_parameters():
    for i in range(16):
        inst, tf, temp = get_rotation_parameters(i)
        assert inst in ALLOWED_ROTATION_INSTRUMENTS
        assert "SOL" not in inst
        assert tf in ("M5", "M15", "H1")
        assert 0.1 <= temp <= 0.5


def test_candidate_novelty_filter():
    spec = build_mtf_consensus_spec(
        strategy_key="test_spec_001",
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        instruments=("EUR/USD",),
    )
    existing_hashes = {spec.structure_hash}

    # 1. Structure hash match rejects
    is_novel, reason = check_candidate_novelty(spec, existing_structure_hashes=existing_hashes)
    assert not is_novel
    assert "STRUCTURE_HASH_EXISTS" in reason

    # 2. Unique structure hash passes
    is_novel, reason = check_candidate_novelty(spec, existing_structure_hashes=set())
    assert is_novel
    assert reason is None

    # 3. Correlation filter: returns correlate > 0.85 rejects
    sample_returns_a = {i: Decimal("0.01") * i for i in range(25)}
    sample_returns_b = {i: Decimal("0.01") * i + Decimal("0.0001") for i in range(25)}
    existing_returns = {"existing_strat": sample_returns_b}

    is_novel, reason = check_candidate_novelty(
        spec,
        existing_structure_hashes=set(),
        candidate_returns=sample_returns_a,
        existing_returns=existing_returns,
        max_correlation_threshold=Decimal("0.85"),
    )
    assert not is_novel
    assert "CORRELATION_TOO_HIGH" in reason


def test_mutation_proposal():
    engine = PrometheusHypothesisEngine()
    spec = build_mtf_consensus_spec(
        strategy_key="base_strat",
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        instruments=("EUR/USD",),
    )
    mutated = engine.propose_mutation(spec, lineage_id=uuid4())
    assert mutated.strategy_key.startswith("base_strat_mut_")
    assert mutated.origin == "production"


def test_mock_omniroute_client_guards_production():
    client = MockOmniRouteClient()
    manifest = DiscoveryPromptManifest(
        hypothesis=HypothesisRegistration(
            hypothesis_id=uuid4(),
            hypothesis_lineage_id=uuid4(),
            title="Test",
            description="Test",
            target_asset_classes=("FX",),
            rationale="Test",
            author="Test",
        ),
        allowed_features=(),
        allowed_templates=(),
        allowed_instruments=("EUR/USD",),
        allowed_timeframes=("M15",),
        system_rules="",
        prompt_fingerprint="test",
    )
    config = LLMModelConfig(model_name="claude-3-5-sonnet")

    # Outside production, succeeds
    os.environ["QUANTARA_ENV"] = "development"
    res = client.generate(manifest, config)
    assert "strategy_spec" in res

    # In production, strictly forbidden
    os.environ["QUANTARA_ENV"] = "production"
    with pytest.raises(RuntimeError, match="strictly forbidden"):
        client.generate(manifest, config)

    # Clean up env
    os.environ.pop("QUANTARA_ENV", None)
