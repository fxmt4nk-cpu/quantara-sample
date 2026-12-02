"""Data contracts and schemas for Discovery Agent interface (Phase 5, ADR-11, ADR-15)."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

__all__ = [
    "DiscoveryPromptManifest",
    "GeneratedCandidateResponse",
    "HypothesisRegistration",
    "LLMModelConfig",
]


@dataclass(frozen=True, slots=True)
class LLMModelConfig:
    """OmniRoute LLM provider and model configuration."""

    model_name: str
    temperature: float = 0.0
    max_tokens: int = 4096
    model_version: str = "omniroute@1.0.0"

    def __post_init__(self) -> None:
        if not self.model_name:
            raise ValueError("model_name cannot be empty")
        if self.temperature < 0.0 or self.temperature > 1.0:
            raise ValueError("temperature must be in [0.0, 1.0]")


@dataclass(frozen=True, slots=True)
class HypothesisRegistration:
    """Pre-registered root economic premise or anomaly hypothesis (ADR-13)."""

    hypothesis_id: UUID
    hypothesis_lineage_id: UUID
    title: str
    description: str
    target_asset_classes: tuple[str, ...]
    rationale: str
    author: str

    def __post_init__(self) -> None:
        if not self.title.strip():
            raise ValueError("title cannot be empty")
        if not self.description.strip():
            raise ValueError("description cannot be empty")


@dataclass(frozen=True, slots=True)
class DiscoveryPromptManifest:
    """Structured context prompt manifest provided to Discovery Agent LLM."""

    hypothesis: HypothesisRegistration
    allowed_features: tuple[str, ...]  # e.g. ("ema@1.0.0", "atr@1.0.0", "rsi@1.0.0")
    allowed_templates: tuple[str, ...]  # e.g. ("signal.ema_cross@1", "signal.rsi_reversion@1")
    allowed_instruments: tuple[str, ...]
    allowed_timeframes: tuple[str, ...]
    system_rules: str
    prompt_fingerprint: str


@dataclass(frozen=True, slots=True)
class GeneratedCandidateResponse:
    """Structured response parsed from LLM discovery output."""

    raw_response_text: str
    strategy_spec_json: str
    search_space_json: str
    reasoning: str
    is_valid_json: bool
