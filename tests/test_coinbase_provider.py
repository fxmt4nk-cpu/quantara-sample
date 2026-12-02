"""Unit tests for the Coinbase historical market-data provider adapter."""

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
from quantara.ingestion.providers.coinbase import (
    CoinbaseHistoricalProvider,
    TokenBucketRateLimiter,
)
from quantara.market_data import (
    CandleRequest,
    InstrumentMapping,
    InstrumentRef,
    ProductType,
    Timeframe,
)

SOURCE_ID = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
INSTRUMENT_ID = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
SPECIFICATION_ID = UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc")
MAPPING_ID = UUID("dddddddd-dddd-4ddd-8ddd-dddddddddddd")

START = datetime(2024, 2, 5, 0, 0, tzinfo=UTC)
END = START + timedelta(hours=5)

SAMPLE_CANDLES = [
    [1707091200, 42000.0, 42500.0, 42100.0, 42400.0, 12.5],
    [1707091260, 42400.0, 42600.0, 42400.0, 42550.0, 8.3],
]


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
        provider_symbol="BTC-USD",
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


class TestCoinbaseProviderProtocol:
    def test_implements_historical_provider_protocol(self) -> None:
        provider = CoinbaseHistoricalProvider(source_id=SOURCE_ID)
        assert isinstance(provider, HistoricalProvider)
        assert provider.provider_id == "coinbase.exchange.candles.v1"
        assert provider.source_id == SOURCE_ID

    def test_capabilities_are_valid(self) -> None:
        provider = CoinbaseHistoricalProvider(source_id=SOURCE_ID)
        caps = provider.capabilities
        assert isinstance(caps, IngestionCapabilities)
        assert caps.supports_candles is True
        assert caps.supports_quotes is False
        assert caps.supports_bid_ask is False
        assert Timeframe.M1 in caps.supported_timeframes
        assert Timeframe.D1 in caps.supported_timeframes
        assert caps.maximum_request_span == timedelta(minutes=300)
        assert caps.supports_pagination is True
        assert caps.maximum_pages == 500


class TestCoinbaseFetchPage:
    def test_fetch_page_happy_path(
        self, candle_request: CandleRequest, mapping: InstrumentMapping
    ) -> None:
        payload = json.dumps(SAMPLE_CANDLES).encode("utf-8")
        transport = MockHttpTransport([payload])
        clock_time = datetime(2024, 2, 5, 6, 0, tzinfo=UTC)
        provider = CoinbaseHistoricalProvider(
            source_id=SOURCE_ID,
            transport=transport,
            clock=lambda: clock_time,
        )

        page = provider.fetch_page(candle_request, mapping, page_number=0, cursor=None)

        assert len(transport.urls_requested) == 1
        url = transport.urls_requested[0]
        assert "BTC-USD" in url
        assert "granularity=60" in url

        assert page.coverage_start == START
        assert page.coverage_end == START + timedelta(minutes=300)
        assert page.raw_page.source_id == SOURCE_ID
        assert page.raw_page.page_number == 0
        assert page.raw_page.payload_sha256 == hashlib.sha256(payload).hexdigest()
        assert page.raw_page.payload == payload
        assert page.raw_page.received_at == clock_time
        assert page.raw_page.cursor_out is None

    def test_fetch_page_pagination_sets_cursor_out(self, mapping: InstrumentMapping) -> None:
        long_end = START + timedelta(hours=10)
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
        payload = json.dumps(SAMPLE_CANDLES).encode("utf-8")
        transport = MockHttpTransport([payload])
        provider = CoinbaseHistoricalProvider(source_id=SOURCE_ID, transport=transport)

        page = provider.fetch_page(request, mapping, page_number=0, cursor=None)

        assert page.raw_page.cursor_out is not None
        assert "2024-02-05T05:00:00Z" in page.raw_page.cursor_out

    def test_fetch_page_with_valid_cursor(
        self, candle_request: CandleRequest, mapping: InstrumentMapping
    ) -> None:
        cursor = (START + timedelta(minutes=60)).isoformat().replace("+00:00", "Z")
        payload = json.dumps(SAMPLE_CANDLES).encode("utf-8")
        transport = MockHttpTransport([payload])
        provider = CoinbaseHistoricalProvider(source_id=SOURCE_ID, transport=transport)

        page = provider.fetch_page(candle_request, mapping, page_number=1, cursor=cursor)

        assert page.coverage_start == START + timedelta(minutes=60)
        assert page.raw_page.cursor_in == cursor

    def test_fetch_page_rejects_unsafe_cursor(
        self, candle_request: CandleRequest, mapping: InstrumentMapping
    ) -> None:
        provider = CoinbaseHistoricalProvider(source_id=SOURCE_ID)
        with pytest.raises(IngestionError) as exc_info:
            provider.fetch_page(candle_request, mapping, page_number=1, cursor="invalid-not-a-date")
        assert exc_info.value.category == IngestionErrorCategory.PAGINATION_ERROR

    def test_fetch_page_beyond_request_end_raises_pagination_error(
        self, candle_request: CandleRequest, mapping: InstrumentMapping
    ) -> None:
        provider = CoinbaseHistoricalProvider(source_id=SOURCE_ID)
        with pytest.raises(IngestionError) as exc_info:
            provider.fetch_page(candle_request, mapping, page_number=10, cursor=None)
        assert exc_info.value.category == IngestionErrorCategory.PAGINATION_ERROR

    def test_fetch_page_non_json_raises_provider_data_error(
        self, candle_request: CandleRequest, mapping: InstrumentMapping
    ) -> None:
        transport = MockHttpTransport([b"<html>502 Bad Gateway</html>"])
        provider = CoinbaseHistoricalProvider(source_id=SOURCE_ID, transport=transport)
        with pytest.raises(IngestionError) as exc_info:
            provider.fetch_page(candle_request, mapping, page_number=0, cursor=None)
        assert exc_info.value.category == IngestionErrorCategory.PROVIDER_DATA_ERROR

    def test_fetch_page_json_object_not_array_raises_provider_data_error(
        self, candle_request: CandleRequest, mapping: InstrumentMapping
    ) -> None:
        transport = MockHttpTransport([json.dumps({"error": "something"}).encode("utf-8")])
        provider = CoinbaseHistoricalProvider(source_id=SOURCE_ID, transport=transport)
        with pytest.raises(IngestionError) as exc_info:
            provider.fetch_page(candle_request, mapping, page_number=0, cursor=None)
        assert exc_info.value.category == IngestionErrorCategory.PROVIDER_DATA_ERROR

    @pytest.mark.parametrize(
        "timeframe,expected_granularity",
        [
            (Timeframe.M1, 60),
            (Timeframe.M5, 300),
            (Timeframe.M15, 900),
            (Timeframe.M30, 1800),
            (Timeframe.H1, 3600),
            (Timeframe.H4, 14400),
            (Timeframe.D1, 86400),
        ],
    )
    def test_supported_timeframes_map_correctly(
        self,
        timeframe: Timeframe,
        expected_granularity: int,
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
            end_time=START + timedelta(days=1),
        )
        payload = json.dumps([]).encode("utf-8")
        transport = MockHttpTransport([payload])
        provider = CoinbaseHistoricalProvider(source_id=SOURCE_ID, transport=transport)

        provider.fetch_page(request, mapping, page_number=0, cursor=None)
        assert f"granularity={expected_granularity}" in transport.urls_requested[0]


class TestCursorSafety:
    def test_valid_iso_cursors_are_safe(self) -> None:
        provider = CoinbaseHistoricalProvider(source_id=SOURCE_ID)
        assert provider.cursor_is_safe("2024-02-05T00:00:00Z") is True
        assert provider.cursor_is_safe("2024-02-05T00:00:00+00:00") is True

    def test_invalid_cursors_are_unsafe(self) -> None:
        provider = CoinbaseHistoricalProvider(source_id=SOURCE_ID)
        assert provider.cursor_is_safe("") is False
        assert provider.cursor_is_safe("not-a-date") is False
        assert provider.cursor_is_safe("2024-02-05") is False
        assert provider.cursor_is_safe("x" * 65) is False


class TestTokenBucketRateLimiter:
    def test_rate_limiter_allows_burst(self) -> None:
        slept: list[float] = []
        clock_val = 0.0

        def fake_clock() -> float:
            return clock_val

        def fake_sleep(duration: float) -> None:
            nonlocal clock_val
            slept.append(duration)
            clock_val += duration

        limiter = TokenBucketRateLimiter(
            rate_per_second=10.0,
            burst_capacity=5.0,
            sleep=fake_sleep,
            clock=fake_clock,
        )

        for _ in range(5):
            limiter.acquire()

        assert len(slept) == 0

    def test_rate_limiter_paces_after_burst(self) -> None:
        slept: list[float] = []
        clock_val = 0.0

        def fake_clock() -> float:
            return clock_val

        def fake_sleep(duration: float) -> None:
            nonlocal clock_val
            slept.append(duration)
            clock_val += duration

        limiter = TokenBucketRateLimiter(
            rate_per_second=10.0,
            burst_capacity=2.0,
            sleep=fake_sleep,
            clock=fake_clock,
        )

        limiter.acquire()
        limiter.acquire()
        limiter.acquire()

        assert len(slept) > 0
        assert pytest.approx(slept[0], 0.01) == 0.1

    def test_invalid_parameters_raise_value_error(self) -> None:
        with pytest.raises(ValueError):
            TokenBucketRateLimiter(rate_per_second=0)
        with pytest.raises(ValueError):
            TokenBucketRateLimiter(rate_per_second=10, burst_capacity=0.5)
