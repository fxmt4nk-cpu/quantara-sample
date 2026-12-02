#!/usr/bin/env python3
"""Send the pending trade-journal interval to Telegram."""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from quantara.control.live_transport import LiveTelegramTransport
from quantara.trading.journal_report import (
    build_trade_journal_report,
    format_journal_telegram_message,
    mark_report_sent,
    prepare_report_window,
)
from quantara.trading.persistence import PostgresStatePersistence

logger = logging.getLogger("quantara.journal_report")


async def send_daily_report() -> None:
    bot_token = os.environ.get("TELEGRAM_STATUS_BOT_TOKEN")
    channel_id = os.environ.get("TELEGRAM_LOGS_CHANNEL_ID")
    database_url = os.environ.get("QUANTARA_DATABASE_URL")
    if not bot_token or not channel_id or not database_url:
        missing = [
            name
            for name, value in (
                ("TELEGRAM_STATUS_BOT_TOKEN", bot_token),
                ("TELEGRAM_LOGS_CHANNEL_ID", channel_id),
                ("QUANTARA_DATABASE_URL", database_url),
            )
            if not value
        ]
        raise RuntimeError(f"Missing required environment variables: {', '.join(missing)}")

    window_end = datetime.now(UTC)
    state_file = Path(
        os.environ.get(
            "QUANTARA_JOURNAL_REPORT_STATE_FILE",
            str(Path.home() / ".local/state/quantara-journal-report/state.json"),
        )
    )
    window_start, window_end = prepare_report_window(state_file, window_end)
    history_start = window_end - timedelta(days=90)
    persistence = PostgresStatePersistence(database_url)
    try:
        journal = persistence.load_trade_journal(window_start, window_end)
        historical_executions = persistence.load_historical_executions(history_start, window_end)
    finally:
        persistence.close()

    document, caption = build_trade_journal_report(
        journal["executions"],
        order_events=journal["order_events"],
        reconciliation_events=journal["reconciliation_events"],
        window_start=window_start,
        window_end=window_end,
        generated_at=window_end,
        historical_executions=historical_executions,
    )
    filename = f"trade-journal-{window_end:%Y%m%dT%H%M%SZ}.json"
    transport = LiveTelegramTransport(bot_token)
    try:
        realized_totals = []
        accounts: dict[tuple[str, str], Decimal] = {}
        for e in journal["executions"]:
            if e.get("realized_pnl") is not None:
                acc = str(e.get("broker_account") or "MT5")
                curr = str(e.get("fee_currency") or "USD")
                accounts[(acc, curr)] = accounts.get((acc, curr), Decimal("0")) + Decimal(str(e["realized_pnl"]))
        for (acc, curr), total in accounts.items():
            realized_totals.append({"broker_account": acc, "currency": curr, "net_realized_pnl": str(total)})

        summary_text = format_journal_telegram_message(
            journal["executions"],
            window_start=window_start,
            window_end=window_end,
            realized_totals=realized_totals,
        )
        try:
            await transport.send_message(
                chat_id=channel_id,
                text=summary_text,
            )
        except Exception as msg_err:
            logger.warning("Failed to send formatted summary text to Telegram: %s", msg_err)

        await transport.send_document(
            chat_id=channel_id,
            document=document,
            filename=filename,
            caption=caption,
        )
        mark_report_sent(state_file, window_start, window_end)
    finally:
        await transport.close()
    logger.info(
        "Sent %d trade-journal records to the configured Telegram channel",
        sum(len(records) for records in journal.values()),
    )


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    asyncio.run(send_daily_report())


if __name__ == "__main__":
    main()
