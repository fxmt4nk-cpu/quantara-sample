from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from quantara.market_data import (
    CandleRequest,
    InstrumentMapping,
    InstrumentRef,
    InstrumentSpecification,
    MarketUniverse,
    NormalizedCandle,
    ProductType,
    QuoteEvent,
    RawPage,
    Spread,
    Timeframe,
    VolumeUnit,
)


def test_timeframe_enum_and_duration() -> None:
    assert Timeframe.M1.duration == timedelta(minutes=1)
    assert Timeframe.H1.seconds == 3600
    assert Timeframe.D1.value == "D1"


def test_market_universe_has_phase_3a_instruments() -> None:
    universe = MarketUniverse()
    assert "EUR/USD" in universe.base_pairs
    assert "BTC/USD" in universe.crypto_pairs
    assert "ETH/USD" in universe.crypto_pairs


def test_instrument_ref_is_canonical_and_timezone_safe() -> None:
    instrument = InstrumentRef(
        product_type=ProductType.FOREX,
        base="eur",
        quote="usd",
        venue="otc",
        effective_start=datetime(2024, 1, 1, tzinfo=UTC),
    )
    assert instrument.base == "EUR"
    assert instrument.quote == "USD"
    assert instrument.canonical_symbol == "EUR/USD"
    assert instrument.venue == "otc"

    with pytest.raises(ValueError):
        InstrumentRef(base="EUR", quote="USD", effective_start=datetime(2024, 1, 1))


def test_instrument_specification_validates_volume_and_tick_size() -> None:
    spec = InstrumentSpecification(
        product_type=ProductType.CRYPTO,
        base="BTC",
        quote="USD",
        venue="coinbase",
        tick_size="0.01",
        contract_multiplier="1",
        volume_unit=VolumeUnit.BASE,
    )
    assert spec.volume_unit == VolumeUnit.BASE
    assert spec.tick_size == Decimal("0.01")

    with pytest.raises(ValueError):
        InstrumentSpecification(tick_size=0, contract_multiplier=1)


def test_candle_request_generates_deterministic_key() -> None:
    instrument = InstrumentRef(base="EUR", quote="USD")
    start = datetime(2024, 1, 1, 0, 0, tzinfo=UTC)
    end = datetime(2024, 1, 1, 1, 0, tzinfo=UTC)
    request_a = CandleRequest(
        instrument=instrument, timeframe=Timeframe.H1, start_time=start, end_time=end
    )
    request_b = CandleRequest(
        instrument=instrument, timeframe=Timeframe.H1, start_time=start, end_time=end
    )
    assert request_a.request_key == request_b.request_key
    assert len(request_a.request_key) == 64


def test_raw_page_recomputes_payload_hash() -> None:
    payload = b"raw payload"
    page = RawPage(
        source_id=InstrumentRef().instrument_id,
        request_key="abc123",
        page_number=1,
        received_at=datetime(2024, 1, 1, tzinfo=UTC),
        payload=payload,
    )
    assert page.payload_sha256 == "c9aa5a2ee79cea487d160ba23a3e94ba73029059da120a4b7faaa25a460751dd"


def test_normalized_candle_and_quote_event_enforce_semantics() -> None:
    base_time = datetime(2024, 1, 1, tzinfo=UTC)
    mapping = InstrumentMapping(provider_symbol="binance:BTCUSD")
    candle = NormalizedCandle(
        instrument_id=InstrumentRef().instrument_id,
        specification_id=InstrumentRef().specification_id,
        source_id=InstrumentRef().instrument_id,
        mapping_id=mapping.mapping_id,
        run_id=InstrumentRef().instrument_id,
        timeframe=Timeframe.M1,
        bar_start_ns=0,
        bar_end_ns=60_000_000_000,
        open="1.0",
        high="1.2",
        low="0.9",
        close="1.1",
        volume="500",
        volume_unit=VolumeUnit.BASE,
        availability_time=base_time,
        ingestion_time=base_time,
    )
    assert candle.volume == Decimal("500")

    quote = QuoteEvent(
        instrument_id=candle.instrument_id,
        specification_id=candle.specification_id,
        source_id=candle.source_id,
        mapping_id=candle.mapping_id,
        run_id=candle.run_id,
        event_time_ns=1_000,
        bid="1.00",
        ask="1.02",
        bid_size="10",
        ask_size="10",
        availability_time=base_time,
        ingestion_time=base_time,
    )
    assert quote.ask >= quote.bid

    crossed_quote = QuoteEvent(
        instrument_id=candle.instrument_id,
        specification_id=candle.specification_id,
        source_id=candle.source_id,
        mapping_id=candle.mapping_id,
        run_id=candle.run_id,
        event_time_ns=2_000,
        bid="2.0",
        ask="1.0",
        bid_size="10",
        ask_size="10",
        availability_time=base_time,
        ingestion_time=base_time,
    )
    assert crossed_quote.ask < crossed_quote.bid


def test_spread_is_derived_from_bid_ask() -> None:
    spread = Spread(
        instrument_id=InstrumentRef().instrument_id,
        event_time_ns=42,
        bid="10.0",
        ask="10.5",
    )
    assert spread.spread_price == Decimal("0.5")

    with pytest.raises(ValueError):
        Spread(instrument_id=InstrumentRef().instrument_id, event_time_ns=42, bid="10.0", ask="9.9")
