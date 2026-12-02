"""Telegram network transport protocol and mock implementation (Phase 7 M3)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

__all__ = [
    "TelegramTransportProtocol",
    "SentTelegramMessage",
    "MockTelegramTransport",
]


@dataclass(frozen=True)
class SentTelegramMessage:
    """Record of message dispatched via Telegram transport."""

    chat_id: str
    text: str
    reply_markup: dict[str, Any] | None
    sent_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@runtime_checkable
class TelegramTransportProtocol(Protocol):
    """Protocol for Telegram bot HTTP API integration."""

    async def send_message(
        self,
        chat_id: str,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...

    async def get_updates(
        self,
        offset: int | None = None,
        timeout: int = 30,
    ) -> dict[str, Any]: ...

    async def answer_callback_query(
        self,
        callback_query_id: str,
        text: str | None = None,
        show_alert: bool = False,
    ) -> dict[str, Any]: ...


@dataclass
class MockTelegramTransport(TelegramTransportProtocol):
    """In-memory mock transport for deterministic testing."""

    sent_messages: list[SentTelegramMessage] = field(default_factory=list)
    mock_updates: list[dict[str, Any]] = field(default_factory=list)
    answered_callbacks: list[dict[str, Any]] = field(default_factory=list)
    raise_timeout: bool = False

    async def send_message(
        self,
        chat_id: str,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if self.raise_timeout:
            raise TimeoutError("Simulated Telegram API timeout")

        msg = SentTelegramMessage(
            chat_id=chat_id,
            text=text,
            reply_markup=reply_markup,
        )
        self.sent_messages.append(msg)
        return {
            "ok": True,
            "result": {
                "message_id": len(self.sent_messages),
                "chat": {"id": chat_id},
                "text": text,
            },
        }

    async def get_updates(
        self,
        offset: int | None = None,
        timeout: int = 30,
    ) -> dict[str, Any]:
        if self.raise_timeout:
            raise TimeoutError("Simulated Telegram API timeout")
        return {"ok": True, "result": list(self.mock_updates)}

    async def answer_callback_query(
        self,
        callback_query_id: str,
        text: str | None = None,
        show_alert: bool = False,
    ) -> dict[str, Any]:
        if self.raise_timeout:
            raise TimeoutError("Simulated Telegram API timeout")
        self.answered_callbacks.append(
            {"callback_query_id": callback_query_id, "text": text, "show_alert": show_alert}
        )
        return {"ok": True, "result": True}
