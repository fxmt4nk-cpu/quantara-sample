"""Coinbase Exchange historical market-data provider adapter."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import UUID, uuid5

from quantara.ingestion.errors import (
    IngestionError,
    IngestionErrorCategory,
)
from quantara.ingestion.protocols import (
    HistoricalPage,
    IngestionCapabilities,
)
from quantara.market_data import CandleRequest, InstrumentMapping, RawPage, Timeframe

_NAMESPACE = UUID("4f542c1a-ae29-5d07-837b-7a07b6283c9b")
_BASE_URL = "https://api.exchange.coinbase.com"
_MAX_RESPONSE_BYTES = 2_000_000
_MAX_CANDLES_PER_REQUEST = 300
_DEFAULT_TIMEOUT_SECONDS = 20.0
_MAX_RETRIES = 3

_GRANULARITY_MAP: Mapping[Timeframe, int] = {
    Timeframe.M1: 60,
    Timeframe.M5: 300,
    Timeframe.M15: 900,
    Timeframe.M30: 1800,
    Timeframe.H1: 3600,
    Timeframe.H4: 14400,
    Timeframe.D1: 86400,
}

_SUPPORTED_TIMEFRAMES = frozenset(_GRANULARITY_MAP.keys())


class HttpTransport(Protocol):
    """Transport protocol for decoupling network I/O from provider logic."""

    def get(self, url: str) -> bytes: ...


class TokenBucketRateLimiter:
    """Token-bucket rate limiter implementing the AsyncThrottler pattern."""

    def __init__(
        self,
        *,
        rate_per_second: float = 10.0,
        burst_capacity: float = 15.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if rate_per_second <= 0:
            raise ValueError("rate_per_second must be positive")
        if burst_capacity < 1.0:
            raise ValueError("burst_capacity must be at least 1.0")
        self.rate_per_second = rate_per_second
        self.burst_capacity = burst_capacity
        self._tokens = burst_capacity
        self._last_refill = clock()
        self._sleep = sleep
        self._clock = clock

    def acquire(self) -> None:
        """Block until one token is available."""
        now = self._clock()
        elapsed = now - self._last_refill
        self._tokens = min(self.burst_capacity, self._tokens + elapsed * self.rate_per_second)
        self._last_refill = now

        if self._tokens < 1.0:
            required_wait = (1.0 - self._tokens) / self.rate_per_second
            if required_wait > 0:
                self._sleep(required_wait)
                now = self._clock()
                elapsed = now - self._last_refill
                self._tokens = min(
                    self.burst_capacity, self._tokens + elapsed * self.rate_per_second
                )
                self._last_refill = now

        self._tokens = max(0.0, self._tokens - 1.0)


class DefaultCoinbaseHttpTransport:
    """Standard HTTP transport for Coinbase with bounded retries and token-bucket pacing."""

    def __init__(
        self,
        *,
        rate_limiter: TokenBucketRateLimiter | None = None,
        timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.rate_limiter = rate_limiter or TokenBucketRateLimiter(
            rate_per_second=10.0, burst_capacity=15.0
        )
        self.timeout_seconds = timeout_seconds
        self._sleep = sleep
        self.request_count = 0
        self.retry_count = 0

    def get(self, url: str) -> bytes:
        for attempt in range(_MAX_RETRIES + 1):
            self.rate_limiter.acquire()
            self.request_count += 1
            request = Request(
                url,
                headers={
                    "Accept": "application/json",
                    "User-Agent": "Quantara/0.2 Coinbase HistoricalProvider",
                },
            )
            try:
                with urlopen(request, timeout=self.timeout_seconds) as response:
                    payload = response.read(_MAX_RESPONSE_BYTES + 1)
                    if len(payload) > _MAX_RESPONSE_BYTES:
                        raise IngestionError(
                            IngestionErrorCategory.STORAGE_ERROR,
                            f"Response exceeded {_MAX_RESPONSE_BYTES} byte limit for {url}",
                        )
                    return bytes(payload)
            except HTTPError as error:
                if error.code == 429:
                    if attempt >= _MAX_RETRIES:
                        raise IngestionError(
                            IngestionErrorCategory.RATE_LIMIT,
                            f"Coinbase rate limit exhausted after {_MAX_RETRIES} retries for {url}",
                            retryable=True,
                        ) from error
                    retry_after = error.headers.get("Retry-After")
                    delay = (
                        float(retry_after)
                        if retry_after and retry_after.isdigit()
                        else 0.25 * (2**attempt)
                    )
                    self.retry_count += 1
                    self._sleep(delay)
                    continue

                if error.code in {500, 502, 503, 504}:
                    if attempt >= _MAX_RETRIES:
                        raise IngestionError(
                            IngestionErrorCategory.TRANSIENT_PROVIDER,
                            f"Coinbase HTTP {error.code} exhausted retries for {url}",
                            retryable=True,
                        ) from error
                    self.retry_count += 1
                    self._sleep(0.25 * (2**attempt))
                    continue

                if error.code in {401, 403}:
                    raise IngestionError(
                        IngestionErrorCategory.AUTHENTICATION,
                        f"Coinbase auth failure HTTP {error.code} for {url}",
                    ) from error

                if error.code == 400:
                    raise IngestionError(
                        IngestionErrorCategory.INVALID_REQUEST,
                        f"Coinbase invalid request HTTP 400 for {url}",
                    ) from error

                raise IngestionError(
                    IngestionErrorCategory.TRANSIENT_PROVIDER,
                    f"Coinbase HTTP {error.code} for {url}",
                ) from error

            except (TimeoutError, URLError) as error:
                if attempt >= _MAX_RETRIES:
                    raise IngestionError(
                        IngestionErrorCategory.TRANSIENT_PROVIDER,
                        f"Coinbase transport error exhausted retries for {url}",
                        retryable=True,
                    ) from error
                self.retry_count += 1
                self._sleep(0.25 * (2**attempt))

        raise IngestionError(
            IngestionErrorCategory.TRANSIENT_PROVIDER,
            f"Coinbase request failed after {_MAX_RETRIES} retries for {url}",
        )


class CoinbaseHistoricalProvider:
    """Historical market-data provider for Coinbase Exchange spot candles.

    Implements the ``HistoricalProvider`` Protocol.
    """

    provider_id = "coinbase.exchange.candles.v1"

    def __init__(
        self,
        *,
        source_id: UUID | None = None,
        transport: HttpTransport | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._source_id = source_id or uuid5(_NAMESPACE, "source:coinbase-exchange")
        self.transport = transport or DefaultCoinbaseHttpTransport()
        self._clock = clock
        self._capabilities = IngestionCapabilities(
            supports_candles=True,
            supports_quotes=False,
            supports_bid_ask=False,
            supported_timeframes=_SUPPORTED_TIMEFRAMES,
            maximum_request_span=timedelta(minutes=_MAX_CANDLES_PER_REQUEST),
            supports_pagination=True,
            maximum_pages=500,
            native_timestamps=True,
            supports_corrections=False,
            historical_start=datetime(2015, 1, 1, tzinfo=UTC),
        )

    @property
    def source_id(self) -> UUID:
        return self._source_id

    @property
    def capabilities(self) -> IngestionCapabilities:
        return self._capabilities

    def fetch_page(
        self,
        request: CandleRequest,
        mapping: InstrumentMapping,
        *,
        page_number: int,
        cursor: str | None,
    ) -> HistoricalPage:
        """Fetch a single bounded page of candles from Coinbase."""
        if request.timeframe not in _GRANULARITY_MAP:
            raise IngestionError(
                IngestionErrorCategory.UNSUPPORTED_CAPABILITY,
                f"Timeframe {request.timeframe} is not supported by Coinbase provider",
            )

        granularity = _GRANULARITY_MAP[request.timeframe]
        symbol = mapping.provider_symbol
        bar_duration = request.timeframe.duration
        max_page_duration = bar_duration * _MAX_CANDLES_PER_REQUEST

        if cursor is not None:
            if not self.cursor_is_safe(cursor):
                raise IngestionError(
                    IngestionErrorCategory.PAGINATION_ERROR,
                    f"Unsafe cursor rejected: {cursor!r}",
                )
            try:
                page_start = datetime.fromisoformat(cursor).astimezone(UTC)
            except ValueError as error:
                raise IngestionError(
                    IngestionErrorCategory.PAGINATION_ERROR,
                    f"Invalid cursor timestamp: {cursor!r}",
                ) from error
        else:
            page_start = request.start_time + (page_number * max_page_duration)

        page_end = min(page_start + max_page_duration, request.end_time)

        if page_start >= request.end_time:
            msg = (
                f"Page start {page_start.isoformat()} "
                f"is beyond request end {request.end_time.isoformat()}"
            )
            raise IngestionError(IngestionErrorCategory.PAGINATION_ERROR, msg)

        start_iso = page_start.isoformat().replace("+00:00", "Z")
        end_iso = page_end.isoformat().replace("+00:00", "Z")

        query = urlencode(
            {
                "start": start_iso,
                "end": end_iso,
                "granularity": granularity,
            }
        )
        url = f"{_BASE_URL}/products/{symbol}/candles?{query}"

        received_at = self._clock()
        payload = self.transport.get(url)

        try:
            parsed = json.loads(payload)
        except json.JSONDecodeError as error:
            raise IngestionError(
                IngestionErrorCategory.PROVIDER_DATA_ERROR,
                f"Coinbase returned non-JSON response for {url}",
            ) from error

        if not isinstance(parsed, list):
            raise IngestionError(
                IngestionErrorCategory.PROVIDER_DATA_ERROR,
                f"Coinbase candle response must be a JSON array, got {type(parsed).__name__}",
            )

        payload_sha256 = hashlib.sha256(payload).hexdigest()
        cursor_out: str | None = end_iso if page_end < request.end_time else None

        raw_page = RawPage(
            source_id=self._source_id,
            request_key=str(request.request_key),
            page_number=page_number,
            received_at=received_at,
            payload_sha256=payload_sha256,
            payload=payload,
            cursor_in=cursor,
            cursor_out=cursor_out,
        )

        return HistoricalPage(
            raw_page=raw_page,
            coverage_start=page_start,
            coverage_end=page_end,
        )

    def cursor_is_safe(self, cursor: str) -> bool:
        """Validate that a cursor is a safe ISO timestamp string."""
        if not cursor or len(cursor) > 64:
            return False
        try:
            parsed = datetime.fromisoformat(cursor)
            return parsed.tzinfo is not None
        except (ValueError, TypeError):
            return False
