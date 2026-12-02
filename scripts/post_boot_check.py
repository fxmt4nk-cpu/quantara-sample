#!/usr/bin/env python3
"""Quantara Post-Boot & Post-Outage System Integrity Check (Phase 5 / ADR-10 / ADR-23).

Read-only diagnostic audit script to verify node health after a reboot or power outage.
Evaluates:
  1. Database reachability (PostgreSQL)
  2. Disk headroom & guard threshold
  3. Active daemon process health & Git HEAD code parity
  4. Vantage MT5 demo bridge tick & bar freshness (with timezone conversion)
  5. Cryptographic integrity configuration (Yes/No only, zero secret leakage)
  6. Founder research scope validity and cryptographic HMAC signature
  7. Alpha Factory last sprint activity and heartbeat timestamp
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Ensure quantara is on sys.path
_repo_root = Path(__file__).resolve().parent.parent
_src_dir = _repo_root / "src"
if str(_src_dir) not in sys.path:
    sys.path.insert(0, str(_src_dir))

# Suppress verbose loggers for clean CLI output
logging.getLogger("urllib3").setLevel(logging.CRITICAL)


def _get_git_head_commit() -> str:
    """Retrieve current Git HEAD short commit hash."""
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(_repo_root),
            capture_output=True,
            text=True,
            check=True,
            timeout=5.0,
        )
        return res.stdout.strip()
    except Exception:
        return os.getenv("QUANTARA_GIT_COMMIT", "unknown")[:10]


def check_database() -> dict[str, Any]:
    """Check PostgreSQL database connectivity."""
    db_url = os.getenv("QUANTARA_DATABASE_URL")
    if not db_url:
        db_url = "postgresql+psycopg://jay:CHANGE_ME_DB_PASSWORD@localhost:5432/quantara_dev"
    
    clean_url = db_url.replace("postgresql+psycopg://", "postgresql://")
    try:
        import psycopg
        with psycopg.connect(clean_url, connect_timeout=3) as conn, conn.cursor() as cur:
            cur.execute("SELECT 1;")
            res = cur.fetchone()
            if res and res[0] == 1:
                return {"pass": True, "status": "PASS", "detail": "Connected (SELECT 1 returned 1)"}
        return {"pass": False, "status": "FAIL", "detail": "Query returned unexpected result"}
    except Exception as exc:
        return {"pass": False, "status": "FAIL", "detail": f"Connection error: {exc}"}


def check_disk_headroom() -> dict[str, Any]:
    """Check filesystem disk usage and verify Disk Guard thresholds."""
    from quantara.factory.disk_guard import check_disk_guard

    guard = check_disk_guard(_repo_root)
    detail = f"{guard.percent_used:.1f}% used ({guard.free_gb:.2f} GB free of {guard.total_gb:.2f} GB)"
    if guard.state == "OK":
        return {"pass": True, "status": "PASS", "detail": detail}
    elif guard.state == "WARNING":
        return {"pass": True, "status": "WARN", "detail": f"High usage: {detail}"}
    else:
        return {"pass": False, "status": "FAIL", "detail": f"CRITICAL: {detail}"}


def check_daemons() -> dict[str, Any]:
    """Check status and Git HEAD code parity of registered Quantara daemons."""
    from quantara.system.versioning import check_daemons_health

    health = check_daemons_health()
    daemons = health.get("daemons", [])
    head_commit = _get_git_head_commit()

    expected_daemons = [
        "paper-pipeline",
        "lifecycle-supervisor",
        "hermes-orchestrator",
    ]

    daemon_map = {d["daemon_name"]: d for d in daemons}
    results: list[dict[str, Any]] = []
    all_ok = True

    for name in expected_daemons:
        info = daemon_map.get(name)
        if not info:
            results.append({"name": name, "status": "STOPPED", "commit": "none", "pass": False})
            all_ok = False
        elif not info["alive"]:
            results.append({"name": name, "status": "STOPPED", "commit": info.get("startup_commit", ""), "pass": False})
            all_ok = False
        elif info["is_stale"]:
            results.append({
                "name": name,
                "status": "STALE",
                "commit": info.get("startup_commit", ""),
                "pass": False,
            })
            all_ok = False
        else:
            results.append({
                "name": name,
                "status": "HEALTHY",
                "commit": info.get("startup_commit", ""),
                "pass": True,
            })

    return {
        "pass": all_ok,
        "status": "PASS" if all_ok else "WARN",
        "head_commit": head_commit,
        "daemons": results,
    }


def check_bridge_feed() -> dict[str, Any]:
    """Verify Vantage demo bridge tick and candle freshness via SSH tunnel."""
    from quantara.market_data.broker_time import broker_time_to_utc

    # Check day of week (5=Sat, 6=Sun in UTC)
    now_utc = datetime.now(UTC)
    is_weekend = now_utc.weekday() >= 5

    bridge_url = os.getenv("QUANTARA_BRIDGE_URL", "http://127.0.0.1:8002")

    # 1. Query tick
    tick_age_s: float | None = None
    try:
        req = urllib.request.Request(f"{bridge_url}/tick/EURUSD", headers={"User-Agent": "Quantara-PostBoot"})
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            tick_ts = float(data.get("time", 0))
            if tick_ts > 0:
                tick_utc = broker_time_to_utc(tick_ts)
                tick_age_s = (now_utc - tick_utc).total_seconds()
    except Exception:
        tick_age_s = None

    # 2. Query candle
    bar_age_s: float | None = None
    try:
        req = urllib.request.Request(
            f"{bridge_url}/candles/EURUSD?timeframe=M15&count=2",
            headers={"User-Agent": "Quantara-PostBoot"},
        )
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            raw_candles = json.loads(resp.read().decode("utf-8"))
            if isinstance(raw_candles, list) and len(raw_candles) > 0:
                latest_bar = raw_candles[-1]
                end_ms = latest_bar[6]
                broker_close_s = end_ms / 1000.0
                bar_utc = broker_time_to_utc(broker_close_s)
                bar_age_s = (now_utc - bar_utc).total_seconds()
    except Exception:
        bar_age_s = None

    if is_weekend:
        return {
            "pass": True,
            "status": "PASS",
            "detail": f"Market closed (weekend). Tick age: {tick_age_s:.0f}s" if tick_age_s else "Market closed (weekend)",
        }

    if tick_age_s is None or bar_age_s is None:
        return {
            "pass": False,
            "status": "FAIL",
            "detail": f"Bridge unreachable or returning errors at {bridge_url}",
        }

    detail = f"Tick age: {tick_age_s:.1f}s | Newest M15 bar age: {bar_age_s:.1f}s"
    if tick_age_s < 120.0 and bar_age_s < 1800.0:
        return {"pass": True, "status": "PASS", "detail": detail}
    else:
        return {
            "pass": False,
            "status": "FAIL",
            "detail": f"DEGRADED / STALE FEED: {detail}",
        }


def check_integrity_config() -> dict[str, Any]:
    """Check Alpha Factory cryptographic signing and enclave key configuration (Yes/No only)."""
    # Load research.env if present
    env_file = Path.home() / ".config" / "quantara" / "research.env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line.startswith("export ") and "=" in line:
                k, v = line[7:].split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"\''))

    from quantara.factory.integrity import validate_integrity_config

    result = validate_integrity_config()
    if result.is_valid:
        return {"pass": True, "status": "PASS", "detail": "Configured: YES (Entropy verified)"}
    else:
        return {
            "pass": False,
            "status": "FAIL",
            "detail": f"Configured: NO ({result.reason})",
        }


def check_scope_validity() -> dict[str, Any]:
    """Verify research scope JSON files in config/ and data/scopes/."""
    from quantara.factory.integrity import decode_key_bytes
    from quantara.factory.scope_security import verify_scope

    scope_files: list[Path] = []
    active_scope = _repo_root / "config" / "active_research_scope.json"
    if active_scope.exists():
        scope_files.append(active_scope)

    scopes_dir = _repo_root / "data" / "scopes"
    if scopes_dir.exists():
        scope_files.extend(list(scopes_dir.glob("*.json")))

    if not scope_files:
        return {"pass": False, "status": "FAIL", "detail": "No scope manifests found"}

    candidate_secrets: list[str] = []
    # 1. From research.env
    res_file = Path.home() / ".config" / "quantara" / "research.env"
    if res_file.exists():
        for line in res_file.read_text().splitlines():
            line = line.strip()
            if line.startswith("export FOUNDER_SCOPE_SECRET="):
                candidate_secrets.append(line.split("=", 1)[1].strip('"\''))
            elif line.startswith("export QUANTARA_RESEARCH_SIGNING_KEY="):
                candidate_secrets.append(line.split("=", 1)[1].strip('"\''))

    # 2. From .env
    env_file = _repo_root / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            if line.startswith("FOUNDER_SCOPE_SECRET="):
                sec = line.split("=", 1)[1].strip('"\'')
                if sec and sec not in candidate_secrets:
                    candidate_secrets.append(sec)
                break

    # 3. From env var
    for var in ["FOUNDER_SCOPE_SECRET", "QUANTARA_RESEARCH_SIGNING_KEY"]:
        sec = os.getenv(var, "")
        if sec and sec not in candidate_secrets:
            candidate_secrets.append(sec)

    if not candidate_secrets:
        return {"pass": False, "status": "FAIL", "detail": "FOUNDER_SCOPE_SECRET not configured"}

    valid_count = 0
    total_count = len(scope_files)
    for s_file in scope_files:
        try:
            scope_dict = json.loads(s_file.read_text(encoding="utf-8"))
            verified = False
            for secret in candidate_secrets:
                try:
                    s_bytes = decode_key_bytes(secret)
                    if verify_scope(scope_dict, s_bytes):
                        verified = True
                        break
                except Exception:
                    pass
                if verify_scope(scope_dict, secret.encode("utf-8")):
                    verified = True
                    break
            if verified:
                valid_count += 1
        except Exception:
            continue

    if valid_count > 0:
        return {
            "pass": True,
            "status": "PASS",
            "detail": f"{valid_count}/{total_count} scope manifests cryptographically verified",
        }
    else:
        return {
            "pass": False,
            "status": "FAIL",
            "detail": f"0/{total_count} scope manifests valid or unexpired",
        }


def check_last_sprint() -> dict[str, Any]:
    """Check Alpha Factory heartbeat and time elapsed since last research sprint."""
    heartbeat_path = _repo_root / "data" / "factory_heartbeat.json"
    if not heartbeat_path.exists():
        return {"pass": True, "status": "WARN", "detail": "Heartbeat ledger not yet created"}

    try:
        hb = json.loads(heartbeat_path.read_text(encoding="utf-8"))
        last_sprint_iso = (
            hb.get("last_sprint_started")
            or hb.get("last_sprint_finished")
            or hb.get("last_sprint_timestamp")
        )
        sprints_24h = hb.get("sprints_24h", 0)
        state = hb.get("status") or hb.get("state", "UNKNOWN")

        if not last_sprint_iso:
            return {"pass": True, "status": "WARN", "detail": f"Status: {state} | 0 sprints logged"}

        last_dt = datetime.fromisoformat(last_sprint_iso)
        age_minutes = (datetime.now(UTC) - last_dt).total_seconds() / 60.0

        detail = f"Last sprint: {age_minutes:.1f}m ago | 24h sprints: {sprints_24h} | Status: {state}"
        if age_minutes < 60.0 or state in ("RUNNING", "SPRINTING", "IDLE"):
            return {"pass": True, "status": "PASS", "detail": detail}
        else:
            return {"pass": True, "status": "WARN", "detail": f"Inactive: {detail}"}
    except Exception as exc:
        return {"pass": False, "status": "FAIL", "detail": f"Heartbeat parse error: {exc}"}


def main() -> int:
    """Run full diagnostic audit and print status report."""
    results = {
        "Database Reachable": check_database(),
        "Disk Headroom": check_disk_headroom(),
        "Active Daemons & Code Hash": check_daemons(),
        "Bridge Feed Freshness": check_bridge_feed(),
        "Cryptographic Integrity Config": check_integrity_config(),
        "Research Scope Validity": check_scope_validity(),
        "Alpha Factory Sprint Activity": check_last_sprint(),
    }

    if "--json" in sys.argv:
        print(json.dumps(results, indent=2))
        return 0 if all(r.get("pass", False) for r in results.values()) else 1

    print("=" * 80)
    print("🔍 QUANTARA SYSTEM POST-BOOT & OUTAGE RECOVERY AUDIT")
    print(f"Timestamp: {datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%SZ')} | Git HEAD: {_get_git_head_commit()}")
    print("=" * 80)

    has_failures = False
    for name, r in results.items():
        status = r.get("status", "FAIL")
        if status == "PASS":
            icon = "✅ [PASS]"
        elif status == "WARN":
            icon = "⚠️  [WARN]"
        else:
            icon = "❌ [FAIL]"
            has_failures = True

        detail = r.get("detail", "")
        print(f"{icon:<10} {name:<32} {detail}")

        # If daemon check has individual daemons, show them indented
        if "daemons" in r:
            for d in r["daemons"]:
                d_icon = "  ✓" if d["pass"] else "  ✗"
                print(f"       {d_icon} {d['name']:<24} {d['status']:<10} (commit: {d['commit']})")

    print("=" * 80)
    if has_failures:
        print("❌ POST-BOOT AUDIT FAILED: Correct identified issues before starting trading.")
        return 1
    else:
        print("✅ POST-BOOT AUDIT PASSED: Core subsystems healthy and operational.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
