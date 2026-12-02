"""In-memory searchable registry and prompt contextualizer for trading concepts."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import Path

from quantara.factory.ontology.loader import (
    compile_ontology_catalog,
    load_concepts_from_json,
)
from quantara.factory.ontology.models import ConceptSchema

logger = logging.getLogger("quantara.factory.ontology.registry")

__all__ = ["ConceptRegistry", "get_default_ontology_registry"]

_DEFAULT_CATALOG_PATH = (
    Path(__file__).resolve().parents[4] / "data" / "ontology" / "ict_concepts.json"
)
_TMP_CONCEPTS_DIR = Path("/tmp/ict-knowledge-library/concepts")


class ConceptRegistry:
    """Searchable in-memory registry of canonical trading concepts."""

    def __init__(self, concepts: Sequence[ConceptSchema] = ()) -> None:
        self._concepts: dict[str, ConceptSchema] = {}
        self._alias_map: dict[str, str] = {}
        self._category_map: dict[str, list[str]] = {}
        self._tag_map: dict[str, list[str]] = {}

        for c in concepts:
            self.register(c)

    def register(self, concept: ConceptSchema) -> None:
        """Register a ConceptSchema into lookup indices."""
        cid = concept.id.lower()
        self._concepts[cid] = concept

        # Register direct title
        self._alias_map[concept.title.lower()] = cid

        # Register aliases
        for alias in concept.aliases:
            self._alias_map[alias.lower()] = cid

        # Register category
        cat = concept.category.lower()
        if cat not in self._category_map:
            self._category_map[cat] = []
        self._category_map[cat].append(cid)

        # Register tags
        for t in concept.tags:
            tag = t.lower()
            if tag not in self._tag_map:
                self._tag_map[tag] = []
            self._tag_map[tag].append(cid)

    def __len__(self) -> int:
        return len(self._concepts)

    def get(self, key: str) -> ConceptSchema | None:
        """Lookup concept by exact ID or alias."""
        clean = key.lower().strip()
        if clean in self._concepts:
            return self._concepts[clean]
        cid = self._alias_map.get(clean)
        if cid and cid in self._concepts:
            return self._concepts[cid]
        return None

    def all_concepts(self) -> list[ConceptSchema]:
        """Return all registered concepts."""
        return list(self._concepts.values())

    def get_by_category(self, category_prefix: str) -> list[ConceptSchema]:
        """Return concepts matching category prefix (e.g. '07-order-blocks' or 'order-blocks')."""
        prefix = category_prefix.lower()
        matches: list[ConceptSchema] = []
        for cat, ids in self._category_map.items():
            if prefix in cat:
                matches.extend(self._concepts[cid] for cid in ids if cid in self._concepts)
        return matches

    def get_by_tag(self, tag: str) -> list[ConceptSchema]:
        """Return concepts tagged with the specified tag."""
        t = tag.lower().strip()
        ids = self._tag_map.get(t, [])
        return [self._concepts[cid] for cid in ids if cid in self._concepts]

    def get_high_confidence(self) -> list[ConceptSchema]:
        """Return verified concepts marked with high ICT confidence."""
        return [c for c in self._concepts.values() if c.confidence == "high"]

    def get_context_for_theme(self, theme_str: str, max_concepts: int = 3) -> str:
        """Produce structured prompt context for Prometheus hypothesis formulation."""
        th = theme_str.lower()
        candidates: list[ConceptSchema] = []

        if "sweep" in th or "liquidity" in th:
            candidates.extend(self.get_by_tag("liquidity"))
            candidates.extend(self.get_by_category("stop-runs"))
        if "order" in th or "pullback" in th or "ob" in th:
            candidates.extend(self.get_by_category("order-blocks"))
        if "fvg" in th or "gap" in th:
            candidates.extend(self.get_by_category("fair-value-gaps"))
        if "range" in th or "session" in th:
            candidates.extend(self.get_by_category("asian-range"))
            candidates.extend(self.get_by_category("sessions"))

        # Fallback to high confidence foundational setups if no direct match
        if not candidates:
            candidates = self.get_high_confidence()

        # Deduplicate while preserving order
        seen: set[str] = set()
        selected: list[ConceptSchema] = []
        for c in candidates:
            if c.id not in seen:
                seen.add(c.id)
                selected.append(c)
                if len(selected) >= max_concepts:
                    break

        if not selected:
            return ""

        blocks = []
        for c in selected:
            criteria_str = (
                "\n".join(f"  - {cr}" for cr in c.formal_criteria[:3])
                if c.formal_criteria
                else "  - (No formal criteria)"
            )
            def_snippet = c.definition.replace("\n", " ")[:200]
            block = (
                f"### Concept: {c.title} "
                f"(Category: {c.category}, Confidence: {c.confidence.upper()})\n"
                f"Definition: {def_snippet}...\n"
                f"Formal Criteria:\n{criteria_str}"
            )
            blocks.append(block)

        return "\n\n".join(blocks)


_DEFAULT_REGISTRY: ConceptRegistry | None = None


def get_default_ontology_registry() -> ConceptRegistry:
    """Return globally cached default ConceptRegistry instance."""
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is not None:
        return _DEFAULT_REGISTRY

    # 1. Try loading from compiled JSON
    if _DEFAULT_CATALOG_PATH.exists():
        try:
            concepts = load_concepts_from_json(_DEFAULT_CATALOG_PATH)
            _DEFAULT_REGISTRY = ConceptRegistry(concepts)
            return _DEFAULT_REGISTRY
        except Exception as exc:
            logger.warning("Failed loading concepts from JSON: %s", exc)

    # 2. Try compiling from /tmp/ict-knowledge-library/concepts
    if _TMP_CONCEPTS_DIR.exists():
        try:
            concepts = compile_ontology_catalog(_TMP_CONCEPTS_DIR, _DEFAULT_CATALOG_PATH)
            _DEFAULT_REGISTRY = ConceptRegistry(concepts)
            return _DEFAULT_REGISTRY
        except Exception as exc:
            logger.warning("Failed compiling concepts from /tmp: %s", exc)

    # 3. Fallback empty registry
    _DEFAULT_REGISTRY = ConceptRegistry(())
    return _DEFAULT_REGISTRY
