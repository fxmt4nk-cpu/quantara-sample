#!/usr/bin/env python3
"""Founder Review & Strategy Enrollment Gatekeeper (Phase 9).

Enforces institutional HITL governance:
1. Lists validated candidates in PENDING_FOUNDER_AUTHORIZATION status with cryptographic evidence.
2. Enforces explicit founder confirmation ('confirm: YES') before enrolling into forward paper soak.
3. Strictly rejects non-production origins (test, synthetic, cloned) and duplicate strategy hashes.
4. Enforces Fortress risk policy and daily enrollment quotas.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

_repo_root = Path(__file__).resolve().parent.parent
_src_dir = _repo_root / "src"
if str(_src_dir) not in sys.path:
    sys.path.insert(0, str(_src_dir))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(_repo_root / ".env")

from sqlalchemy import Connection, text  # noqa: E402

from quantara.database import create_database_engine  # noqa: E402
from quantara.fortress.types import FortressPolicyConfig  # noqa: E402
from quantara.strategies.spec import classify_strategy_origin  # noqa: E402
from quantara.trading.enrollment import PaperEnrollmentGate  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("founder_review")

DEFAULT_PAPER_ACCOUNT = UUID("a0000000-0000-4000-8000-000000000001")  # QUANTARA_PAPER_PRIMARY


def get_candidates(conn: Connection) -> list[dict[str, Any]]:
    """Retrieve all validated candidates with evidence packets and enrollment status."""
    query = text(
        """
        SELECT p.strategy_id, p.structure_hash, p.promoted_by, p.promoted_at,
               p.origin, p.spec_json,
               ep.evidence_hash, ep.packet_json, ep.signer_key_id,
               EXISTS(
                   SELECT 1 FROM trading.enrolled_strategies es
                   WHERE es.strategy_id = p.strategy_id AND es.active = TRUE
               ) AS is_enrolled
        FROM registry.promoted_strategies p
        LEFT JOIN LATERAL (
            SELECT evidence_hash, packet_json, signer_key_id
            FROM registry.evidence_packets
            WHERE strategy_id = p.strategy_id
            ORDER BY submitted_at DESC LIMIT 1
        ) ep ON TRUE
        ORDER BY p.promoted_at DESC
        """
    )
    rows = conn.execute(query).fetchall()
    candidates: list[dict[str, Any]] = []

    for r in rows:
        strat_id = str(r[0])
        struct_hash = str(r[1] or "")
        promoted_by = str(r[2] or "")
        promoted_at = r[3].isoformat() if r[3] else None
        db_origin = str(r[4] or "")
        _ = r[5]
        ep_hash = str(r[6] or "")
        packet_raw = r[7]
        signer_id = str(r[8] or "")
        is_enrolled = bool(r[9])

        origin = classify_strategy_origin(strat_id, db_origin)

        packet_data: dict[str, Any] = {}
        if packet_raw:
            packet_data = json.loads(packet_raw) if isinstance(packet_raw, str) else dict(packet_raw)

        metrics = packet_data.get("metrics", {})
        status = "ENROLLED" if is_enrolled else "PENDING_FOUNDER_AUTHORIZATION"

        candidates.append({
            "strategy_id": strat_id,
            "structure_hash": struct_hash,
            "origin": origin,
            "status": status,
            "promoted_by": promoted_by,
            "promoted_at": promoted_at,
            "evidence_hash": ep_hash,
            "signer_key_id": signer_id,
            "dataset_manifest_hash": packet_data.get("dataset_manifest_hash", "UNKNOWN"),
            "code_commit_hash": packet_data.get("code_commit_hash", "UNKNOWN"),
            "signed_scope_id": packet_data.get("signed_scope_id", "UNKNOWN"),
            "mean_test_sharpe": metrics.get("mean_test_sharpe", 0.0),
            "holdout_sharpe": metrics.get("holdout_sharpe", 0.0),
            "wfo_efficiency": metrics.get("wfo_efficiency_ratio", 0.0),
            "worst_drawdown": metrics.get("worst_drawdown_pct", 0.0),
        })

    return candidates


def review_candidate(strategy_id: str, conn: Connection) -> dict[str, Any] | None:
    """Fetch detailed verification dossier for a specific candidate."""
    candidates = get_candidates(conn)
    for c in candidates:
        if c["strategy_id"] == strategy_id:
            return c
    return None


def enroll_candidate(
    strategy_id: str,
    account_id: UUID,
    reason: str,
    conn: Connection,
    enrolled_by: str = "founder_hitl",
) -> None:
    """Execute authorized enrollment with strict provenance and diversity checks."""
    # 1. Fetch candidate
    candidate = review_candidate(strategy_id, conn)
    if not candidate:
        raise ValueError(f"Strategy '{strategy_id}' not found in promoted candidate registry.")

    # 2. Strict Origin Check
    if candidate["origin"] != "production":
        raise PermissionError(
            f"Enrollment rejected: strategy '{strategy_id}' has non-production origin '{candidate['origin']}'. "
            "Only genuine 'production' candidates may enter forward paper soak."
        )

    # 3. Already enrolled check
    if candidate["status"] == "ENROLLED":
        raise ValueError(f"Strategy '{strategy_id}' is already actively enrolled.")

    # 4. Duplicate Structure Hash Check
    dup_query = text(
        """
        SELECT es.strategy_id FROM trading.enrolled_strategies es
        JOIN registry.promoted_strategies ps ON es.strategy_id = ps.strategy_id
        WHERE es.account_id = :account_id AND es.active = TRUE AND ps.structure_hash = :struct_hash
        """
    )
    existing_dup = conn.execute(
        dup_query,
        {"account_id": account_id, "struct_hash": candidate["structure_hash"]},
    ).fetchone()
    if existing_dup:
        raise ValueError(
            f"Diversity violation: strategy '{strategy_id}' shares identical structure_hash "
            f"'{candidate['structure_hash']}' with already enrolled strategy '{existing_dup[0]}'."
        )

    # 5. Enroll via PaperEnrollmentGate
    gate = PaperEnrollmentGate(engine=conn.engine)
    policy = FortressPolicyConfig(
        max_drawdown_pct=Decimal("0.04"),
        max_daily_loss_pct=Decimal("0.02"),
    )
    gate.bulk_enroll_strategies(
        strategy_ids=[strategy_id],
        account_id=account_id,
        policy_config=policy,
        enrolled_by=enrolled_by,
        founder_authorized=True,
        authorization_reason=reason,
        connection=conn,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Founder Review and Strategy Paper Enrollment CLI")
    parser.add_argument("--list", action="store_true", help="List all candidates and authorization statuses")
    parser.add_argument("--review", metavar="STRATEGY_ID", help="Review detailed evidence dossier for a strategy")
    parser.add_argument("--enroll", metavar="STRATEGY_ID", help="Enroll a candidate into forward paper soak")
    parser.add_argument("--account-id", default=str(DEFAULT_PAPER_ACCOUNT), help="Target paper account UUID")
    parser.add_argument("--reason", help="Mandatory documented audit reason for enrollment")
    parser.add_argument("--confirm", help="Must be 'YES' to confirm founder authorization")
    parser.add_argument("--json", action="store_true", help="Output results in JSON format")

    args = parser.parse_args()

    engine = create_database_engine()

    with engine.begin() as conn:
        if args.list:
            candidates = get_candidates(conn)
            if args.json:
                print(json.dumps(candidates, indent=2))
                return 0

            print("\n" + "=" * 90)
            print("🏛️  QUANTARA FOUNDER STRATEGY CANDIDATE REVIEW LEDGER")
            print("=" * 90)
            print(f"{'Strategy ID':<35} {'Origin':<12} {'Status':<30} {'OOS Sharpe':<10}")
            print("-" * 90)
            for c in candidates:
                print(f"{c['strategy_id']:<35} {c['origin']:<12} {c['status']:<30} {c['mean_test_sharpe']:<10.2f}")
            print("=" * 90 + "\n")
            return 0

        if args.review:
            cand = review_candidate(args.review, conn)
            if not cand:
                logger.error("Strategy '%s' not found.", args.review)
                return 1
            if args.json:
                print(json.dumps(cand, indent=2))
                return 0

            print("\n" + "=" * 70)
            print(f"📋 EVIDENCE DOSSIER: {cand['strategy_id']}")
            print("=" * 70)
            print(f"Origin:                {cand['origin']}")
            print(f"Status:                {cand['status']}")
            print(f"Structure Hash:        {cand['structure_hash']}")
            print(f"Dataset Manifest Hash: {cand['dataset_manifest_hash']}")
            print(f"Code Commit Hash:      {cand['code_commit_hash']}")
            print(f"Signed Scope ID:       {cand['signed_scope_id']}")
            print(f"Mean Test Sharpe:      {cand['mean_test_sharpe']:.2f}")
            print(f"Holdout Sharpe:        {cand['holdout_sharpe']:.2f}")
            print(f"WFO Efficiency Ratio:  {cand['wfo_efficiency']:.2f}")
            print(f"Worst Drawdown:        {cand['worst_drawdown']:.2f}%")
            print("=" * 70 + "\n")
            return 0

        if args.enroll:
            if args.confirm != "YES":
                logger.error("Enrollment requires explicit founder confirmation: pass --confirm YES")
                return 1
            if not args.reason or not args.reason.strip():
                logger.error("Enrollment requires documented audit reason: pass --reason '<audit reason>'")
                return 1

            acc_uuid = UUID(args.account_id)
            try:
                enroll_candidate(
                    strategy_id=args.enroll,
                    account_id=acc_uuid,
                    reason=args.reason,
                    conn=conn,
                )
                logger.info(
                    "✓ Strategy '%s' successfully enrolled into paper account %s by Founder HITL authorization.",
                    args.enroll,
                    acc_uuid,
                )
                return 0
            except Exception as e:
                logger.error("✗ Enrollment failed: %s", e)
                return 1

    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
