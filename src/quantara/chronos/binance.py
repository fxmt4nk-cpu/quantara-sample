"""Binance WebSocket Adapter (Phase 6 Paper Live Execution)."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator

import aiohttp

from quantara.chronos.client import WebSocketTransportProtocol
from quantara.chronos.types import StreamMessage

logger = logging.getLogger(__name__)


class BinanceWebSocketTransport(WebSocketTransportProtocol):
    """aiohttp-based WebSocket transport for Binance."""

    def __init__(self, symbol: str) -> None:
        self.symbol = symbol.lower()
        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._connected = False
        self._queue: asyncio.Queue[StreamMessage | None] = asyncio.Queue()
        self._listen_task: asyncio.Task[None] | None = None

    async def connect(self, url: str) -> None:
        # Binance specific: we ignore URL and connect to aggTrade and bookTicker
        ws_url = f"wss://stream.binance.com:9443/ws/{self.symbol}@aggTrade/{self.symbol}@bookTicker"
        self._session = aiohttp.ClientSession()
        self._ws = await self._session.ws_connect(ws_url)
        self._connected = True
        self._listen_task = asyncio.create_task(self._listen())
        logger.info("Connected to Binance WS: %s", ws_url)

    async def _listen(self) -> None:
        assert self._ws is not None
        sequence = 0
        try:
            async for msg in self._ws:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    data = json.loads(msg.data)
                    event_time_ns = data.get("E", 0) * 1_000_000

                    if "e" in data and data["e"] == "aggTrade":
                        # Trade
                        normalized = {
                            "type": "trade",
                            "trade_id": str(data["a"]),
                            "event_time_ns": event_time_ns,
                            "price": data["p"],
                            "quantity": data["q"],
                            "side": "sell" if data["m"] else "buy",
                        }
                    elif "u" in data:
                        # bookTicker (Quote)
                        normalized = {
                            "type": "quote",
                            "event_time_ns": event_time_ns,
                            "bid": data["b"],
                            "bid_size": data["B"],
                            "ask": data["a"],
                            "ask_size": data["A"],
                        }
                    else:
                        continue

                    stream_msg = StreamMessage(
                        source="binance",
                        channel=self.symbol,
                        sequence=sequence,
                        received_time_ns=int(asyncio.get_event_loop().time() * 1e9),
                        raw_payload=json.dumps(normalized),
                    )
                    sequence += 1
                    await self._queue.put(stream_msg)
                elif msg.type == aiohttp.WSMsgType.ERROR:
                    break
        except Exception as e:
            logger.error("Binance WS error: %s", e)
        finally:
            await self._queue.put(None)
            self._connected = False

    async def disconnect(self) -> None:
        self._connected = False
        if self._ws:
            await self._ws.close()
        if self._session:
            await self._session.close()
        if self._listen_task:
            self._listen_task.cancel()
        await self._queue.put(None)

    async def send_json(self, payload: dict[str, object]) -> None:
        pass

    async def stream_messages(self) -> AsyncIterator[StreamMessage]:
        while self._connected:
            msg = await self._queue.get()
            if msg is None:
                break
            yield msg

    @property
    def is_connected(self) -> bool:
        return self._connected
