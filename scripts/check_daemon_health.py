#!/usr/bin/env python3
"""Check health and staleness of active Quantara daemons against Git HEAD."""

from __future__ import annotations

import json
import sys
from pathlib import Path

_repo_root = Path(__file__).resolve().parent.parent
_src_dir = _repo_root / "src"
if str(_src_dir) not in sys.path:
    sys.path.insert(0, str(_src_dir))

from quantara.system.versioning import check_daemons_health


def main() -> None:
    health = check_daemons_health()
    repo_info = health["current_repo"]

    if "--json" in sys.argv:
        print(json.dumps(health, indent=2))
        return

    print("=" * 88)
    print("🏥 QUANTARA SYSTEM DAEMON HEALTH & STALENESS MONITOR")
    print(f"Repo HEAD Commit: {repo_info['commit_hash']} | Branch: {repo_info['branch']} | Code Hash: {repo_info['code_hash']}")
    print("=" * 88)

    daemons = health["daemons"]
    if not daemons:
        print("No daemons currently registered in runtime health ledger.")
        print("Note: Running processes will register upon startup with record_daemon_startup().")
        print("=" * 88)
        return

    print(f"{'Daemon':<24} {'PID':<8} {'Status':<10} {'Start Commit':<14} {'Code Match':<12} {'Started At'}")
    print("-" * 88)

    has_stale = False
    for d in daemons:
        status_color = d["status"]
        if d["status"] == "STALE":
            has_stale = True
            status_str = "⚠️ STALE"
        elif d["status"] == "HEALTHY":
            status_str = "✅ HEALTHY"
        else:
            status_str = "❌ STOPPED"

        code_match = "MATCH" if not d["is_stale"] else "MISMATCH"
        started_str = d["started_at"][:19] if d["started_at"] else "unknown"

        print(
            f"{d['daemon_name']:<24} {d['pid']:<8} {status_str:<12} {d['startup_commit']:<14} "
            f"{code_match:<12} {started_str}"
        )

    print("=" * 88)
    if has_stale:
        print("⚠️  ACTION REQUIRED: One or more daemons are running STALE pre-remediation bytecode.")
        print("   To restart safely, run the documented procedure: bash scripts/restart_daemons.sh")
    else:
        print("✅ All active daemons match repository HEAD.")


if __name__ == "__main__":
    main()
