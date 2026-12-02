"""Prometheus Hypothesis Ontology (Phase 5 / ADR-10, ADR-13)."""

from __future__ import annotations

from quantara.factory.ontology.loader import (
    compile_ontology_catalog,
    load_concepts_from_dir,
    load_concepts_from_json,
    parse_concept_markdown,
)
from quantara.factory.ontology.models import ConceptSchema
from quantara.factory.ontology.registry import ConceptRegistry, get_default_ontology_registry

__all__ = [
    "ConceptSchema",
    "ConceptRegistry",
    "get_default_ontology_registry",
    "load_concepts_from_dir",
    "load_concepts_from_json",
    "parse_concept_markdown",
    "compile_ontology_catalog",
]
