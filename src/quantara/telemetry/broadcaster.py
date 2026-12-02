"""Thread-safe async WebSocket pub/sub broadcaster for Quantara telemetry (ADR-12, ADR-14)."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import WebSocket
from starlette.websockets import WebSocketDisconnect

__all__ = ["ConnectionManager"]

logger = logging.getLogger(__name__)


class ConnectionManager:
    """Non-blocking pub/sub hub decoupling strategy ticks from slow WebSocket clients.

    All broadcast calls use asyncio.gather with return_exceptions=True so a single
    slow or dropped client never blocks other subscribers.
    """

    def __init__(self) -> None:
        self._pool: set[WebSocket] = set()
        # In-memory buffer: latest risk_pulse snapshot for new joiners (ADR-12: no floats)
        self._latest_risk_pulse: dict[str, Any] | None = None

    async def connect(self, websocket: WebSocket) -> None:
        """Accept and register a new WebSocket connection."""
        await websocket.accept()
        self._pool.add(websocket)
        logger.debug("WS client connected (%d total)", len(self._pool))

        # Push latest risk state to new joiner immediately
        if self._latest_risk_pulse is not None:
            try:
                await websocket.send_text(json.dumps(self._latest_risk_pulse))
            except Exception as err:
                logger.debug("Failed to send cached risk_pulse to new joiner: %s", err)

    def disconnect(self, websocket: WebSocket) -> None:
        """Remove a WebSocket from the pool (sync; safe to call from except blocks)."""
        self._pool.discard(websocket)
        logger.debug("WS client disconnected (%d remaining)", len(self._pool))

    async def broadcast(self, message: dict[str, Any]) -> None:
        """Fan out a JSON message to all connected clients concurrently.

        Stale / dropped connections are purged silently; no exception is raised.
        """
        if not self._pool:
            return

        # Cache latest risk_pulse for new joiners
        if message.get("type") == "risk_pulse":
            self._latest_risk_pulse = message

        payload = json.dumps(message)
        results = await asyncio.gather(
            *[ws.send_text(payload) for ws in list(self._pool)],
            return_exceptions=True,
        )

        # Purge failed clients
        dead: list[WebSocket] = []
        for ws, result in zip(list(self._pool), results, strict=False):
            if isinstance(result, (WebSocketDisconnect, Exception)):
                dead.append(ws)
                logger.debug("Purging dead WS client: %s", type(result).__name__)

        for ws in dead:
            self._pool.discard(ws)

    @property
    def connection_count(self) -> int:
        """Return active connection count."""
        return len(self._pool)
