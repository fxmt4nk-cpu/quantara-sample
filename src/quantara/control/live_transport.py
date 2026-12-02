"""Live Telegram Bot API transport implementation (Phase 7 M5)."""

from __future__ import annotations

import asyncio
from typing import Any

import aiohttp

from quantara.control.transport import TelegramTransportProtocol


class LiveTelegramTransport(TelegramTransportProtocol):
    """Real HTTP transport for Telegram Bot API using aiohttp."""

    def __init__(self, bot_token: str) -> None:
        self._bot_token = bot_token
        self._api_url = f"https://api.telegram.org/bot{self._bot_token}"
        self._session: aiohttp.ClientSession | None = None

    @staticmethod
    def _raise_sanitized(response: aiohttp.ClientResponse, method: str) -> None:
        """Raise RuntimeError without exposing the bot token embedded in request URLs."""
        try:
            response.raise_for_status()
        except aiohttp.ClientResponseError as exc:
            raise RuntimeError(
                f"Telegram {method} HTTP {exc.status}: {exc.message}"
            ) from None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            # Set default timeout on connection pool
            default_timeout = aiohttp.ClientTimeout(total=45, connect=10, sock_read=40)
            self._session = aiohttp.ClientSession(timeout=default_timeout)
        return self._session

    async def send_message(
        self,
        chat_id: str,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send a message to a Telegram chat with automatic size boundary protection."""
        session = await self._get_session()
        
        # Enforce Telegram 4096 char limit safely
        safe_text = text
        if len(safe_text) > 3900:
            safe_text = safe_text[:3900] + "\n\n<i>[Truncated to fit Telegram message limit]</i>"

        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": safe_text,
            "parse_mode": "HTML",
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup

        send_timeout = aiohttp.ClientTimeout(total=15, connect=5, sock_read=10)
        async with session.post(
            f"{self._api_url}/sendMessage", json=payload, timeout=send_timeout
        ) as response:
            if response.status == 400:
                # Retry without HTML parse mode in case of malformed entities
                fallback_payload = dict(payload)
                fallback_payload.pop("parse_mode", None)
                async with session.post(
                    f"{self._api_url}/sendMessage", json=fallback_payload, timeout=send_timeout
                ) as fb_resp:
                    self._raise_sanitized(fb_resp, "sendMessage")
                    res = await fb_resp.json()
                    return dict(res) if isinstance(res, dict) else {}
            self._raise_sanitized(response, "sendMessage")
            res = await response.json()
            return dict(res) if isinstance(res, dict) else {}

    async def send_document(
        self,
        chat_id: str,
        document: bytes,
        filename: str,
        caption: str,
    ) -> dict[str, Any]:
        """Send a document attachment to a Telegram chat."""
        session = await self._get_session()
        send_timeout = aiohttp.ClientTimeout(total=45, connect=10, sock_read=30)
        for attempt in range(3):
            form = aiohttp.FormData()
            form.add_field("chat_id", chat_id)
            form.add_field("caption", caption)
            form.add_field(
                "document",
                document,
                filename=filename,
                content_type="application/json",
            )
            async with session.post(
                f"{self._api_url}/sendDocument", data=form, timeout=send_timeout
            ) as response:
                if response.status == 429:
                    if attempt == 2:
                        raise RuntimeError(
                            "Telegram sendDocument rate limit persisted after retries"
                        )
                    retry_after: Any = response.headers.get("Retry-After")
                    if retry_after is None:
                        body = await response.json()
                        retry_after = (
                            body.get("parameters", {}).get("retry_after")
                            if isinstance(body, dict)
                            else None
                        )
                    try:
                        delay = float(retry_after)
                    except (TypeError, ValueError):
                        delay = float(2**attempt)
                    if delay < 0 or delay > 60:
                        raise RuntimeError(
                            "Telegram sendDocument retry delay is outside safe bounds"
                        )
                elif response.status >= 400:
                    raise RuntimeError(f"Telegram sendDocument failed with HTTP {response.status}")
                else:
                    result = await response.json()
                    if not isinstance(result, dict) or result.get("ok") is not True:
                        raise RuntimeError(
                            "Telegram sendDocument returned an unsuccessful response"
                        )
                    return result
            await asyncio.sleep(delay)
        raise RuntimeError("Telegram sendDocument retry limit reached")

    async def get_updates(self, offset: int | None = None, timeout: int = 30) -> dict[str, Any]:
        """Long-poll for incoming Telegram updates."""
        session = await self._get_session()
        payload: dict[str, Any] = {"timeout": timeout}
        if offset is not None:
            payload["offset"] = offset

        poll_timeout = aiohttp.ClientTimeout(total=timeout + 15, connect=10, sock_read=timeout + 10)
        try:
            async with session.post(
                f"{self._api_url}/getUpdates", json=payload, timeout=poll_timeout
            ) as response:
                self._raise_sanitized(response, "getUpdates")
                res = await response.json()
                return dict(res) if isinstance(res, dict) else {}
        except (TimeoutError, aiohttp.ServerTimeoutError):
            # Normal long-polling timeout when no updates arrive
            return {"ok": True, "result": []}

    async def answer_callback_query(
        self,
        callback_query_id: str,
        text: str | None = None,
        show_alert: bool = False,
    ) -> dict[str, Any]:
        """Acknowledge an incoming inline callback query and dismiss the client loading spinner."""
        session = await self._get_session()
        payload: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text:
            payload["text"] = text
            payload["show_alert"] = show_alert

        cb_timeout = aiohttp.ClientTimeout(total=10, connect=5, sock_read=8)
        try:
            async with session.post(
                f"{self._api_url}/answerCallbackQuery", json=payload, timeout=cb_timeout
            ) as response:
                res = await response.json()
                return dict(res) if isinstance(res, dict) else {}
        except Exception:
            return {}

    async def close(self) -> None:
        """Close the underlying HTTP session."""
        if self._session and not self._session.closed:
            await self._session.close()
