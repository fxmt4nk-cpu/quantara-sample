"""CHRONOS streaming client and WebSocket feed adapter protocol."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from quantara.chronos.materializer import MarketStateMaterializer
from quantara.chronos.sequencing import SequenceGuard
from quantara.chronos.types import (
    ChronosFeedState,
    DataQualityStatus,
    MarketState,
    NormalizedL1Quote,
    NormalizedTrade,
    StreamMessage,
)

__all__ = [
    "WebSocketTransportProtocol",
    "ChronosFeedHandler",
    "MockWebSocketTransport",
]


class WebSocketTransportProtocol(Protocol):
    """Protocol for asynchronous streaming network transports."""

    async def connect(self, url: str) -> None: ...
    async def disconnect(self) -> None: ...
    async def send_json(self, payload: dict[str, object]) -> None: ...
    def stream_messages(self) -> AsyncIterator[StreamMessage]: ...
    @property
    def is_connected(self) -> bool: ...


@dataclass
class MockWebSocketTransport:
    """Mock WebSocket transport for testing and deterministic feed simulation."""

    _queue: asyncio.Queue[StreamMessage | None]
    _connected: bool = False

    def __init__(self) -> None:
        self._queue = asyncio.Queue()
        self._connected = False

    async def connect(self, url: str) -> None:
        self._connected = True

    async def disconnect(self) -> None:
        self._connected = False
        await self._queue.put(None)

    async def send_json(self, payload: dict[str, object]) -> None:
        if not self._connected:
            raise ConnectionError("not connected")

    async def inject_message(self, message: StreamMessage) -> None:
        await self._queue.put(message)

    async def stream_messages(self) -> AsyncIterator[StreamMessage]:
        while self._connected:
            msg = await self._queue.get()
            if msg is None:
                break
            yield msg

    @property
    def is_connected(self) -> bool:
        return self._connected


class ChronosFeedHandler:
    """Manages stream processing, sequence guard, materialization, and reconnect lifecycle."""

    def __init__(
        self,
        *,
        instrument_id: UUID,
        source: str,
        transport: WebSocketTransportProtocol,
        feed_url: str,
        max_staleness_ns: int = 2_000_000_000,
    ) -> None:
        self.instrument_id = instrument_id
        self.source = source
        self.transport = transport
        self.feed_url = feed_url

        self.sequence_guard = SequenceGuard()
        self.materializer = MarketStateMaterializer(
            instrument_id=instrument_id, source=source, max_staleness_ns=max_staleness_ns
        )
        self._state: ChronosFeedState = ChronosFeedState.DISCONNECTED
        self._latest_state: MarketState | None = None

    @property
    def feed_state(self) -> ChronosFeedState:
        return self._state

    @property
    def latest_market_state(self) -> MarketState | None:
        return self._latest_state

    async def start(self) -> None:
        """Connect to WebSocket transport and transition state."""
        self._state = ChronosFeedState.CONNECTING
        await self.transport.connect(self.feed_url)
        self._state = ChronosFeedState.STREAMING
        self.materializer.set_quality(DataQualityStatus.PRISTINE)

    async def stop(self) -> None:
        """Disconnect and transition state to DISCONNECTED."""
        self._state = ChronosFeedState.DISCONNECTED
        self.materializer.set_quality(DataQualityStatus.DISCONNECTED)
        await self.transport.disconnect()

    def process_raw_message(self, message: StreamMessage) -> MarketState | None:
        """Parse raw stream message, run sequence verification, and update MarketState."""
        verification = self.sequence_guard.check_and_update(message)

        if verification.is_duplicate:
            # Ignore duplicate delivery
            return self._latest_state

        payload = json.loads(message.raw_payload)
        event_type = payload.get("type")

        quality = verification.quality_status

        if event_type == "quote":
            quote = NormalizedL1Quote(
                instrument_id=self.instrument_id,
                source=self.source,
                sequence=message.sequence,
                event_time_ns=int(payload["event_time_ns"]),
                bid=Decimal(str(payload["bid"])),
                ask=Decimal(str(payload["ask"])),
                bid_size=Decimal(str(payload["bid_size"])),
                ask_size=Decimal(str(payload["ask_size"])),
                received_time_ns=message.received_time_ns,
            )
            state = self.materializer.apply_quote(quote, quality=quality)
            self._latest_state = state
            return state

        elif event_type == "trade":
            trade = NormalizedTrade(
                instrument_id=self.instrument_id,
                source=self.source,
                trade_id=str(payload["trade_id"]),
                sequence=message.sequence,
                event_time_ns=int(payload["event_time_ns"]),
                price=Decimal(str(payload["price"])),
                quantity=Decimal(str(payload["quantity"])),
                side=str(payload["side"]),
                received_time_ns=message.received_time_ns,
            )
            state = self.materializer.apply_trade(trade, quality=quality)
            self._latest_state = state
            return state

        return self._latest_state
