"""Quantara Discovery Agent subsystem (Phase 5, ADR-11, ADR-15)."""

from __future__ import annotations

from quantara.discovery.adapter import (
    CandidateParsingError,
    DiscoveryAgentAdapter,
    LLMClientProtocol,
    MockOmniRouteClient,
)
from quantara.discovery.manifests import compile_discovery_manifest
from quantara.discovery.types import (
    DiscoveryPromptManifest,
    GeneratedCandidateResponse,
    HypothesisRegistration,
    LLMModelConfig,
)

__all__ = [
    "CandidateParsingError",
    "DiscoveryAgentAdapter",
    "DiscoveryPromptManifest",
    "GeneratedCandidateResponse",
    "HypothesisRegistration",
    "LLMClientProtocol",
    "LLMModelConfig",
    "MockOmniRouteClient",
    "compile_discovery_manifest",
]
