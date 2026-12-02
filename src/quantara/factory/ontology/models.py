"""Domain models for Prometheus hypothesis ontology schemas (ADR-10, ADR-13)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

__all__ = ["ConceptSchema"]


@dataclass(frozen=True, slots=True)
class ConceptSchema:
    """Formal schema for an ICT trading concept (from Karpathy-style wiki corpus)."""

    id: str  # e.g. "bullish-order-block"
    title: str  # e.g. "Bullish Order Block"
    category: str  # e.g. "07-order-blocks"
    aliases: tuple[str, ...] = ()
    confidence: str = "medium"  # "high", "medium", "low", "unverified"
    year_introduced: int | None = None
    year_refined: int | None = None
    source_ids: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    definition: str = ""
    formal_criteria: tuple[str, ...] = ()
    unverifiable_warning: str | None = None
    relative_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Convert schema to serializable dictionary."""
        return {
            "id": self.id,
            "title": self.title,
            "category": self.category,
            "aliases": list(self.aliases),
            "confidence": self.confidence,
            "year_introduced": self.year_introduced,
            "year_refined": self.year_refined,
            "source_ids": list(self.source_ids),
            "tags": list(self.tags),
            "definition": self.definition,
            "formal_criteria": list(self.formal_criteria),
            "unverifiable_warning": self.unverifiable_warning,
            "relative_path": self.relative_path,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ConceptSchema:
        """Hydrate schema from dictionary."""
        return cls(
            id=data["id"],
            title=data["title"],
            category=data["category"],
            aliases=tuple(data.get("aliases", ())),
            confidence=data.get("confidence", "medium"),
            year_introduced=data.get("year_introduced"),
            year_refined=data.get("year_refined"),
            source_ids=tuple(data.get("source_ids", ())),
            tags=tuple(data.get("tags", ())),
            definition=data.get("definition", ""),
            formal_criteria=tuple(data.get("formal_criteria", ())),
            unverifiable_warning=data.get("unverifiable_warning"),
            relative_path=data.get("relative_path", ""),
        )
