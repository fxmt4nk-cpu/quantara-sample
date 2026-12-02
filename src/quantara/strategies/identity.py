"""Cryptographic strategy identity and canonical serialization (Phase 5, ADR-11)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

from quantara.strategies.errors import SchemaValidationError

__all__ = [
    "StrategyIdentity",
    "canonical_json",
    "compute_params_hash",
    "compute_strategy_id",
    "compute_structure_hash",
]


def _normalize_obj(value: Any, path: str = "") -> Any:
    """Normalize objects for canonical JSON serialization, rejecting floats."""
    if isinstance(value, float):
        where = f" at {path}" if path else ""
        raise SchemaValidationError(
            f"Floats prohibited in strategy identity{where}; use Decimal or str"
        )
    if isinstance(value, Decimal):
        # Format Decimal consistently as string or normalized format
        return str(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Mapping):
        normalized_dict = {}
        for k, v in value.items():
            if not isinstance(k, str):
                where = f" at {path}.{k}" if path else f" for key {k!r}"
                raise SchemaValidationError(
                    f"Mapping keys must be strings (got {type(k).__name__}){where}"
                )
            normalized_dict[k] = _normalize_obj(v, f"{path}.{k}" if path else k)
        return dict(sorted(normalized_dict.items()))

    if isinstance(value, (list, tuple)):
        return [_normalize_obj(item, f"{path}[{i}]") for i, item in enumerate(value)]
    return value


def canonical_json(payload: Mapping[str, Any]) -> str:
    """Generate deterministically formatted canonical JSON string.

    Keys are recursively sorted, whitespace stripped, non-string keys rejected,
    floats rejected, and NaN/Inf forbidden.
    """
    normalized = _normalize_obj(payload)
    try:
        return json.dumps(
            normalized,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise SchemaValidationError(f"Strategy payload must be JSON serializable: {exc}") from exc


def compute_structure_hash(spec_dict: Mapping[str, Any]) -> str:
    """Compute SHA-256 hash over StrategySpec structure (excluding parameters)."""
    # Clone spec dict excluding variable parameters
    clean_dict = dict(spec_dict)
    clean_dict.pop("parameters", None)
    clean_dict.pop("strategy_id", None)
    clean_dict.pop("structure_hash", None)
    clean_dict.pop("params_hash", None)

    serialized = canonical_json(clean_dict)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def compute_params_hash(parameters: Mapping[str, Any]) -> str:
    """Compute SHA-256 hash over strategy parameters."""
    serialized = canonical_json(dict(parameters))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def compute_strategy_id(structure_hash: str, params_hash: str) -> str:
    """Compute canonical strategy_id from structure and parameter hashes."""
    combined = f"{structure_hash}:{params_hash}".encode()
    return hashlib.sha256(combined).hexdigest()


@dataclass(frozen=True, slots=True)
class StrategyIdentity:
    """Cryptographic identity of a strategy instance."""

    structure_hash: str
    params_hash: str
    strategy_id: str

    @classmethod
    def from_spec(
        cls, spec_dict: Mapping[str, Any], parameters: Mapping[str, Any]
    ) -> StrategyIdentity:
        struct_hash = compute_structure_hash(spec_dict)
        p_hash = compute_params_hash(parameters)
        strat_id = compute_strategy_id(struct_hash, p_hash)
        return cls(
            structure_hash=struct_hash,
            params_hash=p_hash,
            strategy_id=strat_id,
        )
