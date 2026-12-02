"""Provider-neutral capability and page interfaces."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol, runtime_checkable
from uuid import UUID

from quantara.market_data import CandleRequest, InstrumentMapping, RawPage, Timeframe


@dataclass(frozen=True)
class IngestionCapabilities:
    """Declarative historical capabilities; values are validated before fetch."""

    supports_candles: bool
    supports_quotes: bool
    supports_bid_ask: bool
    supported_timeframes: frozenset[Timeframe]
    maximum_request_span: timedelta
    supports_pagination: bool
    maximum_pages: int
    native_timestamps: bool
    supports_corrections: bool
    historical_start: datetime | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "supported_timeframes",
            frozenset(Timeframe(value) for value in self.supported_timeframes),
        )
        if self.maximum_request_span <= timedelta(0):
            raise ValueError("maximum_request_span must be positive")
        if self.maximum_pages < 1:
            raise ValueError("maximum_pages must be at least one")
        if self.historical_start is not None:
            if self.historical_start.tzinfo is None or self.historical_start.utcoffset() is None:
                raise ValueError("historical_start must be timezone-aware")
            object.__setattr__(self, "historical_start", self.historical_start.astimezone(UTC))
        if self.supports_quotes and not self.supports_bid_ask:
            raise ValueError("quote support in this skeleton requires bid/ask support")


@dataclass(frozen=True)
class MappingResolution:
    """Canonical instrument mapping and its exact effective interval."""

    mapping: InstrumentMapping
    valid_from: datetime
    valid_to: datetime | None

    def __post_init__(self) -> None:
        if self.valid_from.tzinfo is None or self.valid_from.utcoffset() is None:
            raise ValueError("valid_from must be timezone-aware")
        object.__setattr__(self, "valid_from", self.valid_from.astimezone(UTC))
        if self.valid_to is not None:
            if self.valid_to.tzinfo is None or self.valid_to.utcoffset() is None:
                raise ValueError("valid_to must be timezone-aware")
            object.__setattr__(self, "valid_to", self.valid_to.astimezone(UTC))
            if self.valid_to <= self.valid_from:
                raise ValueError("valid_to must be later than valid_from")


@dataclass(frozen=True)
class HistoricalPage:
    """Coverage envelope around the existing raw-page evidence contract.

    The envelope contains only transport-neutral page bounds and terminal state;
    payload interpretation remains outside the ingestion service.
    """

    raw_page: RawPage
    coverage_start: datetime
    coverage_end: datetime

    def __post_init__(self) -> None:
        for name in ("coverage_start", "coverage_end"):
            value = getattr(self, name)
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(f"{name} must be timezone-aware")
            object.__setattr__(self, name, value.astimezone(UTC))
        if self.coverage_end <= self.coverage_start:
            raise ValueError("page coverage must be a non-empty half-open interval")


@runtime_checkable
class HistoricalProvider(Protocol):
    """Historical adapter boundary; implementations own transport and parsing."""

    @property
    def provider_id(self) -> str: ...

    @property
    def source_id(self) -> UUID: ...

    @property
    def capabilities(self) -> IngestionCapabilities: ...

    def fetch_page(
        self,
        request: CandleRequest,
        mapping: InstrumentMapping,
        *,
        page_number: int,
        cursor: str | None,
    ) -> HistoricalPage: ...

    def cursor_is_safe(self, cursor: str) -> bool:
        """Attest that a cursor is safe to persist and replay as opaque text."""
        ...


@dataclass(frozen=True)
class PageProcessingStats:
    """Accounting for one processed page: nothing is dropped silently."""

    payload_rows: int
    accepted: int
    dropped: int
    rejections: tuple[Exception, ...] = ()
