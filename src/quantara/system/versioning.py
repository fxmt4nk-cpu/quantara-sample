"""System versioning, code integrity hashing, and daemon staleness detection."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger("quantara.system.versioning")

REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
SRC_DIR = REPO_ROOT / "src" / "quantara"
RUN_DIR = REPO_ROOT / "run"
HEALTH_FILE = RUN_DIR / "daemons_health.json"


def compute_code_hash(source_dir: Path | None = None) -> str:
    """Compute deterministic SHA-256 digest of all python files in the source tree."""
    target_dir = source_dir or SRC_DIR
    hasher = hashlib.sha256()

    if not target_dir.exists():
        return "unknown_no_src"

    # Walk sorted files for reproducible hashing
    py_files = sorted(target_dir.rglob("*.py"))
    for py_file in py_files:
        try:
            rel_path = py_file.relative_to(target_dir).as_posix()
            hasher.update(rel_path.encode("utf-8"))
            hasher.update(py_file.read_bytes())
        except Exception:
            continue

    return hasher.hexdigest()[:16]


def get_repo_version_info() -> dict[str, str]:
    """Retrieve current Git commit, branch, and active code hash."""
    commit_hash = "unknown"
    branch = "unknown"

    try:
        commit_res = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        commit_hash = commit_res.stdout.strip()[:10]
    except Exception:
        commit_hash = os.environ.get("QUANTARA_GIT_COMMIT", "unknown")[:10]

    try:
        branch_res = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        branch = branch_res.stdout.strip()
    except Exception:
        branch = os.environ.get("QUANTARA_GIT_BRANCH", "unknown")

    code_hash = compute_code_hash()

    return {
        "commit_hash": commit_hash,
        "branch": branch,
        "code_hash": code_hash,
        "timestamp": datetime.now(UTC).isoformat(),
    }


def record_daemon_startup(daemon_name: str, pid: int | None = None) -> dict[str, Any]:
    """Record daemon startup metadata into runtime registry and log code identity."""
    current_pid = pid or os.getpid()
    version_info = get_repo_version_info()

    entry = {
        "daemon_name": daemon_name,
        "pid": current_pid,
        "started_at": datetime.now(UTC).isoformat(),
        "startup_commit": version_info["commit_hash"],
        "startup_code_hash": version_info["code_hash"],
        "startup_branch": version_info["branch"],
    }

    RUN_DIR.mkdir(parents=True, exist_ok=True)
    health_data: dict[str, Any] = {}
    if HEALTH_FILE.exists():
        try:
            health_data = json.loads(HEALTH_FILE.read_text(encoding="utf-8"))
        except Exception:
            health_data = {}

    health_data[daemon_name] = entry
    try:
        HEALTH_FILE.write_text(json.dumps(health_data, indent=2), encoding="utf-8")
    except Exception as exc:
        logger.warning("Could not persist daemon startup health: %s", exc)

    logger.info(
        "🚀 Daemon '%s' [PID %s] started at %s | Commit: %s | Code Hash: %s",
        daemon_name,
        current_pid,
        entry["started_at"],
        entry["startup_commit"],
        entry["startup_code_hash"],
    )
    return entry


def is_process_alive(pid: int) -> bool:
    """Check if process with given PID exists."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def check_daemons_health() -> dict[str, Any]:
    """Evaluate health and staleness of all registered daemons against current repo HEAD."""
    current_version = get_repo_version_info()
    health_data: dict[str, Any] = {}

    if HEALTH_FILE.exists():
        try:
            health_data = json.loads(HEALTH_FILE.read_text(encoding="utf-8"))
        except Exception:
            health_data = {}

    results = []
    for daemon_name, entry in health_data.items():
        pid = entry.get("pid", 0)
        alive = is_process_alive(pid)
        startup_code_hash = entry.get("startup_code_hash", "")
        startup_commit = entry.get("startup_commit", "")

        is_stale = (startup_code_hash != current_version["code_hash"]) or (
            startup_commit != current_version["commit_hash"]
        )

        if not alive:
            status = "STOPPED"
        elif is_stale:
            status = "STALE"
        else:
            status = "HEALTHY"

        results.append({
            "daemon_name": daemon_name,
            "pid": pid,
            "status": status,
            "alive": alive,
            "is_stale": is_stale,
            "started_at": entry.get("started_at"),
            "startup_commit": startup_commit,
            "current_head_commit": current_version["commit_hash"],
            "startup_code_hash": startup_code_hash,
            "current_code_hash": current_version["code_hash"],
        })

    return {
        "status": "success",
        "current_repo": current_version,
        "daemons": results,
    }
