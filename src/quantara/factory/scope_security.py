"""Cryptographic research scope signing and verification (ADR-24 / Phase 4)."""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime
from typing import Any


def verify_scope(manifest_dict: dict[str, Any], secret_key: bytes) -> bool:
    """Verify cryptographic HMAC-SHA256 signature and validity window of a scope manifest."""
    sig = manifest_dict.get("scope_signature", "")
    canonical = manifest_dict.get("canonical_payload", "")
    valid_until_str = manifest_dict.get("valid_until", "")

    if not sig or not canonical:
        return False

    if valid_until_str:
        valid_until = datetime.fromisoformat(valid_until_str)
        if datetime.now(UTC) > valid_until:
            return False

    expected_sig = hmac.new(secret_key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected_sig)
