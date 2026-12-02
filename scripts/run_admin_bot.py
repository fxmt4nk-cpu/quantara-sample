#!/usr/bin/env python3
# ruff: noqa: E402
"""Run Quantara Atlas Admin Bot Daemon for @quantara0_bot (Trading Operations & Sentinel Console)."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
from pathlib import Path
from uuid import uuid4

_repo_root = Path(__file__).resolve().parent.parent
_src_dir = _repo_root / "src"
if str(_src_dir) not in sys.path:
    sys.path.insert(0, str(_src_dir))

from dotenv import load_dotenv

# Load research node environment
load_dotenv(_repo_root / ".env.research")
load_dotenv(_repo_root / ".env")

from quantara.cerberus.adapters.mt5 import (
    HttpMT5Transport,
    MetaTrader5Adapter,
    MetaTrader5AdapterConfig,
)
from quantara.control.atlas_bot import AtlasBot
from quantara.control.audit import AtlasAuditLogger
from quantara.control.auth import AtlasRBACManager, AtlasRole, AtlasUser
from quantara.control.live_transport import LiveTelegramTransport
from quantara.control.router import AtlasRouter
from quantara.control.store import AtlasOperationsStore

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] quantara.admin_bot: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("quantara.admin_bot")


def main() -> None:
    bot_token = os.getenv("TELEGRAM_ADMIN_BOT_TOKEN")
    founder_id = os.getenv("TELEGRAM_FOUNDER_CHAT_ID", "100000000")

    commit_hash = os.getenv("GIT_COMMIT_HASH")
    if not commit_hash:
        try:
            import subprocess
            commit_hash = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(_repo_root), text=True).strip()[:10]
        except Exception:
            commit_hash = "unknown"
    logger.info("Initializing Quantara Atlas Admin Bot (@quantara0_bot) [commit: %s]...", commit_hash)

    if not bot_token:
        logger.error("TELEGRAM_ADMIN_BOT_TOKEN not found in environment!")
        sys.exit(1)

    # 1. RBAC setup
    rbac = AtlasRBACManager()
    founder_user = AtlasUser(
        user_id=uuid4(),
        telegram_id=founder_id,
        username="Founder",
        display_name="Jay (Founder & CIO)",
        role=AtlasRole.SUPER_ADMIN,
    )
    rbac.register_user(founder_user)

    # 2. Operations Store & Audit Logger
    store = AtlasOperationsStore()
    audit_logger = AtlasAuditLogger()

    # 3. Read-only MT5 Bridge Adapter via tunnel (ADR-23)
    config = MetaTrader5AdapterConfig(
        bridge_url="http://127.0.0.1:8002",
        account_id=10000000,
        server="VantageMarkets-Demo",
    )
    transport_mt5 = HttpMT5Transport("http://127.0.0.1:8002")
    adapter = MetaTrader5Adapter(config, transport=transport_mt5)
    adapter._authenticated = True

    # 4. Atlas Router
    router = AtlasRouter(
        rbac=rbac,
        audit_logger=audit_logger,
        store=store,
        environment="VANTAGE_MT5",
        adapter=adapter,
        broker_account="VantageMarkets-Demo:10000000",
    )

    # 5. Live Telegram Transport & Atlas Bot
    transport = LiveTelegramTransport(bot_token)
    bot = AtlasBot(transport=transport, router=router)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    def _sig_handler() -> None:
        logger.info("Termination signal received. Stopping Atlas Admin Bot...")
        bot.stop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _sig_handler)
        except NotImplementedError:
            signal.signal(sig, lambda s, f: _sig_handler())

    try:
        logger.info("Starting Atlas Admin Bot (@quantara0_bot)...")
        loop.run_until_complete(bot.start())
    finally:
        loop.run_until_complete(transport.close())
        loop.run_until_complete(transport_mt5.close())
        loop.close()
        logger.info("Atlas Admin Bot shutdown complete.")


if __name__ == "__main__":
    main()
