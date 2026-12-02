"""Top-level Atlas Telegram Bot lifecycle manager and event listener (Phase 7)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from quantara.control.router import AtlasRouter
from quantara.control.transport import TelegramTransportProtocol

__all__ = ["AtlasBot"]

logger = logging.getLogger(__name__)


class AtlasBot:
    """Event listener for Atlas Telegram Admin Panel."""

    def __init__(
        self,
        transport: TelegramTransportProtocol,
        router: AtlasRouter,
    ) -> None:
        self.transport = transport
        self.router = router
        self._running = False

    async def start(self) -> None:
        """Start long-polling loop."""
        self._running = True
        offset: int | None = None
        logger.info("Atlas Trading Operations Bot started long polling.")

        while self._running:
            try:
                updates = await self.transport.get_updates(offset=offset, timeout=30)
                if not updates or not updates.get("ok"):
                    await asyncio.sleep(1)
                    continue

                for update in updates.get("result", []):
                    offset = update["update_id"] + 1
                    await self._process_update(update)
            except asyncio.CancelledError:
                break
            except Exception as err:
                delay = 15 if "409" in str(err) else 3
                logger.error("Error during Atlas polling: %s (retrying in %ds)", err, delay)
                await asyncio.sleep(delay)

    def stop(self) -> None:
        """Signal bot loop termination."""
        self._running = False

    async def _process_update(self, update: dict[str, Any]) -> None:
        """Dispatch update to router and transmit response."""
        # 1. Message event
        if "message" in update and "text" in update["message"]:
            msg = update["message"]
            chat_id = str(msg["chat"]["id"])
            sender_id = str(msg["from"]["id"])
            text = msg["text"]
            username = msg["from"].get("username")
            msg_id = msg.get("message_id")

            logger.info("Atlas received message '%s' from %s", text, sender_id)
            response = await self.router.handle_message(
                telegram_user_id=sender_id,
                text=text,
                username=username,
                message_id=msg_id,
            )

            await self.transport.send_message(
                chat_id=chat_id,
                text=response.text,
                reply_markup=response.reply_markup,
            )

        # 2. Callback query event
        elif "callback_query" in update:
            cb = update["callback_query"]
            cb_id = str(cb["id"])
            sender_id = str(cb["from"]["id"])
            data = cb.get("data", "")
            username = cb["from"].get("username")
            chat_id = str(cb["message"]["chat"]["id"]) if "message" in cb else sender_id
            msg_id = cb["message"].get("message_id") if "message" in cb else None

            logger.info("Atlas received callback '%s' from %s", data, sender_id)
            response = await self.router.handle_callback(
                telegram_user_id=sender_id,
                callback_data=data,
                callback_id=cb_id,
                username=username,
                message_id=msg_id,
            )

            # Acknowledge callback query to stop loading spinner and display toast alert
            await self.transport.answer_callback_query(
                callback_query_id=cb_id,
                text=response.alert_text,
                show_alert=bool(response.alert_text),
            )

            await self.transport.send_message(
                chat_id=chat_id,
                text=response.text,
                reply_markup=response.reply_markup,
            )
