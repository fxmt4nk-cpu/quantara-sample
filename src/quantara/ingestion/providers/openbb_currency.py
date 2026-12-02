"""OpenBB Currency HistoricalProvider implementation for Forex pairs (EUR/USD, GBP/USD, USD/JPY)."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from quantara.ingestion.errors import IngestionError, IngestionErrorCategory
from quantara.ingestion.protocols import HistoricalPage, IngestionCapabilities
from quantara.market_data import (
    CandleRequest,
    InstrumentMapping,
    RawPage,
    Timeframe,
)


class OpenBBCurrencyProvider:
    """HistoricalProvider adapter wrapping OpenBB currency/forex data."""

    def __init__(
        self,
        source_id: UUID,
        provider: str = "yfinance",
    ) -> None:
        self._source_id = source_id
        self._provider = provider
        self._capabilities = IngestionCapabilities(
            supports_candles=True,
            supports_quotes=False,
            supports_bid_ask=False,
            supported_timeframes=frozenset([Timeframe.M1, Timeframe.D1]),
            maximum_request_span=timedelta(days=365),
            supports_pagination=False,
            maximum_pages=1,
            native_timestamps=True,
            supports_corrections=False,
        )

    @property
    def provider_id(self) -> str:
        return f"openbb.{self._provider}.forex.v1"

    @property
    def source_id(self) -> UUID:
        return self._source_id

    @property
    def capabilities(self) -> IngestionCapabilities:
        return self._capabilities

    def cursor_is_safe(self, cursor: str) -> bool:
        return True

    def fetch_page(
        self,
        request: CandleRequest,
        mapping: InstrumentMapping,
        *,
        page_number: int,
        cursor: str | None,
    ) -> HistoricalPage:
        if page_number > 0:
            raise IngestionError(
                category=IngestionErrorCategory.UNSUPPORTED_CAPABILITY,
                message="OpenBB currency adapter does not support pagination",
                retryable=False,
            )

        from openbb import obb

        symbol = mapping.provider_symbol
        start_str = request.start_time.strftime("%Y-%m-%d")
        end_str = request.end_time.strftime("%Y-%m-%d")

        try:
            currency: Any = getattr(obb, "currency", None)
            if currency is None:
                raise RuntimeError("OpenBB currency extension not available")
            res = currency.price.historical(
                symbol=symbol,
                start_date=start_str,
                end_date=end_str,
                provider=self._provider,
            )
        except Exception as e:
            raise IngestionError(
                category=IngestionErrorCategory.TRANSIENT_PROVIDER,
                message=f"Failed to fetch Forex data from OpenBB: {e}",
                retryable=True,
            ) from e

        results = getattr(res, "results", []) or []
        records = [r.model_dump() if hasattr(r, "model_dump") else dict(r) for r in results]
        body = json.dumps(records, default=str).encode("utf-8")
        payload_sha256 = hashlib.sha256(body).hexdigest()

        raw_page = RawPage(
            source_id=self.source_id,
            request_key=f"openbb:forex:{symbol}:{start_str}:{end_str}",
            page_number=page_number,
            received_at=datetime.now(tz=UTC),
            payload=body,
            payload_sha256=payload_sha256,
            cursor_in=cursor,
            cursor_out=None,
        )

        return HistoricalPage(
            raw_page=raw_page,
            coverage_start=request.start_time,
            coverage_end=request.end_time,
        )
