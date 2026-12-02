"""Unit tests for the Kraken historical market-data provider adapter."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from quantara.ingestion.errors import (
    IngestionError,
    IngestionErrorCategory,
)
from quantara.ingestion.protocols import HistoricalProvider, IngestionCapabilities
from quantara.ingestion.providers.kraken import KrakenHistoricalProvider
from quantara.market_data import (
    CandleRequest,
    InstrumentMapping,
    InstrumentRef,
    ProductType,
    Timeframe,
)

SOURCE_ID = UUID("bbbbbbbb-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
INSTRUMENT_ID = UUID("cccccccc-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
SPECIFICATION_ID = UUID("dddddddd-cccc-4ccc-8ccc-cccccccccccc")
MAPPING_ID = UUID("eeeeeeee-dddd-4ddd-8ddd-dddddddddddd")

START = datetime(2024, 2, 5, 0, 0, tzinfo=UTC)
END = START + timedelta(hours=12)

# Sample Kraken OHLC response format
SAMPLE_KRAKEN_RESPONSE = {
    "error": [],
    "result": {
        "XXBTZUSD": [
            [1707091200, "42000.0", "42500.0", "41900.0", "42400.0", "42200.0", "15.5", 350],
            [1707091260, "42400.0", "42600.0", "42350.0", "42550.0", "42500.0", "9.2", 210],
        ],
        "last": 1707091320,
    },
}


class MockHttpTransport:
    """Mock transport returning canned bytes or raising exceptions."""

    def __init__(self, responses: list[bytes | Exception]) -> None:
        self.responses = list(responses)
        self.urls_requested: list[str] = []

    def get(self, url: str) -> bytes:
        self.urls_requested.append(url)
        if not self.responses:
            raise RuntimeError(f"No mock response queued for {url}")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture
def mapping() -> InstrumentMapping:
    return InstrumentMapping(
        mapping_id=MAPPING_ID,
        instrument_id=INSTRUMENT_ID,
        source_id=SOURCE_ID,
        provider_symbol="XBTUSD",
        effective_start=START - timedelta(days=1),
    )


@pytest.fixture
def candle_request() -> CandleRequest:
    instrument = InstrumentRef(
        instrument_id=INSTRUMENT_ID,
        specification_id=SPECIFICATION_ID,
        product_type=ProductType.CRYPTO,
        base="BTC",
        quote="USD",
        effective_start=START - timedelta(days=1),
    )
    return CandleRequest(
        instrument=instrument,
        timeframe=Timeframe.M1,
        start_time=START,
        end_time=END,
    )


class TestKrakenProviderProtocol:
    def test_implements_historical_provider_protocol(self) -> None:
        provider = KrakenHistoricalProvider(source_id=SOURCE_ID)
        assert isinstance(provider, HistoricalProvider)
        assert provider.provider_id == "kraken.spot.candles.v1"
        assert provider.source_id == SOURCE_ID

    def test_capabilities_are_valid(self) -> None:
        provider = KrakenHistoricalProvider(source_id=SOURCE_ID)
        caps = provider.capabilities
        assert isinstance(caps, IngestionCapabilities)
        assert caps.supports_candles is True
        assert caps.supports_quotes is False
        assert caps.supports_bid_ask is False
        assert Timeframe.M1 in caps.supported_timeframes
        assert Timeframe.D1 in caps.supported_timeframes
        assert caps.maximum_request_span == timedelta(minutes=720)
        assert caps.supports_pagination is True
        assert caps.maximum_pages == 500


class TestKrakenFetchPage:
    def test_fetch_page_happy_path(
        self, candle_request: CandleRequest, mapping: InstrumentMapping
    ) -> None:
        payload = json.dumps(SAMPLE_KRAKEN_RESPONSE).encode("utf-8")
        transport = MockHttpTransport([payload])
        clock_time = datetime(2024, 2, 5, 12, 0, tzinfo=UTC)
        provider = KrakenHistoricalProvider(
            source_id=SOURCE_ID,
            transport=transport,
            clock=lambda: clock_time,
        )

        page = provider.fetch_page(candle_request, mapping, page_number=0, cursor=None)

        assert len(transport.urls_requested) == 1
        url = transport.urls_requested[0]
        assert "pair=XBTUSD" in url
        assert "interval=1" in url
        assert f"since={int(START.timestamp())}" in url

        assert page.coverage_start == START
        assert page.coverage_end == START + timedelta(minutes=720)
        assert page.raw_page.source_id == SOURCE_ID
        assert page.raw_page.page_number == 0
        assert page.raw_page.payload_sha256 == hashlib.sha256(payload).hexdigest()
        assert page.raw_page.payload == payload
        assert page.raw_page.received_at == clock_time
        assert page.raw_page.cursor_out is None

    def test_fetch_page_pagination_sets_cursor_out(self, mapping: InstrumentMapping) -> None:
        long_end = START + timedelta(hours=24)
        instrument = InstrumentRef(
            instrument_id=INSTRUMENT_ID,
            specification_id=SPECIFICATION_ID,
            product_type=ProductType.CRYPTO,
            base="BTC",
            quote="USD",
            effective_start=START - timedelta(days=1),
        )
        request = CandleRequest(
            instrument=instrument,
            timeframe=Timeframe.M1,
            start_time=START,
            end_time=long_end,
        )
        payload = json.dumps(SAMPLE_KRAKEN_RESPONSE).encode("utf-8")
        transport = MockHttpTransport([payload])
        provider = KrakenHistoricalProvider(source_id=SOURCE_ID, transport=transport)

        page = provider.fetch_page(request, mapping, page_number=0, cursor=None)

        assert page.raw_page.cursor_out is not None
        assert "2024-02-05T12:00:00Z" in page.raw_page.cursor_out

    def test_fetch_page_with_valid_cursor(
        self, candle_request: CandleRequest, mapping: InstrumentMapping
    ) -> None:
        cursor = (START + timedelta(minutes=120)).isoformat().replace("+00:00", "Z")
        payload = json.dumps(SAMPLE_KRAKEN_RESPONSE).encode("utf-8")
        transport = MockHttpTransport([payload])
        provider = KrakenHistoricalProvider(source_id=SOURCE_ID, transport=transport)

        page = provider.fetch_page(candle_request, mapping, page_number=1, cursor=cursor)

        assert page.coverage_start == START + timedelta(minutes=120)
        assert page.raw_page.cursor_in == cursor

    def test_fetch_page_rejects_unsafe_cursor(
        self, candle_request: CandleRequest, mapping: InstrumentMapping
    ) -> None:
        provider = KrakenHistoricalProvider(source_id=SOURCE_ID)
        with pytest.raises(IngestionError) as exc_info:
            provider.fetch_page(candle_request, mapping, page_number=1, cursor="invalid-not-a-date")
        assert exc_info.value.category == IngestionErrorCategory.PAGINATION_ERROR

    def test_fetch_page_rate_limit_error_handling(
        self, candle_request: CandleRequest, mapping: InstrumentMapping
    ) -> None:
        error_payload = json.dumps({"error": ["EAPI:Rate limit exceeded"]}).encode("utf-8")
        transport = MockHttpTransport([error_payload])
        provider = KrakenHistoricalProvider(source_id=SOURCE_ID, transport=transport)

        with pytest.raises(IngestionError) as exc_info:
            provider.fetch_page(candle_request, mapping, page_number=0, cursor=None)

        assert exc_info.value.category == IngestionErrorCategory.RATE_LIMIT
        assert exc_info.value.retryable is True

    def test_fetch_page_general_api_error_handling(
        self, candle_request: CandleRequest, mapping: InstrumentMapping
    ) -> None:
        error_payload = json.dumps({"error": ["EQuery:Unknown asset pair"]}).encode("utf-8")
        transport = MockHttpTransport([error_payload])
        provider = KrakenHistoricalProvider(source_id=SOURCE_ID, transport=transport)

        with pytest.raises(IngestionError) as exc_info:
            provider.fetch_page(candle_request, mapping, page_number=0, cursor=None)

        assert exc_info.value.category == IngestionErrorCategory.PROVIDER_DATA_ERROR

    def test_fetch_page_non_json_raises_provider_data_error(
        self, candle_request: CandleRequest, mapping: InstrumentMapping
    ) -> None:
        transport = MockHttpTransport([b"<html>502 Bad Gateway</html>"])
        provider = KrakenHistoricalProvider(source_id=SOURCE_ID, transport=transport)
        with pytest.raises(IngestionError) as exc_info:
            provider.fetch_page(candle_request, mapping, page_number=0, cursor=None)
        assert exc_info.value.category == IngestionErrorCategory.PROVIDER_DATA_ERROR

    @pytest.mark.parametrize(
        "timeframe,expected_interval",
        [
            (Timeframe.M1, 1),
            (Timeframe.M5, 5),
            (Timeframe.M15, 15),
            (Timeframe.M30, 30),
            (Timeframe.H1, 60),
            (Timeframe.H4, 240),
            (Timeframe.D1, 1440),
        ],
    )
    def test_supported_timeframes_map_correctly(
        self,
        timeframe: Timeframe,
        expected_interval: int,
        mapping: InstrumentMapping,
    ) -> None:
        instrument = InstrumentRef(
            instrument_id=INSTRUMENT_ID,
            specification_id=SPECIFICATION_ID,
            product_type=ProductType.CRYPTO,
            base="BTC",
            quote="USD",
            effective_start=START - timedelta(days=1),
        )
        request = CandleRequest(
            instrument=instrument,
            timeframe=timeframe,
            start_time=START,
            end_time=START + timedelta(days=2),
        )
        payload = json.dumps(SAMPLE_KRAKEN_RESPONSE).encode("utf-8")
        transport = MockHttpTransport([payload])
        provider = KrakenHistoricalProvider(source_id=SOURCE_ID, transport=transport)

        provider.fetch_page(request, mapping, page_number=0, cursor=None)
        assert f"interval={expected_interval}" in transport.urls_requested[0]
