#!/usr/bin/env python3
"""Read-only audit script for Quantara Live Signal Coverage (Phase A1/A4/A5).

Never mutates database strategy state or broker configuration.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

_repo_root = Path(__file__).resolve().parent.parent
_src_dir = _repo_root / "src"
if str(_src_dir) not in sys.path:
    sys.path.insert(0, str(_src_dir))

from dotenv import load_dotenv  # noqa: E402
from sqlalchemy import text  # noqa: E402

load_dotenv(_repo_root / ".env")

from quantara.database import create_database_engine  # noqa: E402
from quantara.trading.coverage import (  # noqa: E402
    generate_coverage_audit,
    render_coverage_markdown,
)

DEFAULT_ACCOUNT_ID = UUID("a0000000-0000-4000-8000-000000000002")
DEFAULT_FETCHED_SYMBOLS = ("EUR/USD", "GBP/USD", "USD/JPY", "XAU/USD", "BTC/USD")
DEFAULT_FETCHED_BARS = {15: 150, 60: 100}


def fetch_enrolled_rows(account_id: UUID) -> list[tuple[str, str]]:
    """Read-only query of active enrolled strategies from PostgreSQL."""
    engine = create_database_engine()
    query = text(
        """
        SELECT e.strategy_id, COALESCE(e.origin, p.origin, 'production') AS origin
        FROM trading.enrolled_strategies e
        JOIN registry.promoted_strategies p ON e.strategy_id = p.strategy_id
        WHERE e.account_id = :account_id AND e.active = TRUE
        ORDER BY e.strategy_id ASC
        """
    )
    with engine.connect() as conn:
        return [(str(r[0]), str(r[1])) for r in conn.execute(query, {"account_id": account_id}).fetchall()]


def main() -> None:
    parser = argparse.ArgumentParser(description="Quantara Read-Only Live Signal Coverage Audit")
    parser.add_argument("--date", default=datetime.now(UTC).strftime("%Y-%m-%d"), help="Audit date tag")
    parser.add_argument("--account-id", default=str(DEFAULT_ACCOUNT_ID))
    parser.add_argument("--out-dir", default=str(_repo_root / "docs" / "audits"))
    args = parser.parse_args()

    rows = fetch_enrolled_rows(UUID(args.account_id))
    specs_dir = _src_dir / "quantara" / "strategies" / "specs"
    audit = generate_coverage_audit(
        rows,
        specs_dir,
        fetched_symbols=DEFAULT_FETCHED_SYMBOLS,
        fetched_bars_by_tf_minutes=DEFAULT_FETCHED_BARS,
        include_test=False,
    )

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    md_path = out_dir / f"live_signal_coverage_{args.date}.md"
    json_path = out_dir / f"live_signal_coverage_{args.date}.json"

    md_path.write_text(render_coverage_markdown(audit), encoding="utf-8")
    json_path.write_text(json.dumps(audit, indent=2, sort_keys=True), encoding="utf-8")

    print(f"Wrote {md_path}")
    print(f"Wrote {json_path}")
    print("Classification counts:", json.dumps(audit["classification_counts"]))
    print("Max required bars by TF:", json.dumps(audit["max_required_bars_by_timeframe"]))
    print("Research-only instruments:", audit["research_only_instruments"])


if __name__ == "__main__":
    main()
