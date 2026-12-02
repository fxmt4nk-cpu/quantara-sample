#!/opt/quantara/.venv-host/bin/python3
"""Audit non-production strategy enrollments across Quantara database.

Identifies all test, dogfood, and cloned strategy enrollments present in
production or forward-soak accounts.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_repo_root = Path(__file__).resolve().parent.parent
_src_dir = _repo_root / "src"
if str(_src_dir) not in sys.path:
    sys.path.insert(0, str(_src_dir))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(_repo_root / ".env")

from sqlalchemy import text  # noqa: E402

from quantara.database import create_database_engine  # noqa: E402
from quantara.strategies.spec import classify_strategy_origin  # noqa: E402
from quantara.trading.enrollment import is_explicit_test_account  # noqa: E402


def run_audit() -> dict[str, Any]:
    engine = create_database_engine()
    query = text(
        """
        SELECT e.strategy_id, e.account_id, COALESCE(a.account_name, p_acc.account_name, 'UNKNOWN') AS account_name,
               COALESCE(a.account_type, p_acc.account_type, 'UNKNOWN') AS account_type,
               e.enrolled_by, e.enrolled_at, e.active, p.structure_hash,
               COALESCE(e.origin, p.origin, 'production') AS origin
        FROM trading.enrolled_strategies e
        LEFT JOIN trading.account_profiles a ON e.account_id = a.account_id
        LEFT JOIN trading.paper_accounts p_acc ON e.account_id = p_acc.account_id
        LEFT JOIN registry.promoted_strategies p ON e.strategy_id = p.strategy_id
        ORDER BY e.enrolled_at ASC
        """
    )
    with engine.connect() as conn:
        rows = conn.execute(query).fetchall()

    flagged = []
    for r in rows:
        strat_id = str(r[0])
        acc_id = str(r[1])
        acc_name = str(r[2])
        acc_type = str(r[3])
        enrolled_by = str(r[4])
        enrolled_at = str(r[5])
        active = bool(r[6])
        struct_hash = str(r[7] or "")
        db_origin = str(r[8] or "")

        origin = classify_strategy_origin(strat_id, db_origin)
        is_test_acc = is_explicit_test_account(acc_name) or is_explicit_test_account(acc_id)

        # Flag if non-production origin enrolled in non-test account
        if origin != "production" and not is_test_acc:
            flagged.append({
                "strategy_id": strat_id,
                "account_id": acc_id,
                "account_name": acc_name,
                "account_type": acc_type,
                "enrolled_by": enrolled_by,
                "enrolled_at": enrolled_at,
                "active": active,
                "origin": origin,
                "structure_hash": struct_hash,
            })

    print(f"Total Enrolled Strategies Evaluated: {len(rows)}")
    print(f"Flagged Non-Production Enrollments in Production/Paper: {len(flagged)}")
    for f in flagged:
        print(f"  - Strategy: {f['strategy_id']} | Account: {f['account_name']} ({f['account_id']}) | Origin: {f['origin']} | Enrolled By: {f['enrolled_by']} | Hash: {f['structure_hash']}")

    return {"total": len(rows), "flagged": flagged}


if __name__ == "__main__":
    run_audit()
