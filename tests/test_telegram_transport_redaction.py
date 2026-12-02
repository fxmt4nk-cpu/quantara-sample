"""Unit tests for LiveTelegramTransport secret redaction on HTTP errors."""

from __future__ import annotations

import aiohttp
import pytest
from yarl import URL

from quantara.control.live_transport import LiveTelegramTransport


class _MockResponse:
    def __init__(self, status: int, message: str, url: str, payload: dict | None = None) -> None:
        self.status = status
        self.reason = message
        self.url = url
        self._payload = payload or {}

    def raise_for_status(self) -> None:
        if self.status >= 400:
            raise aiohttp.ClientResponseError(
                request_info=aiohttp.RequestInfo(
                    url=URL(self.url),
                    method="POST",
                    headers={},
                    real_url=URL(self.url),
                ),
                history=(),
                status=self.status,
                message=self.reason,
            )

    async def json(self) -> dict:
        return self._payload

    async def __aenter__(self) -> _MockResponse:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None


class _MockSession:
    def __init__(self, response: _MockResponse) -> None:
        self._response = response
        self.closed = False

    def post(self, url: str, **kwargs) -> _MockResponse:
        return self._response


@pytest.mark.asyncio
async def test_get_updates_409_does_not_leak_bot_token() -> None:
    secret_token = "9999999999:TEST_SECRET_TOKEN_XYZ"
    transport = LiveTelegramTransport(secret_token)
    resp = _MockResponse(
        status=409,
        message="Conflict",
        url=f"https://api.telegram.org/bot{secret_token}/getUpdates",
    )
    transport._session = _MockSession(resp)  # type: ignore[assignment]

    with pytest.raises(RuntimeError) as exc_info:
        await transport.get_updates(timeout=1)

    msg = str(exc_info.value)
    assert "409" in msg
    assert secret_token not in msg


@pytest.mark.asyncio
async def test_send_message_http_error_does_not_leak_bot_token() -> None:
    secret_token = "9999999999:TEST_SECRET_TOKEN_ABC"
    transport = LiveTelegramTransport(secret_token)
    resp = _MockResponse(
        status=502,
        message="Bad Gateway",
        url=f"https://api.telegram.org/bot{secret_token}/sendMessage",
    )
    transport._session = _MockSession(resp)  # type: ignore[assignment]

    with pytest.raises(RuntimeError) as exc_info:
        await transport.send_message(chat_id="12345", text="hello")

    msg = str(exc_info.value)
    assert "502" in msg
    assert secret_token not in msg
