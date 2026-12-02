"""Experiment identity and AI-configuration pinning (Phase 4 rulings R1, R5).

Pure functions only - no I/O, no clock, no randomness. Same inputs always
produce the same fingerprint, on every machine, so a rerun can prove it is
replaying the same experiment.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

__all__ = ["experiment_fingerprint", "prompt_fingerprint"]


def _require_text(value: str, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    if not value.strip():
        raise ValueError(f"{field} cannot be empty")
    return value


def _require_seed(seed: int) -> int:
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise ValueError("seed must be an int")
    return seed


def _validate_json_keys(value: Any, field: str, path: str = "") -> None:
    """Reject non-string mapping keys before serialisation.

    ``json.dumps`` coerces keys to strings, so ``{"1": x}`` and ``{1: x}``
    would otherwise hash to the same identity - two structurally different
    configs claiming to be the same experiment run (ARES P4-1 Issue 2).
    """
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                where = f"{path}.{key}" if path else repr(key)
                raise ValueError(
                    f"{field} keys must be strings (got {type(key).__name__} at {where})"
                )
            _validate_json_keys(item, field, f"{path}.{key}" if path else key)
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _validate_json_keys(item, field, f"{path}[{index}]")


def _canonical_bytes(payload: Mapping[str, Any], field: str) -> bytes:
    _validate_json_keys(payload, field)
    try:
        # allow_nan=False: NaN/Infinity are not valid JSON, so a fingerprint
        # over them could never be reproduced by any other verifier
        # (ARES P4-1 Issue 1).
        text = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be JSON-serialisable: {exc}") from exc
    return text.encode("utf-8")


def _fingerprint(payload: Mapping[str, Any], field: str) -> str:
    return hashlib.sha256(_canonical_bytes(payload, field)).hexdigest()


def experiment_fingerprint(
    code_revision: str,
    manifest_checksum: str,
    seed: int,
    config: Mapping[str, Any],
    data_version: str,
    prompt_ref: str,
) -> str:
    """Content hash over everything that defines an experiment run.

    Covers the six identity fields from ruling R1: code revision, manifest
    checksum, seed, config, data version and prompt/model reference. The payload
    is canonical JSON (sorted keys, no insignificant whitespace), so key order in
    ``config`` never changes the hash.
    """
    payload = {
        "code_revision": _require_text(code_revision, "code_revision"),
        "manifest_checksum": _require_text(manifest_checksum, "manifest_checksum"),
        "seed": _require_seed(seed),
        "config": dict(config),
        "data_version": _require_text(data_version, "data_version"),
        "prompt_ref": _require_text(prompt_ref, "prompt_ref"),
    }
    return _fingerprint(payload, "config")


def prompt_fingerprint(text: str, params: Mapping[str, Any], model_version: str) -> str:
    """SHA-256 pin over prompt text, call parameters and model version (R5)."""
    payload = {
        "text": _require_text(text, "text"),
        "params": dict(params),
        "model_version": _require_text(model_version, "model_version"),
    }
    return _fingerprint(payload, "params")
