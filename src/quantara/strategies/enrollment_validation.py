"""Strategy enrollment validation utilities (ADR-11 compliance).

Validates strategy keys for uniqueness, proper formatting, and completeness
before enrollment to prevent duplicate or truncated keys in the registry.
"""

from __future__ import annotations

import json
import re
from pathlib import Path


def validate_strategy_key(strategy_key: str, asset: str | None = None) -> tuple[bool, str]:
    """
    Validate that strategy_key is properly formatted and complete.

    Args:
        strategy_key: The strategy key to validate
        asset: Optional asset symbol (e.g., "XAU/USD", "EUR/USD")

    Returns:
        (is_valid, error_message) - error_message is empty if valid

    Rules:
        - Must be lowercase with underscores only (no truncation markers like trailing __)
        - Must not end with _u, _us, _eur (truncation indicators)
        - If asset provided, should contain recognizable asset components
        - Must be at least 10 characters (prevents over-truncation)
    """
    if not strategy_key:
        return False, "strategy_key cannot be empty"

    if len(strategy_key) < 10:
        return False, f"strategy_key '{strategy_key}' is too short (minimum 10 characters)"

    # Check for truncation markers
    if strategy_key.endswith("__"):
        return False, f"strategy_key '{strategy_key}' ends with '__' (truncation marker)"

    if re.search(r"_(u|us|eur|gbp|jpy|xau|btc)$", strategy_key):
        # Ends with partial asset symbol
        return (
            False,
            f"strategy_key '{strategy_key}' appears truncated (ends with partial asset symbol)",
        )

    # Check for valid characters
    if not re.match(r"^[a-z0-9_]+$", strategy_key):
        return (
            False,
            f"strategy_key '{strategy_key}' contains invalid characters (use lowercase, digits, underscores only)",
        )

    # If asset provided, check it's represented
    if asset:
        asset_clean = asset.upper().replace("/", "").replace("-", "")
        key_upper = strategy_key.upper()

        # Check if asset symbols are present
        has_asset_ref = any(
            symbol in key_upper
            for symbol in [asset_clean, asset.upper().split("/")[0], asset.upper()]
        )

        if not has_asset_ref:
            return False, f"strategy_key '{strategy_key}' does not reference asset '{asset}'"

    return True, ""


def check_enrollment_registry(enrolled_file: Path) -> list[str]:
    """
    Check enrolled_strategies.json for duplicate or invalid keys.

    Args:
        enrolled_file: Path to enrolled_strategies.json

    Returns:
        List of validation error messages (empty if all valid)
    """
    if not enrolled_file.exists():
        return []

    try:
        data = json.loads(enrolled_file.read_text(encoding="utf-8"))
    except Exception as exc:
        return [f"Failed to read {enrolled_file}: {exc}"]

    errors: list[str] = []
    keys_seen: set[str] = set()

    for key, info in data.items():
        if not isinstance(info, dict):
            continue

        strategy_key = info.get("strategy_key", key)
        asset = info.get("asset")

        # Check for key mismatch (dict key vs strategy_key field)
        if strategy_key != key:
            errors.append(f"Key mismatch: dict key '{key}' != strategy_key field '{strategy_key}'")

        # Check for duplicates
        if strategy_key in keys_seen:
            errors.append(f"Duplicate strategy_key: '{strategy_key}'")
        keys_seen.add(strategy_key)

        # Validate format
        is_valid, error_msg = validate_strategy_key(strategy_key, asset)
        if not is_valid:
            errors.append(error_msg)

    return errors
