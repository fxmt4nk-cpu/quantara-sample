"""CHRONOS state materializer converting real-time events into canonical MarketState."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from quantara.chronos.types import (
    DataQualityStatus,
    MarketState,
    NormalizedL1Quote,
    NormalizedTrade,
)

__all__ = ["MarketStateMaterializer"]


class MarketStateMaterializer:
    """Maintains running order book / trade state and materializes MarketState snapshots."""

    def __init__(
        self,
        *,
        instrument_id: UUID,
        source: str,
        max_staleness_ns: int = 2_000_000_000,  # 2.0 seconds default
    ) -> None:
        self.instrument_id = instrument_id
        self.source = source
        self.max_staleness_ns = max_staleness_ns

        self._best_bid: Decimal | None = None
        self._best_ask: Decimal | None = None
        self._best_bid_size: Decimal | None = None
        self._best_ask_size: Decimal | None = None
        self._last_trade_price: Decimal | None = None
        self._last_trade_size: Decimal | None = None

        self._last_event_time_ns: int = 0
        self._last_received_time_ns: int = 0
        self._last_sequence: int = 0
        self._current_quality: DataQualityStatus = DataQualityStatus.DISCONNECTED

    def apply_quote(
        self,
        quote: NormalizedL1Quote,
        quality: DataQualityStatus = DataQualityStatus.PRISTINE,
        current_time_ns: int | None = None,
    ) -> MarketState:
        """Apply top-of-book L1 quote update and return new materialized MarketState."""
        self._best_bid = quote.bid
        self._best_ask = quote.ask
        self._best_bid_size = quote.bid_size
        self._best_ask_size = quote.ask_size
        self._last_event_time_ns = quote.event_time_ns
        self._last_received_time_ns = quote.received_time_ns
        self._last_sequence = quote.sequence
        self._current_quality = quality

        return self.materialize(current_time_ns=current_time_ns)

    def apply_trade(
        self,
        trade: NormalizedTrade,
        quality: DataQualityStatus = DataQualityStatus.PRISTINE,
        current_time_ns: int | None = None,
    ) -> MarketState:
        """Apply trade execution event and update last traded metrics."""
        self._last_trade_price = trade.price
        self._last_trade_size = trade.quantity
        self._last_event_time_ns = trade.event_time_ns
        self._last_received_time_ns = trade.received_time_ns
        self._last_sequence = trade.sequence
        self._current_quality = quality

        return self.materialize(current_time_ns=current_time_ns)

    def set_quality(self, quality: DataQualityStatus) -> None:
        """Explicitly set quality status (e.g. on disconnect or gap)."""
        self._current_quality = quality

    def materialize(self, current_time_ns: int | None = None) -> MarketState:
        """Materialize current market condition into immutable canonical MarketState."""
        if self._best_bid is None or self._best_ask is None:
            raise ValueError("cannot materialize MarketState before initial bid/ask quote")

        ref_time = self._last_received_time_ns if current_time_ns is None else current_time_ns
        freshness_ns = (
            max(0, ref_time - self._last_received_time_ns) if self._last_received_time_ns > 0 else 0
        )

        quality = self._current_quality
        if freshness_ns > self.max_staleness_ns and quality == DataQualityStatus.PRISTINE:
            quality = DataQualityStatus.STALE

        return MarketState.create(
            instrument_id=self.instrument_id,
            source=self.source,
            event_timestamp_ns=self._last_event_time_ns,
            received_timestamp_ns=self._last_received_time_ns,
            sequence_number=self._last_sequence,
            best_bid=self._best_bid,
            best_ask=self._best_ask,
            best_bid_size=self._best_bid_size if self._best_bid_size is not None else Decimal("0"),
            best_ask_size=self._best_ask_size if self._best_ask_size is not None else Decimal("0"),
            last_trade_price=self._last_trade_price,
            last_trade_size=self._last_trade_size,
            data_quality=quality,
            freshness_ns=freshness_ns,
        )
