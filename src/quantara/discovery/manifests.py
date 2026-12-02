"""Discovery prompt generator and manifest compiler (Phase 5, ADR-11, ADR-15).

Invariants:
1. Pure functions compiling context manifests.
2. Sanitizes input prompts and injects strict AST/JSON DSL constraints.
3. Computes deterministic prompt fingerprint via research.identity.prompt_fingerprint.
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from quantara.discovery.types import (
    DiscoveryPromptManifest,
    HypothesisRegistration,
    LLMModelConfig,
)
from quantara.research.identity import prompt_fingerprint
from quantara.strategies.templates import BUILTIN_TEMPLATES

__all__ = ["compile_discovery_manifest"]

SYSTEM_DISCOVERY_RULES = """
You are a quantitative researcher generating machine-readable StrategySpec JSON documents.
Rules:
1. Output ONLY valid JSON matching StrategySpec schema. Zero Python, zero commentary.
2. Logic is strictly declared using pre-registered feature identifiers and templates.
3. Every parameter MUST be declared inside the search space grid.
4. Condition operators ('op') MUST ONLY be one of: 'cross_above', 'cross_below', 'gt', 'gte', 'lt', 'lte', 'eq', 'neq', or sequential 'then'. NEVER use 'or' or 'and' as condition operators; secondary conditions must be placed in the entry 'filters' list.
"""


def compile_discovery_manifest(
    hypothesis: HypothesisRegistration,
    config: LLMModelConfig,
    allowed_features: Sequence[str] = ("ema@1.0.0", "atr@1.0.0", "rsi@1.0.0"),
    allowed_instruments: Sequence[str] = ("BTC/USD", "ETH/USD"),
    allowed_timeframes: Sequence[str] = ("H1", "D1"),
) -> DiscoveryPromptManifest:
    """Compile deterministic prompt manifest for Discovery Agent LLM."""
    prompt_payload = {
        "hypothesis_id": str(hypothesis.hypothesis_id),
        "lineage_id": str(hypothesis.hypothesis_lineage_id),
        "title": hypothesis.title,
        "description": hypothesis.description,
        "allowed_features": sorted(allowed_features),
        "allowed_templates": sorted(BUILTIN_TEMPLATES),
        "allowed_instruments": sorted(allowed_instruments),
        "allowed_timeframes": sorted(allowed_timeframes),
        "system_rules": SYSTEM_DISCOVERY_RULES.strip(),
    }

    raw_text = json.dumps(prompt_payload, sort_keys=True, separators=(",", ":"))
    p_fingerprint = prompt_fingerprint(
        text=raw_text,
        params={"temperature": config.temperature, "max_tokens": config.max_tokens},
        model_version=config.model_version,
    )

    return DiscoveryPromptManifest(
        hypothesis=hypothesis,
        allowed_features=tuple(sorted(allowed_features)),
        allowed_templates=tuple(sorted(BUILTIN_TEMPLATES)),
        allowed_instruments=tuple(sorted(allowed_instruments)),
        allowed_timeframes=tuple(sorted(allowed_timeframes)),
        system_rules=SYSTEM_DISCOVERY_RULES.strip(),
        prompt_fingerprint=p_fingerprint,
    )
