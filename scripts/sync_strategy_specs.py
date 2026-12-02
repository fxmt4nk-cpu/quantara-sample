#!/usr/bin/env python3
"""ADR-23 Compliant Strategy Spec Pull-Sync Bridge.

Executed on the Live Gateway Node (or locally). Pulls newly enrolled canonical
StrategySpec JSON files and enrollment registries from the untrusted Research Node
(203.0.113.20) via unidirectional read-only SSH/rsync.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from pathlib import Path

_repo_root = Path(__file__).resolve().parent.parent
_src_dir = _repo_root / "src"
if str(_src_dir) not in sys.path:
    sys.path.insert(0, str(_src_dir))

from quantara.strategies.spec import parse_strategy_spec  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] quantara.spec_sync: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("quantara.spec_sync")


DEFAULT_RESEARCH_HOST = os.getenv("QUANTARA_RESEARCH_HOST", "203.0.113.20")
DEFAULT_RESEARCH_USER = os.getenv("QUANTARA_RESEARCH_USER", "jay")


def pull_strategy_specs(
    research_host: str = DEFAULT_RESEARCH_HOST,
    research_user: str = DEFAULT_RESEARCH_USER,
    remote_specs_dir: str = "/opt/quantara/src/quantara/strategies/specs",
    local_specs_dir: Path | None = None,
) -> int:
    target_dir = local_specs_dir or (_repo_root / "src" / "quantara" / "strategies" / "specs")
    target_dir.mkdir(parents=True, exist_ok=True)

    logger.info(
        "Pulling strategy specs from %s@%s:%s", research_user, research_host, remote_specs_dir
    )
    cmd = [
        "rsync",
        "-avz",
        "--update",
        "-e",
        "ssh -o StrictHostKeyChecking=no -o ConnectTimeout=5",
        f"{research_user}@{research_host}:{remote_specs_dir}/*.json",
        str(target_dir) + "/",
    ]

    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
        logger.info("Rsync output: %s", res.stdout.strip().replace("\n", "; "))
    except subprocess.CalledProcessError as exc:
        logger.warning("Rsync pull failed: %s (stderr: %s)", exc, exc.stderr.strip())
        return 0

    # Validate transferred specs
    valid_count = 0
    for sf in target_dir.glob("*.json"):
        if sf.name in ("enrolled_strategies.json", "rejected_strategies.json", "soak_metrics.json"):
            continue
        try:
            parse_strategy_spec(sf.read_text(encoding="utf-8"))
            valid_count += 1
        except Exception as exc:
            logger.error("Rejecting invalid spec %s: %s", sf.name, exc)
            sf.unlink(missing_ok=True)

    logger.info("Successfully synced & validated %d strategy specs in %s", valid_count, target_dir)
    return valid_count


def push_soak_telemetry(
    research_host: str = DEFAULT_RESEARCH_HOST,
    research_user: str = DEFAULT_RESEARCH_USER,
    remote_specs_dir: str = "/opt/quantara/src/quantara/strategies/specs",
    local_specs_dir: Path | None = None,
) -> bool:
    """Push local soak_metrics.json to Research Node so @quantara2_bot has live telemetry."""
    target_dir = local_specs_dir or (_repo_root / "src" / "quantara" / "strategies" / "specs")
    telemetry_file = target_dir / "soak_metrics.json"

    # If telemetry file doesn't exist yet, generate initial baseline from enrolled_strategies.json
    if not telemetry_file.exists():
        from quantara.trading.strategy_tracker import StrategyPerformanceTracker

        tracker = StrategyPerformanceTracker(specs_dir=target_dir)
        tracker.export_soak_metrics()

    cmd = [
        "rsync",
        "-avz",
        "-e",
        "ssh -o StrictHostKeyChecking=no -o ConnectTimeout=5",
        str(telemetry_file),
        f"{research_user}@{research_host}:{remote_specs_dir}/soak_metrics.json",
    ]

    try:
        subprocess.run(cmd, capture_output=True, text=True, check=True)
        logger.info("Successfully pushed soak_metrics.json to %s@%s", research_user, research_host)

        try:
            from quantara.control.discord_transport import get_discord_transport

            with open(telemetry_file, encoding="utf-8") as f:
                soak_data = json.load(f)
            transport = get_discord_transport()
            for s_name, s_info in soak_data.get("strategies", {}).items():
                if s_info.get("trades", 0) > 0:
                    transport.post_soak_update(
                        strategy_key=s_name,
                        trades=s_info.get("trades", 0),
                        win_rate=s_info.get("win_rate", 0.0),
                        realized_pnl=s_info.get("realized_pnl", 0.0),
                        max_drawdown=s_info.get("max_drawdown", 0.0),
                        drift_status=s_info.get("drift_status", "healthy"),
                    )
        except Exception as e:
            logger.debug("Discord soak push skipped: %s", e)

        return True
    except subprocess.CalledProcessError as exc:
        logger.warning("Failed to push soak telemetry: %s", exc)
        return False


if __name__ == "__main__":
    host = os.getenv("QUANTARA_RESEARCH_HOST", "203.0.113.20")
    user = os.getenv("QUANTARA_RESEARCH_USER", "jay")
    count = pull_strategy_specs(research_host=host, research_user=user)
    pushed = push_soak_telemetry(research_host=host, research_user=user)
    print(f"Synced {count} specs. Pushed soak telemetry: {pushed}")
