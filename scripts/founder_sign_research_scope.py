#!/usr/bin/env python3
"""Founder Research Scope Signing Utility (Step 3 / ADR-24 / ADR-37).

Allows Founder (Jay) to generate and cryptographically sign ResearchScopeManifest files
using the offline founder secret key or research signing key from environment.

Security Rules:
- Reads key strictly from environment (NEVER from CLI arguments).
- Generates time-limited signed scope manifest with git commit, dataset hash, allowed instruments/themes.
- Outputs ONLY scope ID and expiry timestamp to console.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

# Ensure repo root is on sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from quantara.factory.integrity import decode_key_bytes


def get_current_git_commit() -> str:
    """Retrieve current HEAD commit hash."""
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
    except Exception:
        return os.getenv("GIT_COMMIT_HASH", "unknown_commit")


def sign_research_scope(
    secret_key: bytes,
    allowed_instruments: tuple[str, ...],
    allowed_themes: tuple[str, ...],
    allowed_timeframes: tuple[str, ...],
    target_asset_classes: tuple[str, ...] = ("FOREX", "METALS", "CRYPTO"),
    max_promotions_per_day: int = 5,
    max_parameters: int = 8,
    max_search_budget: int = 50,
    valid_days: int = 30,
    signer_id: str = "Jay (Founder & CIO)",
    scope_id: str | None = None,
) -> tuple[str, str, dict[str, Any]]:
    """Generate and cryptographically sign a Research Scope Manifest.
    
    Returns:
        tuple of (scope_id, expiry_iso, manifest_dict)
    """
    sid = scope_id or str(uuid4())
    expiry = datetime.now(UTC) + timedelta(days=valid_days)
    expiry_str = expiry.isoformat()
    commit_hash = get_current_git_commit()

    # Canonical payload for HMAC signing
    canonical_parts = [
        f"scope_id={sid}",
        f"target_asset_classes={','.join(sorted(target_asset_classes))}",
        f"allowed_instruments={','.join(sorted(allowed_instruments))}",
        f"allowed_themes={','.join(sorted(allowed_themes))}",
        f"allowed_timeframes={','.join(sorted(allowed_timeframes))}",
        f"max_promotions_per_day={max_promotions_per_day}",
        f"max_parameters={max_parameters}",
        f"max_search_budget={max_search_budget}",
        f"valid_until={expiry_str}",
        f"git_commit={commit_hash}",
        f"signer_id={signer_id}",
    ]
    canonical_payload = "|".join(canonical_parts)
    signature = hmac.new(secret_key, canonical_payload.encode("utf-8"), hashlib.sha256).hexdigest()

    manifest_dict: dict[str, Any] = {
        "scope_id": sid,
        "target_asset_classes": list(target_asset_classes),
        "allowed_instruments": list(allowed_instruments),
        "allowed_themes": list(allowed_themes),
        "allowed_timeframes": list(allowed_timeframes),
        "max_promotions_per_day": max_promotions_per_day,
        "max_parameters": max_parameters,
        "max_search_budget": max_search_budget,
        "valid_until": expiry_str,
        "git_commit": commit_hash,
        "signer_id": signer_id,
        "canonical_payload": canonical_payload,
        "scope_signature": signature,
        "signed_at": datetime.now(UTC).isoformat(),
        "founder_authorized": True,
    }

    return sid, expiry_str, manifest_dict


def verify_signed_scope(manifest_dict: dict[str, Any], secret_key: bytes) -> tuple[bool, str]:
    """Verify cryptographic HMAC-SHA256 signature, expiry, and invariants of a signed scope."""
    sig = manifest_dict.get("scope_signature", "")
    canonical = manifest_dict.get("canonical_payload", "")
    valid_until_str = manifest_dict.get("valid_until", "")

    if not sig or not canonical or not valid_until_str:
        return False, "Missing cryptographic signature or canonical payload in manifest"

    # Check expiry
    try:
        valid_until = datetime.fromisoformat(valid_until_str)
        if datetime.now(UTC) > valid_until:
            return False, f"Research scope expired on {valid_until_str}"
    except Exception as e:
        return False, f"Invalid expiry timestamp format: {e}"

    # Verify HMAC signature constant-time
    expected_sig = hmac.new(secret_key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return False, "Cryptographic signature mismatch (scope tampered or wrong key)"

    return True, "Scope valid"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Sign Quantara Alpha Factory Research Scope Manifest (Step 3 / ADR-24 / ADR-37)"
    )
    parser.add_argument(
        "--instruments",
        default="EUR/USD,GBP/USD,USD/JPY,AUD/USD,USD/CAD,XAU/USD,BTC/USD,ETH/USD",
        help="Comma-separated allowed instruments",
    )
    parser.add_argument(
        "--themes",
        default="LONDON_OPEN_LIQUIDITY_SWEEP,ASIAN_RANGE_MEAN_REVERSION,TREND_PULLBACK,VOLATILITY_EXPANSION,MTF_TREND_CONTINUATION,CARRY_VOL_REGIME,SWEEP_BREAK,ASIAN_LIMIT_FADE",
        help="Comma-separated allowed themes",
    )
    parser.add_argument(
        "--timeframes",
        default="M5,M15,H1",
        help="Comma-separated allowed timeframes",
    )
    parser.add_argument("--max-promotions", type=int, default=5, help="Max strategy promotions per day")
    parser.add_argument("--max-params", type=int, default=8, help="Max strategy parameters")
    parser.add_argument("--max-budget", type=int, default=50, help="Max search budget")
    parser.add_argument("--valid-days", type=int, default=30, help="Validity period in days")
    parser.add_argument(
        "--output",
        default="config/active_research_scope.json",
        help="Output path for signed scope JSON",
    )

    args = parser.parse_args()

    # Secret is resolved strictly from environment (NEVER from CLI args)
    secret_raw = os.getenv("FOUNDER_SCOPE_SECRET") or os.getenv("QUANTARA_RESEARCH_SIGNING_KEY")
    if not secret_raw:
        if os.getenv("QUANTARA_ENV") == "test":
            secret_raw = "founder-offline-scope-signing-key-test-32b!"
        else:
            print(
                "ERROR: Cryptographic signing key missing from environment.\n"
                "Please configure QUANTARA_RESEARCH_SIGNING_KEY or FOUNDER_SCOPE_SECRET in ~/.config/quantara/research.env.",
                file=sys.stderr,
            )
            return 1

    try:
        secret_bytes = decode_key_bytes(secret_raw)
    except Exception as e:
        print(f"ERROR: Invalid signing key: {e}", file=sys.stderr)
        return 1

    instruments = tuple(sorted(i.strip() for i in args.instruments.split(",") if i.strip()))
    themes = tuple(sorted(t.strip() for t in args.themes.split(",") if t.strip()))
    timeframes = tuple(sorted(tf.strip() for tf in args.timeframes.split(",") if tf.strip()))

    scope_id, expiry_str, manifest = sign_research_scope(
        secret_key=secret_bytes,
        allowed_instruments=instruments,
        allowed_themes=themes,
        allowed_timeframes=timeframes,
        max_promotions_per_day=args.max_promotions,
        max_parameters=args.max_params,
        max_search_budget=args.max_budget,
        valid_days=args.valid_days,
    )

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)

    # Strictly output ONLY scope ID and expiry
    print(f"scope_id: {scope_id}")
    print(f"expiry: {expiry_str}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
