"""Kraken historical market-data provider adapter."""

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
from quantara.ingestion.providers.coinbase import TokenBucketRateLimiter
from quantara.market_data import CandleRequest, InstrumentMapping, RawPage, Timeframe

_NAMESPACE = UUID("4f542c1a-ae29-5d07-837b-7a07b6283c9b")
_BASE_URL = "https://api.kraken.com/0/public"
_MAX_RESPONSE_BYTES = 2_000_000
_MAX_CANDLES_PER_REQUEST = 720
_DEFAULT_TIMEOUT_SECONDS = 20.0
_MAX_RETRIES = 3

# Kraken interval parameter in minutes for each supported Timeframe
_INTERVAL_MAP: Mapping[Timeframe, int] = {
    Timeframe.M1: 1,
    Timeframe.M5: 5,
    Timeframe.M15: 15,
    Timeframe.M30: 30,
    Timeframe.H1: 60,
    Timeframe.H4: 240,
    Timeframe.D1: 1440,
}

_SUPPORTED_TIMEFRAMES = frozenset(_INTERVAL_MAP.keys())


class HttpTransport(Protocol):
    """Transport protocol for decoupling network I/O from provider logic."""

    def get(self, url: str) -> bytes: ...


class DefaultKrakenHttpTransport:
    """Standard HTTP transport for Kraken with bounded retries and rate limiting."""

    def __init__(
        self,
        *,
        rate_limiter: TokenBucketRateLimiter | None = None,
        timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.rate_limiter = rate_limiter or TokenBucketRateLimiter(
            rate_per_second=5.0, burst_capacity=10.0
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
                    "User-Agent": "Quantara/0.2 Kraken HistoricalProvider",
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
                            f"Kraken rate limit exhausted after {_MAX_RETRIES} retries for {url}",
                            retryable=True,
                        ) from error
                    retry_after = error.headers.get("Retry-After")
                    delay = (
                        float(retry_after)
                        if retry_after and retry_after.isdigit()
                        else 0.5 * (2**attempt)
                    )
                    self.retry_count += 1
                    self._sleep(delay)
                    continue

                if error.code in {500, 502, 503, 504}:
                    if attempt >= _MAX_RETRIES:
                        raise IngestionError(
                            IngestionErrorCategory.TRANSIENT_PROVIDER,
                            f"Kraken HTTP {error.code} exhausted retries for {url}",
                            retryable=True,
                        ) from error
                    self.retry_count += 1
                    self._sleep(0.5 * (2**attempt))
                    continue

                if error.code in {401, 403}:
                    raise IngestionError(
                        IngestionErrorCategory.AUTHENTICATION,
                        f"Kraken auth failure HTTP {error.code} for {url}",
                    ) from error

                if error.code == 400:
                    raise IngestionError(
                        IngestionErrorCategory.INVALID_REQUEST,
                        f"Kraken invalid request HTTP 400 for {url}",
                    ) from error

                raise IngestionError(
                    IngestionErrorCategory.TRANSIENT_PROVIDER,
                    f"Kraken HTTP {error.code} for {url}",
                ) from error

            except (TimeoutError, URLError) as error:
                if attempt >= _MAX_RETRIES:
                    raise IngestionError(
                        IngestionErrorCategory.TRANSIENT_PROVIDER,
                        f"Kraken transport error exhausted retries for {url}",
                        retryable=True,
                    ) from error
                self.retry_count += 1
                self._sleep(0.5 * (2**attempt))

        raise IngestionError(
            IngestionErrorCategory.TRANSIENT_PROVIDER,
            f"Kraken request failed after {_MAX_RETRIES} retries for {url}",
        )


class KrakenHistoricalProvider:
    """Historical market-data provider for Kraken spot candles.

    Implements the ``HistoricalProvider`` Protocol.
    """

    provider_id = "kraken.spot.candles.v1"

    def __init__(
        self,
        *,
        source_id: UUID | None = None,
        transport: HttpTransport | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._source_id = source_id or uuid5(_NAMESPACE, "source:kraken")
        self.transport = transport or DefaultKrakenHttpTransport()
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
            historical_start=datetime(2013, 10, 1, tzinfo=UTC),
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
        """Fetch a single bounded page of candles from Kraken."""
        if request.timeframe not in _INTERVAL_MAP:
            raise IngestionError(
                IngestionErrorCategory.UNSUPPORTED_CAPABILITY,
                f"Timeframe {request.timeframe} is not supported by Kraken provider",
            )

        interval = _INTERVAL_MAP[request.timeframe]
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

        since_epoch = int(page_start.timestamp())
        query = urlencode(
            {
                "pair": symbol,
                "interval": str(interval),
                "since": str(since_epoch),
            }
        )
        url = f"{_BASE_URL}/OHLC?{query}"

        received_at = self._clock()
        payload = self.transport.get(url)

        try:
            parsed = json.loads(payload)
        except json.JSONDecodeError as error:
            raise IngestionError(
                IngestionErrorCategory.PROVIDER_DATA_ERROR,
                f"Kraken returned non-JSON response for {url}",
            ) from error

        if not isinstance(parsed, dict):
            raise IngestionError(
                IngestionErrorCategory.PROVIDER_DATA_ERROR,
                f"Kraken response must be a JSON object, got {type(parsed).__name__}",
            )

        errors = parsed.get("error", [])
        if errors:
            error_str = ", ".join(str(e) for e in errors)
            if "Rate limit exceeded" in error_str or "EAPI:Rate limit" in error_str:
                raise IngestionError(
                    IngestionErrorCategory.RATE_LIMIT,
                    f"Kraken rate limit API error: {error_str}",
                    retryable=True,
                )
            raise IngestionError(
                IngestionErrorCategory.PROVIDER_DATA_ERROR,
                f"Kraken API error: {error_str}",
            )

        result_data = parsed.get("result")
        if not isinstance(result_data, dict):
            raise IngestionError(
                IngestionErrorCategory.PROVIDER_DATA_ERROR,
                "Kraken response missing 'result' object",
            )

        payload_sha256 = hashlib.sha256(payload).hexdigest()
        end_iso = page_end.isoformat().replace("+00:00", "Z")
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
