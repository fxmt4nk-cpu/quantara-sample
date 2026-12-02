"""Unit and integration tests for CHRONOS Real-Time Market Data Engine (Phase 6 M1)."""

import json
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from quantara.chronos.client import ChronosFeedHandler, MockWebSocketTransport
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


def test_normalized_l1_quote_invariants() -> None:
    instrument_id = uuid4()
    quote = NormalizedL1Quote(
        instrument_id=instrument_id,
        source="coinbase",
        sequence=100,
        event_time_ns=1_700_000_000_000_000_000,
        bid=Decimal("50000.00"),
        ask=Decimal("50000.50"),
        bid_size=Decimal("1.5"),
        ask_size=Decimal("2.0"),
        received_time_ns=1_700_000_000_010_000_000,
    )
    assert quote.mid_price == Decimal("50000.25")
    assert quote.spread == Decimal("0.50")

    # Crossed market raises ValueError
    with pytest.raises(ValueError, match="crossed or locked market"):
        NormalizedL1Quote(
            instrument_id=instrument_id,
            source="coinbase",
            sequence=101,
            event_time_ns=1_700_000_000_000_000_000,
            bid=Decimal("50001.00"),
            ask=Decimal("50000.00"),
            bid_size=Decimal("1.0"),
            ask_size=Decimal("1.0"),
            received_time_ns=1_700_000_000_010_000_000,
        )


def test_normalized_trade_invariants() -> None:
    instrument_id = uuid4()
    trade = NormalizedTrade(
        instrument_id=instrument_id,
        source="coinbase",
        trade_id="trade_123",
        sequence=102,
        event_time_ns=1_700_000_000_000_000_000,
        price=Decimal("50000.25"),
        quantity=Decimal("0.5"),
        side="buy",
        received_time_ns=1_700_000_000_005_000_000,
    )
    assert trade.price == Decimal("50000.25")
    assert trade.quantity == Decimal("0.5")

    with pytest.raises(ValueError, match="strictly positive"):
        NormalizedTrade(
            instrument_id=instrument_id,
            source="coinbase",
            trade_id="trade_124",
            sequence=103,
            event_time_ns=1_700_000_000_000_000_000,
            price=Decimal("-10.0"),
            quantity=Decimal("1.0"),
            side="buy",
            received_time_ns=1_700_000_000_005_000_000,
        )


def test_market_state_canonical_identity() -> None:
    instrument_id = UUID("11111111-1111-4111-8111-111111111111")
    state1 = MarketState.create(
        instrument_id=instrument_id,
        source="coinbase",
        event_timestamp_ns=1000,
        received_timestamp_ns=1010,
        sequence_number=1,
        best_bid=Decimal("100.0"),
        best_ask=Decimal("101.0"),
        best_bid_size=Decimal("10.0"),
        best_ask_size=Decimal("12.0"),
    )
    state2 = MarketState.create(
        instrument_id=instrument_id,
        source="coinbase",
        event_timestamp_ns=1000,
        received_timestamp_ns=1010,
        sequence_number=1,
        best_bid=Decimal("100.0"),
        best_ask=Decimal("101.0"),
        best_bid_size=Decimal("10.0"),
        best_ask_size=Decimal("12.0"),
    )
    assert state1.market_state_id == state2.market_state_id
    assert len(state1.market_state_id) == 64


def test_sequence_guard_gap_and_duplicate_detection() -> None:
    guard = SequenceGuard()
    source = "coinbase"
    channel = "ticker"

    # Message 1
    m1 = StreamMessage(
        source=source,
        channel=channel,
        sequence=1,
        received_time_ns=100,
        raw_payload="{}",
    )
    res1 = guard.check_and_update(m1)
    assert res1.is_valid is True
    assert res1.quality_status == DataQualityStatus.PRISTINE

    # Duplicate Message 1
    res1_dup = guard.check_and_update(m1)
    assert res1_dup.is_valid is False
    assert res1_dup.is_duplicate is True
    assert res1_dup.quality_status == DataQualityStatus.DEGRADED

    # Monotonic Message 2
    m2 = StreamMessage(
        source=source,
        channel=channel,
        sequence=2,
        received_time_ns=200,
        raw_payload="{}",
    )
    res2 = guard.check_and_update(m2)
    assert res2.is_valid is True
    assert res2.is_gap is False
    assert res2.quality_status == DataQualityStatus.PRISTINE

    # Gap Message 5 (expected 3, got 5 -> gap_size = 5 - 3 = 2)
    m5 = StreamMessage(
        source=source,
        channel=channel,
        sequence=5,
        received_time_ns=500,
        raw_payload="{}",
    )
    res5 = guard.check_and_update(m5)
    assert res5.is_valid is True
    assert res5.is_gap is True
    assert res5.gap_size == 2
    assert res5.quality_status == DataQualityStatus.GAP_DETECTED


def test_market_state_materializer_and_staleness() -> None:
    instrument_id = uuid4()
    mat = MarketStateMaterializer(
        instrument_id=instrument_id, source="coinbase", max_staleness_ns=1_000_000_000
    )

    quote = NormalizedL1Quote(
        instrument_id=instrument_id,
        source="coinbase",
        sequence=1,
        event_time_ns=1_000_000_000,
        bid=Decimal("100.0"),
        ask=Decimal("100.5"),
        bid_size=Decimal("1.0"),
        ask_size=Decimal("2.0"),
        received_time_ns=1_000_000_000,
    )
    state = mat.apply_quote(quote, quality=DataQualityStatus.PRISTINE)
    assert state.best_bid == Decimal("100.0")
    assert state.best_ask == Decimal("100.5")
    assert state.data_quality == DataQualityStatus.PRISTINE

    # Check with synthetic future clock exceeding max_staleness_ns
    stale_state = mat.materialize(current_time_ns=3_000_000_000)
    assert stale_state.data_quality == DataQualityStatus.STALE


def test_chronos_feed_handler_e2e() -> None:
    import asyncio

    async def _run_e2e() -> None:
        instrument_id = uuid4()
        transport = MockWebSocketTransport()
        handler = ChronosFeedHandler(
            instrument_id=instrument_id,
            source="coinbase",
            transport=transport,
            feed_url="wss://ws-feed.exchange.coinbase.com",
        )

        await handler.start()
        assert handler.feed_state == ChronosFeedState.STREAMING

        # Ingest quote
        quote_payload = json.dumps(
            {
                "type": "quote",
                "event_time_ns": 1_000_000_000,
                "bid": "45000.00",
                "ask": "45001.00",
                "bid_size": "2.5",
                "ask_size": "3.0",
            }
        )
        msg1 = StreamMessage(
            source="coinbase",
            channel="ticker",
            sequence=1,
            received_time_ns=1_000_000_005,
            raw_payload=quote_payload,
        )
        state1 = handler.process_raw_message(msg1)
        assert state1 is not None
        assert state1.best_bid == Decimal("45000.00")
        assert state1.best_ask == Decimal("45001.00")
        assert state1.data_quality == DataQualityStatus.PRISTINE

        # Ingest trade
        trade_payload = json.dumps(
            {
                "type": "trade",
                "trade_id": "t1",
                "event_time_ns": 1_000_000_010,
                "price": "45000.50",
                "quantity": "0.75",
                "side": "buy",
            }
        )
        msg2 = StreamMessage(
            source="coinbase",
            channel="ticker",
            sequence=2,
            received_time_ns=1_000_000_015,
            raw_payload=trade_payload,
        )
        state2 = handler.process_raw_message(msg2)
        assert state2 is not None
        assert state2.last_trade_price == Decimal("45000.50")
        assert state2.last_trade_size == Decimal("0.75")
        assert state2.best_bid == Decimal("45000.00")

        # Ingest duplicate message 2 (should be ignored and not crash)
        state_dup = handler.process_raw_message(msg2)
        assert state_dup == state2

        await handler.stop()
        assert handler.feed_state == ChronosFeedState.DISCONNECTED

    asyncio.run(_run_e2e())
