"""3G-close boundary tests: entitlement, corrections, secret-free errors (Atlas Order 1).

Fake transport only. No live network, no credentials.
"""

from __future__ import annotations

import io
from datetime import UTC, datetime, timedelta
from urllib.error import HTTPError
from uuid import UUID

import pytest

from quantara.ingestion.errors import IngestionError, IngestionErrorCategory
from quantara.ingestion.providers.coinbase import (
    CoinbaseHistoricalProvider,
    DefaultCoinbaseHttpTransport,
    TokenBucketRateLimiter,
)
from quantara.ingestion.providers.kraken import KrakenHistoricalProvider

SOURCE_ID = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")

FORBIDDEN_SUBSTRINGS = ("api_key", "apikey", "secret", "password", "bearer ")


def _http_error(code: int, retry_after: str | None = None) -> HTTPError:
    headers = {"Retry-After": retry_after} if retry_after is not None else {}
    return HTTPError(
        "https://api.exchange.coinbase.com/products/BTC-USD/candles",
        code,
        "mock",
        headers,  # type: ignore[arg-type]
        io.BytesIO(b"mock-body"),
    )


class _FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self, limit: int) -> bytes:
        assert len(self._payload) <= limit
        return self._payload


def _transport_with(
    monkeypatch: pytest.MonkeyPatch, effects: list[object]
) -> DefaultCoinbaseHttpTransport:
    import quantara.ingestion.providers.coinbase as coinbase_module

    calls = {"count": 0}

    def fake_urlopen(request: object, timeout: float) -> _FakeResponse:
        index = calls["count"]
        calls["count"] += 1
        effect = effects[min(index, len(effects) - 1)]
        if isinstance(effect, Exception):
            raise effect
        return _FakeResponse(effect)

    monkeypatch.setattr(coinbase_module, "urlopen", fake_urlopen)
    limiter = TokenBucketRateLimiter(
        rate_per_second=1000.0,
        burst_capacity=1000.0,
        sleep=lambda _: None,
        clock=lambda: 0.0,
    )
    return DefaultCoinbaseHttpTransport(rate_limiter=limiter, sleep=lambda _: None)


class TestCoinbaseTransportBoundaries:
    def test_rate_limit_retries_then_succeeds(self, monkeypatch: pytest.MonkeyPatch) -> None:
        transport = _transport_with(monkeypatch, [_http_error(429, "1"), b"[]"])
        assert transport.get("https://example.invalid/x") == b"[]"
        assert transport.retry_count == 1

    def test_rate_limit_exhaustion_is_retryable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        transport = _transport_with(monkeypatch, [_http_error(429, "1")] * 5)
        with pytest.raises(IngestionError) as exc_info:
            transport.get("https://example.invalid/x")
        assert exc_info.value.category == IngestionErrorCategory.RATE_LIMIT
        assert exc_info.value.retryable is True

    def test_auth_failure_is_not_retryable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for code in (401, 403):
            transport = _transport_with(monkeypatch, [_http_error(code)])
            with pytest.raises(IngestionError) as exc_info:
                transport.get("https://example.invalid/x")
            assert exc_info.value.category == IngestionErrorCategory.AUTHENTICATION
            assert exc_info.value.retryable is False
            for forbidden in FORBIDDEN_SUBSTRINGS:
                assert forbidden not in str(exc_info.value).lower()


class TestProviderContractBoundaries:
    @pytest.mark.parametrize("provider_cls", [CoinbaseHistoricalProvider, KrakenHistoricalProvider])
    def test_corrections_are_not_supported(self, provider_cls: type) -> None:
        provider = provider_cls(source_id=SOURCE_ID)
        assert provider.capabilities.supports_corrections is False

    @pytest.mark.parametrize("provider_cls", [CoinbaseHistoricalProvider, KrakenHistoricalProvider])
    def test_provider_exposes_no_secrets(self, provider_cls: type) -> None:
        provider = provider_cls(source_id=SOURCE_ID)
        haystack = f"{provider.provider_id} {provider.capabilities}".lower()
        for forbidden in FORBIDDEN_SUBSTRINGS:
            assert forbidden not in haystack

    def test_coinbase_request_url_carries_no_secrets(self) -> None:
        urls: list[str] = []

        class RecordingTransport:
            def get(self, url: str) -> bytes:
                urls.append(url)
                return b"[]"

        from quantara.market_data import (
            CandleRequest,
            InstrumentMapping,
            InstrumentRef,
            ProductType,
            Timeframe,
        )

        start = datetime(2024, 2, 5, tzinfo=UTC)
        instrument = InstrumentRef(
            instrument_id=UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"),
            specification_id=UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc"),
            product_type=ProductType.CRYPTO,
            base="BTC",
            quote="USD",
            effective_start=start - timedelta(days=1),
        )
        request = CandleRequest(
            instrument=instrument,
            timeframe=Timeframe.M1,
            start_time=start,
            end_time=start + timedelta(minutes=5),
        )
        mapping = InstrumentMapping(
            mapping_id=UUID("dddddddd-dddd-4ddd-8ddd-dddddddddddd"),
            instrument_id=instrument.instrument_id,
            source_id=SOURCE_ID,
            provider_symbol="BTC-USD",
            effective_start=start - timedelta(days=1),
        )
        provider = CoinbaseHistoricalProvider(
            source_id=SOURCE_ID,
            transport=RecordingTransport(),  # type: ignore[arg-type]
        )
        provider.fetch_page(request, mapping, page_number=0, cursor=None)
        assert len(urls) == 1
        lowered = urls[0].lower()
        for forbidden in (*FORBIDDEN_SUBSTRINGS, "key=", "token="):
            assert forbidden not in lowered
