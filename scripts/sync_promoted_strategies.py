"""Synchronize canonical strategy specifications into registry and trading schemas."""

from __future__ import annotations

import glob
import json
import logging
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv("/opt/quantara/.env")

from quantara.database import create_database_engine
from quantara.trading.enrollment import DEFAULT_PAPER_ACCOUNT_ID, promote_and_enroll_strategy

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("quantara.sync_strategies")

SPECS_DIR = Path("/opt/quantara/src/quantara/strategies/specs")


def detect_symbol(name: str) -> str:
    s = name.lower()
    if "xau" in s or "gold" in s:
        return "XAU/USD"
    if "btc" in s:
        return "BTC/USD"
    if "gbp" in s:
        return "GBP/USD"
    if "jpy" in s:
        return "USD/JPY"
    return "EUR/USD"


def sync_all_specs() -> int:
    engine = create_database_engine()
    spec_files = sorted(glob.glob(str(SPECS_DIR / "*.json")))
    enrolled_count = 0

    for path_str in spec_files:
        filename = os.path.basename(path_str)
        if filename in ("enrolled_strategies.json", "soak_metrics.json"):
            continue

        strategy_id = os.path.splitext(filename)[0]
        with open(path_str, "r", encoding="utf-8") as f:
            spec_str = f.read()

        symbol = detect_symbol(filename)
        scope = {
            "symbol": symbol,
            "timeframe": "M15",
            "source": "canonical_specs",
            "filename": filename,
        }

        try:
            promote_and_enroll_strategy(
                strategy_id=strategy_id,
                spec_json_str=spec_str,
                validation_scope=scope,
                promoted_by="Sentinel_Fleet_Orchestrator",
                account_id=DEFAULT_PAPER_ACCOUNT_ID,
                engine=engine,
            )
            enrolled_count += 1
            logger.info("Enrolled strategy: %s (%s)", strategy_id, symbol)
        except Exception as e:
            logger.error("Failed to enroll %s: %s", strategy_id, e)

    logger.info("Sync complete. Enrolled %d strategies for paper account %s", enrolled_count, DEFAULT_PAPER_ACCOUNT_ID)
    return enrolled_count


if __name__ == "__main__":
    sync_all_specs()
