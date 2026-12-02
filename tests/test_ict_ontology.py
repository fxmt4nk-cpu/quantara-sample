"""Unit tests for ICT concept schema ingestion and ontology registry (ADR-10, ADR-13)."""

from __future__ import annotations

from pathlib import Path

from quantara.factory.ontology import (
    ConceptRegistry,
    ConceptSchema,
    get_default_ontology_registry,
    load_concepts_from_json,
)


def test_ontology_schema_hydration() -> None:
    schema = ConceptSchema(
        id="bullish-order-block",
        title="Bullish Order Block",
        category="07-order-blocks",
        aliases=("BOB", "demand OB"),
        confidence="high",
        year_introduced=2016,
        tags=("order-block", "bullish"),
        definition="Lowest candle with down close followed by displacement.",
        formal_criteria=("Lowest down candle near support", "Imbalance required"),
    )
    d = schema.to_dict()
    assert d["id"] == "bullish-order-block"
    assert d["confidence"] == "high"
    assert len(d["formal_criteria"]) == 2

    hydrated = ConceptSchema.from_dict(d)
    assert hydrated == schema


def test_compiled_catalog_ingests_287_concepts() -> None:
    catalog_path = Path("data/ontology/ict_concepts.json")
    assert catalog_path.exists(), "Precompiled catalog data/ontology/ict_concepts.json must exist"

    concepts = load_concepts_from_json(catalog_path)
    assert len(concepts) == 287, f"Expected exactly 287 concept schemas, got {len(concepts)}"

    registry = ConceptRegistry(concepts)
    assert len(registry) == 287

    # Test exact ID retrieval
    bob = registry.get("bullish-order-block")
    assert bob is not None
    assert bob.title == "Bullish Order Block"
    assert bob.category == "07-order-blocks"
    assert bob.confidence == "high"
    assert len(bob.formal_criteria) > 0

    # Test alias retrieval
    bob_alias = registry.get("bob")
    assert bob_alias is not None
    assert bob_alias.id == "bullish-order-block"

    # Test category search
    obs = registry.get_by_category("order-blocks")
    assert len(obs) >= 8

    # Test tag search
    foundational = registry.get_by_tag("foundational")
    assert len(foundational) > 0

    # Test high confidence filter
    high_conf = registry.get_high_confidence()
    assert len(high_conf) > 0
    assert all(c.confidence == "high" for c in high_conf)


def test_theme_context_generation() -> None:
    registry = get_default_ontology_registry()
    assert len(registry) >= 287

    ctx = registry.get_context_for_theme("London Open Liquidity Sweep", max_concepts=2)
    assert "Concept:" in ctx
    assert "Formal Criteria:" in ctx
