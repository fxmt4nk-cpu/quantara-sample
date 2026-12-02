#!/usr/bin/env python3
"""Founder Research Scope Signing Utility (Phase 4 / ADR-24).

Allows Founder (Jay) to generate and cryptographically sign ResearchScopeManifest files
using an offline founder secret key. Enforces ADR-24 cryptographic verification.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

# Ensure repo root is on sys.path
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from quantara.factory.types import ResearchScopeManifest


def sign_scope(
    secret_key: bytes,
    scope_id: str,
    target_asset_classes: tuple[str, ...],
    allowed_instruments: tuple[str, ...],
    allowed_timeframes: tuple[str, ...],
    max_parameters: int = 8,
    max_search_budget: int = 50,
    min_wfo_folds: int = 5,
    min_placebo_trials: int = 1000,
    valid_days: int = 30,
) -> tuple[ResearchScopeManifest, str, dict[str, Any]]:
    """Generate and cryptographically sign a ResearchScopeManifest."""
    from uuid import UUID

    valid_until = datetime.now(UTC) + timedelta(days=valid_days)
    scope = ResearchScopeManifest(
        scope_id=UUID(scope_id),
        target_asset_classes=target_asset_classes,
        allowed_instruments=allowed_instruments,
        allowed_timeframes=allowed_timeframes,
        max_parameters=max_parameters,
        max_search_budget=max_search_budget,
        min_wfo_folds=min_wfo_folds,
        min_placebo_trials=min_placebo_trials,
        founder_authorized=True,
    )

    canonical = scope.canonical_string() + f"|valid_until={valid_until.strftime('%Y-%m-%d')}"
    signature = hmac.new(secret_key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()

    manifest_dict = {
        "scope_id": str(scope.scope_id),
        "target_asset_classes": list(scope.target_asset_classes),
        "allowed_instruments": list(scope.allowed_instruments),
        "allowed_timeframes": list(scope.allowed_timeframes),
        "max_parameters": scope.max_parameters,
        "max_search_budget": scope.max_search_budget,
        "min_wfo_folds": scope.min_wfo_folds,
        "min_placebo_trials": scope.min_placebo_trials,
        "founder_authorized": scope.founder_authorized,
        "valid_until": valid_until.isoformat(),
        "canonical_payload": canonical,
        "scope_signature": signature,
        "signed_at": datetime.now(UTC).isoformat(),
        "signer": "Jay (Founder & CIO)",
    }

    return scope, signature, manifest_dict


from quantara.factory.scope_security import verify_scope


def main() -> None:
    parser = argparse.ArgumentParser(description="Sign Quantara Alpha Factory Research Scope Manifest (ADR-24)")
    parser.add_argument("--instruments", default="EUR/USD,GBP/USD,USD/JPY,AUD/USD,USD/CAD,XAU/USD,BTC/USD,ETH/USD", help="Comma-separated allowed instruments")
    parser.add_argument("--timeframes", default="M5,M15,H1", help="Comma-separated allowed timeframes")
    parser.add_argument("--assets", default="FOREX,METALS,CRYPTO", help="Comma-separated target asset classes")
    parser.add_argument("--max-budget", type=int, default=50, help="Max search budget")
    parser.add_argument("--max-params", type=int, default=8, help="Max strategy parameters")
    parser.add_argument("--valid-days", type=int, default=30, help="Validity period in days")
    parser.add_argument("--secret", default=None, help="Founder secret key (defaults to FOUNDER_SCOPE_SECRET env)")
    parser.add_argument("--output", default="config/active_research_scope.json", help="Output path for signed scope JSON")

    args = parser.parse_args()

    secret = args.secret or os.getenv("FOUNDER_SCOPE_SECRET")
    if not secret:
        # If in development/test, provide deterministic default with warning
        if os.getenv("QUANTARA_ENV") == "test":
            secret = "founder-offline-scope-signing-key-test-32b!"
        else:
            print("ERROR: FOUNDER_SCOPE_SECRET is required. Provide --secret or set FOUNDER_SCOPE_SECRET.", file=sys.stderr)
            sys.exit(1)

    secret_bytes = secret.encode("utf-8")
    instruments = tuple(i.strip() for i in args.instruments.split(","))
    timeframes = tuple(t.strip() for t in args.timeframes.split(","))
    assets = tuple(a.strip() for a in args.assets.split(","))

    scope_id = str(uuid4())
    _, signature, manifest = sign_scope(
        secret_key=secret_bytes,
        scope_id=scope_id,
        target_asset_classes=assets,
        allowed_instruments=instruments,
        allowed_timeframes=timeframes,
        max_parameters=args.max_params,
        max_search_budget=args.max_budget,
        valid_days=args.valid_days,
    )

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)

    print(f"✅ Signed Research Scope Manifest written to: {out_path}")
    print(f"Scope ID: {scope_id}")
    print(f"Valid Until: {manifest['valid_until']}")
    print(f"Signature (HMAC-SHA256): {signature}")


if __name__ == "__main__":
    main()
