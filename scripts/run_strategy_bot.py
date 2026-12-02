#!/usr/bin/env python3
# ruff: noqa: E402
"""Run Quantara StrategyBot Daemon for @quantara2_bot (Research Node HITL Console)."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
from pathlib import Path

_repo_root = Path(__file__).resolve().parent.parent
_src_dir = _repo_root / "src"
if str(_src_dir) not in sys.path:
    sys.path.insert(0, str(_src_dir))

from dotenv import load_dotenv

# Load research node environment
load_dotenv(_repo_root / ".env.research")
load_dotenv(_repo_root / ".env")

from quantara.factory.strategy_bot import StrategyBotDaemon, StrategyBotHandler

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] quantara.strategy_bot: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("quantara.strategy_bot")


def main() -> None:
    bot_token = os.getenv("TELEGRAM_STRATEGY_BOT_TOKEN")
    founder_id = os.getenv("TELEGRAM_FOUNDER_CHAT_ID", "100000000")

    commit_hash = os.getenv("GIT_COMMIT_HASH")
    if not commit_hash:
        try:
            import subprocess
            commit_hash = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(_repo_root), text=True).strip()[:10]
        except Exception:
            commit_hash = "unknown"
    logger.info("Initializing Quantara StrategyBot (@quantara2_bot) [commit: %s]...", commit_hash)

    if not bot_token:
        logger.error("TELEGRAM_STRATEGY_BOT_TOKEN not found in environment!")
        sys.exit(1)

    specs_dir = _repo_root / "src" / "quantara" / "strategies" / "specs"
    handler = StrategyBotHandler(
        specs_dir=specs_dir,
        founder_tg_id=founder_id,
        repo_root=_repo_root,
    )
    daemon = StrategyBotDaemon(bot_token=bot_token, handler=handler)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    def _sig_handler() -> None:
        logger.info("Termination signal received. Stopping StrategyBot...")
        daemon.stop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _sig_handler)
        except NotImplementedError:
            signal.signal(sig, lambda s, f: _sig_handler())

    try:
        loop.run_until_complete(daemon.start())
    finally:
        loop.close()
        logger.info("StrategyBot shutdown complete.")


if __name__ == "__main__":
    main()
