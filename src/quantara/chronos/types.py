"""CHRONOS domain types for real-time market data ingestion (Phase 6 M1 / ADR-16)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID

from quantara.market_data import _as_decimal, _ensure_utc

__all__ = [
    "DataQualityStatus",
    "StreamEventType",
    "StreamMessage",
    "NormalizedTrade",
    "NormalizedL1Quote",
    "MarketState",
    "ChronosFeedState",
]


class DataQualityStatus(StrEnum):
    """Categorical data quality classification for real-time feed events."""

    PRISTINE = "pristine"
    DEGRADED = "degraded"
    STALE = "stale"
    GAP_DETECTED = "gap_detected"
    UNSYNCHRONIZED = "unsynchronized"
    DISCONNECTED = "disconnected"


class StreamEventType(StrEnum):
    """Event type of real-time stream message."""

    QUOTE = "quote"
    TRADE = "trade"
    HEARTBEAT = "heartbeat"
    BOOK_SNAPSHOT = "book_snapshot"
    BOOK_DELTA = "book_delta"


class ChronosFeedState(StrEnum):
    """Operational connection and health state of a CHRONOS feed transport."""

    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    SYNCHRONIZING = "synchronizing"
    STREAMING = "streaming"
    DEGRADED = "degraded"
    RECONNECTING = "reconnecting"


@dataclass(frozen=True)
class StreamMessage:
    """Raw transport message received from WebSocket stream with envelope metadata."""

    source: str
    channel: str
    sequence: int
    received_time_ns: int
    raw_payload: str
    client_received_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "client_received_at",
            _ensure_utc(self.client_received_at, "client_received_at"),
        )
        if self.sequence < 0:
            raise ValueError("sequence must be non-negative")


@dataclass(frozen=True)
class NormalizedTrade:
    """Normalized real-time public trade event."""

    instrument_id: UUID
    source: str
    trade_id: str
    sequence: int
    event_time_ns: int
    price: Decimal
    quantity: Decimal
    side: str  # "buy" | "sell" | "unknown"
    received_time_ns: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "price", _as_decimal(self.price, field_name="price"))
        object.__setattr__(self, "quantity", _as_decimal(self.quantity, field_name="quantity"))
        if self.price <= 0:
            raise ValueError("price must be strictly positive")
        if self.quantity <= 0:
            raise ValueError("quantity must be strictly positive")


@dataclass(frozen=True)
class NormalizedL1Quote:
    """Normalized top-of-book L1 bid/ask quote event."""

    instrument_id: UUID
    source: str
    sequence: int
    event_time_ns: int
    bid: Decimal
    ask: Decimal
    bid_size: Decimal
    ask_size: Decimal
    received_time_ns: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "bid", _as_decimal(self.bid, field_name="bid"))
        object.__setattr__(self, "ask", _as_decimal(self.ask, field_name="ask"))
        object.__setattr__(self, "bid_size", _as_decimal(self.bid_size, field_name="bid_size"))
        object.__setattr__(self, "ask_size", _as_decimal(self.ask_size, field_name="ask_size"))
        if self.bid <= 0 or self.ask <= 0:
            raise ValueError("bid and ask must be strictly positive")
        if self.bid >= self.ask:
            raise ValueError(f"crossed or locked market: bid ({self.bid}) >= ask ({self.ask})")
        if self.bid_size < 0 or self.ask_size < 0:
            raise ValueError("bid_size and ask_size cannot be negative")

    @property
    def mid_price(self) -> Decimal:
        return (self.bid + self.ask) / Decimal("2")

    @property
    def spread(self) -> Decimal:
        return self.ask - self.bid


@dataclass(frozen=True)
class MarketState:
    """Canonical immutable snapshot of observable market conditions at a point in time (ADR-16)."""

    market_state_id: str
    instrument_id: UUID
    source: str
    event_timestamp_ns: int
    received_timestamp_ns: int
    sequence_number: int
    best_bid: Decimal
    best_ask: Decimal
    best_bid_size: Decimal
    best_ask_size: Decimal
    last_trade_price: Decimal | None
    last_trade_size: Decimal | None
    data_quality: DataQualityStatus
    freshness_ns: int
    schema_version: str = "chronos.v1"
    brooks_regime: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "best_bid", _as_decimal(self.best_bid, field_name="best_bid"))
        object.__setattr__(self, "best_ask", _as_decimal(self.best_ask, field_name="best_ask"))
        object.__setattr__(
            self, "best_bid_size", _as_decimal(self.best_bid_size, field_name="best_bid_size")
        )
        object.__setattr__(
            self, "best_ask_size", _as_decimal(self.best_ask_size, field_name="best_ask_size")
        )
        if self.last_trade_price is not None:
            object.__setattr__(
                self,
                "last_trade_price",
                _as_decimal(self.last_trade_price, field_name="last_trade_price"),
            )
        if self.last_trade_size is not None:
            object.__setattr__(
                self,
                "last_trade_size",
                _as_decimal(self.last_trade_size, field_name="last_trade_size"),
            )
        if self.best_bid >= self.best_ask:
            raise ValueError(f"crossed market in state: {self.best_bid} >= {self.best_ask}")

    @classmethod
    def create(
        cls,
        *,
        instrument_id: UUID,
        source: str,
        event_timestamp_ns: int,
        received_timestamp_ns: int,
        sequence_number: int,
        best_bid: Decimal,
        best_ask: Decimal,
        best_bid_size: Decimal,
        best_ask_size: Decimal,
        last_trade_price: Decimal | None = None,
        last_trade_size: Decimal | None = None,
        data_quality: DataQualityStatus = DataQualityStatus.PRISTINE,
        freshness_ns: int = 0,
    ) -> MarketState:
        """Create a MarketState and calculate its canonical deterministic SHA-256 ID."""
        payload: dict[str, Any] = {
            "instrument_id": str(instrument_id),
            "source": source,
            "event_timestamp_ns": event_timestamp_ns,
            "received_timestamp_ns": received_timestamp_ns,
            "sequence_number": sequence_number,
            "best_bid": str(best_bid),
            "best_ask": str(best_ask),
            "best_bid_size": str(best_bid_size),
            "best_ask_size": str(best_ask_size),
            "last_trade_price": str(last_trade_price) if last_trade_price is not None else None,
            "last_trade_size": str(last_trade_size) if last_trade_size is not None else None,
            "data_quality": data_quality.value,
            "schema_version": "chronos.v1",
        }
        canonical_str = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(canonical_str.encode("utf-8")).hexdigest()

        return cls(
            market_state_id=digest,
            instrument_id=instrument_id,
            source=source,
            event_timestamp_ns=event_timestamp_ns,
            received_timestamp_ns=received_timestamp_ns,
            sequence_number=sequence_number,
            best_bid=best_bid,
            best_ask=best_ask,
            best_bid_size=best_bid_size,
            best_ask_size=best_ask_size,
            last_trade_price=last_trade_price,
            last_trade_size=last_trade_size,
            data_quality=data_quality,
            freshness_ns=freshness_ns,
            schema_version="chronos.v1",
        )
