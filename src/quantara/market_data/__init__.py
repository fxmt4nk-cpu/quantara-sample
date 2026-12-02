"""Provider-neutral canonical market-data contracts for QUANTARA Phase 3A."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from uuid import UUID, uuid4

__all__ = [
    "ProductType",
    "Timeframe",
    "VolumeUnit",
    "InstrumentRef",
    "InstrumentMapping",
    "InstrumentSpecification",
    "CandleRequest",
    "RawPage",
    "NormalizedCandle",
    "QuoteEvent",
    "Spread",
    "MarketUniverse",
    "InstrumentIdentity",
]


def _as_decimal(value: Decimal | int | str, *, field_name: str) -> Decimal:
    try:
        decimal_value = Decimal(value)
    except (InvalidOperation, TypeError, ValueError) as exc:  # pragma: no cover - defensive
        raise ValueError(f"{field_name} must be a Decimal-compatible value") from exc
    if not decimal_value.is_finite():
        raise ValueError(f"{field_name} must be finite")
    return decimal_value


def _ensure_utc(value: datetime, field_name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(UTC)


def _sha256_hex(payload: str) -> str:
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class ProductType(StrEnum):
    """Canonical economic product category for an instrument."""

    FOREX = "forex"
    CRYPTO = "crypto"
    FUTURE = "future"
    INDEX = "index"
    UNKNOWN = "unknown"


class Timeframe(StrEnum):
    """Provider-neutral market-data bar intervals for Phase 3A."""

    M1 = "M1"
    M5 = "M5"
    M15 = "M15"
    M30 = "M30"
    H1 = "H1"
    H4 = "H4"
    D1 = "D1"

    @property
    def duration(self) -> timedelta:
        return {
            Timeframe.M1: timedelta(minutes=1),
            Timeframe.M5: timedelta(minutes=5),
            Timeframe.M15: timedelta(minutes=15),
            Timeframe.M30: timedelta(minutes=30),
            Timeframe.H1: timedelta(hours=1),
            Timeframe.H4: timedelta(hours=4),
            Timeframe.D1: timedelta(days=1),
        }[self]

    @property
    def seconds(self) -> int:
        return int(self.duration.total_seconds())


class VolumeUnit(StrEnum):
    """Canonical volume semantics; incompatible units are never merged."""

    TICK = "tick"
    BASE = "base"
    QUOTE = "quote"
    CONTRACT = "contract"
    PROVIDER_DEFINED = "provider_defined"


@dataclass(frozen=True)
class InstrumentRef:
    """Canonical instrument identity used across historical contracts."""

    instrument_id: UUID = field(default_factory=uuid4)
    specification_id: UUID = field(default_factory=uuid4)
    product_type: ProductType = ProductType.FOREX
    base: str = "EUR"
    quote: str = "USD"
    venue: str = "otc"
    canonical_symbol: str | None = None
    effective_start: datetime = field(default_factory=lambda: datetime.now(UTC))
    effective_end: datetime | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "base", str(self.base).upper())
        object.__setattr__(self, "quote", str(self.quote).upper())
        object.__setattr__(self, "venue", str(self.venue).strip())
        object.__setattr__(
            self,
            "effective_start",
            _ensure_utc(self.effective_start, "effective_start"),
        )
        if self.effective_end is not None:
            object.__setattr__(
                self, "effective_end", _ensure_utc(self.effective_end, "effective_end")
            )
        if not self.base or not self.quote:
            raise ValueError("base and quote must be non-empty")
        if self.effective_end is not None and self.effective_end <= self.effective_start:
            raise ValueError("effective_end must be after effective_start")
        if self.canonical_symbol is None:
            object.__setattr__(self, "canonical_symbol", f"{self.base}/{self.quote}")
        else:
            object.__setattr__(self, "canonical_symbol", str(self.canonical_symbol).strip())


@dataclass(frozen=True)
class InstrumentSpecification:
    """Product-level rules for ticks, contract multipliers, and volume semantics."""

    specification_id: UUID = field(default_factory=uuid4)
    product_type: ProductType = ProductType.FOREX
    base: str = "EUR"
    quote: str = "USD"
    venue: str = "otc"
    tick_size: Decimal | int | str = "0.00001"
    contract_multiplier: Decimal | int | str = 1
    volume_unit: VolumeUnit = VolumeUnit.BASE
    calendar_version: str = "phase3-default"
    effective_start: datetime = field(default_factory=lambda: datetime.now(UTC))
    effective_end: datetime | None = None
    commission_per_lot: Decimal | int | str = Decimal("0.0")
    commission_type: str = "PER_LOT"

    def __post_init__(self) -> None:
        object.__setattr__(self, "base", str(self.base).upper())
        object.__setattr__(self, "quote", str(self.quote).upper())
        object.__setattr__(self, "volume_unit", VolumeUnit(self.volume_unit))
        tick_size = _as_decimal(self.tick_size, field_name="tick_size")
        object.__setattr__(self, "tick_size", tick_size)
        object.__setattr__(
            self,
            "contract_multiplier",
            _as_decimal(self.contract_multiplier, field_name="contract_multiplier"),
        )
        object.__setattr__(
            self,
            "commission_per_lot",
            _as_decimal(self.commission_per_lot, field_name="commission_per_lot"),
        )
        object.__setattr__(self, "commission_type", str(self.commission_type).upper())
        object.__setattr__(
            self,
            "effective_start",
            _ensure_utc(self.effective_start, "effective_start"),
        )
        if self.effective_end is not None:
            object.__setattr__(
                self, "effective_end", _ensure_utc(self.effective_end, "effective_end")
            )
        if tick_size <= 0:
            raise ValueError("tick_size must be positive")
        if self.effective_end is not None and self.effective_end <= self.effective_start:
            raise ValueError("effective_end must be after effective_start")


@dataclass(frozen=True)
class InstrumentMapping:
    """Effective-dated provider alias mapping.

    Provider symbols never become canonical identities.
    """

    mapping_id: UUID = field(default_factory=uuid4)
    instrument_id: UUID = field(default_factory=uuid4)
    source_id: UUID = field(default_factory=uuid4)
    provider_symbol: str = ""
    effective_start: datetime = field(default_factory=lambda: datetime.now(UTC))
    effective_end: datetime | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "provider_symbol", str(self.provider_symbol).strip())
        object.__setattr__(
            self,
            "effective_start",
            _ensure_utc(self.effective_start, "effective_start"),
        )
        if self.effective_end is not None:
            object.__setattr__(
                self, "effective_end", _ensure_utc(self.effective_end, "effective_end")
            )
        if not self.provider_symbol:
            raise ValueError("provider_symbol must be non-empty")
        if self.effective_end is not None and self.effective_end <= self.effective_start:
            raise ValueError("effective_end must be after effective_start")


@dataclass(frozen=True)
class CandleRequest:
    """Historical candle request scoped to a canonical instrument and timeframe."""

    instrument: InstrumentRef
    timeframe: Timeframe = Timeframe.M1
    start_time: datetime = field(default_factory=lambda: datetime.now(UTC))
    end_time: datetime = field(default_factory=lambda: datetime.now(UTC))
    request_key: str | None = None
    cursor: str | None = None
    provider_options: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "start_time", _ensure_utc(self.start_time, "start_time"))
        object.__setattr__(self, "end_time", _ensure_utc(self.end_time, "end_time"))
        if self.end_time <= self.start_time:
            raise ValueError("end_time must be after start_time")
        object.__setattr__(self, "timeframe", Timeframe(self.timeframe))
        normalized = self._build_request_key()
        if self.request_key is None:
            object.__setattr__(self, "request_key", normalized)
        else:
            object.__setattr__(self, "request_key", str(self.request_key))
        object.__setattr__(self, "provider_options", dict(self.provider_options))

    def _build_request_key(self) -> str:
        payload = {
            "instrument": {
                "instrument_id": str(self.instrument.instrument_id),
                "specification_id": str(self.instrument.specification_id),
                "product_type": self.instrument.product_type.value,
                "base": self.instrument.base,
                "quote": self.instrument.quote,
                "venue": self.instrument.venue,
            },
            "timeframe": self.timeframe.value,
            "start_time": self.start_time.isoformat(),
            "end_time": self.end_time.isoformat(),
            "cursor": self.cursor,
            "provider_options": dict(sorted(self.provider_options.items())),
        }
        return _sha256_hex(json.dumps(payload, sort_keys=True, separators=(",", ":")))


@dataclass(frozen=True)
class RawPage:
    """Raw provider payload retained only when license and retention permit it."""

    source_id: UUID
    request_key: str
    page_number: int
    received_at: datetime
    payload: bytes
    payload_sha256: str | None = None
    provider_timestamp: datetime | None = None
    cursor_in: str | None = None
    cursor_out: str | None = None
    object_uri: str | None = None
    retention_policy: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "received_at", _ensure_utc(self.received_at, "received_at"))
        if self.provider_timestamp is not None:
            object.__setattr__(
                self,
                "provider_timestamp",
                _ensure_utc(self.provider_timestamp, "provider_timestamp"),
            )
        if self.page_number < 0:
            raise ValueError("page_number must be non-negative")
        if not self.payload:
            raise ValueError("payload must not be empty")
        digest = self.payload_sha256 or hashlib.sha256(self.payload).hexdigest()
        object.__setattr__(self, "payload_sha256", digest)
        if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
            raise ValueError("payload_sha256 must be a lowercase SHA-256 hex digest")


@dataclass(frozen=True)
class NormalizedCandle:
    """Canonical OHLCV candle record normalized from provider data."""

    instrument_id: UUID
    specification_id: UUID
    source_id: UUID
    mapping_id: UUID
    run_id: UUID
    timeframe: Timeframe
    bar_start_ns: int
    bar_end_ns: int
    open: Decimal | int | str
    high: Decimal | int | str
    low: Decimal | int | str
    close: Decimal | int | str
    volume: Decimal | int | str | None = None
    volume_unit: VolumeUnit | None = None
    provider_sequence: str | None = None
    provider_record_id: str | None = None
    availability_time: datetime = field(default_factory=lambda: datetime.now(UTC))
    ingestion_time: datetime = field(default_factory=lambda: datetime.now(UTC))
    processing_time: datetime | None = None
    normalizer_version: str = "v1"
    schema_version: str = "market.v1"
    raw_checksum: str | None = None
    revision_key: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "timeframe", Timeframe(self.timeframe))
        object.__setattr__(self, "open", _as_decimal(self.open, field_name="open"))
        object.__setattr__(self, "high", _as_decimal(self.high, field_name="high"))
        object.__setattr__(self, "low", _as_decimal(self.low, field_name="low"))
        object.__setattr__(self, "close", _as_decimal(self.close, field_name="close"))
        if self.volume is not None:
            object.__setattr__(self, "volume", _as_decimal(self.volume, field_name="volume"))
        if self.volume_unit is not None:
            object.__setattr__(self, "volume_unit", VolumeUnit(self.volume_unit))
        if self.bar_end_ns <= self.bar_start_ns:
            raise ValueError("bar_end_ns must be greater than bar_start_ns")
        object.__setattr__(
            self, "availability_time", _ensure_utc(self.availability_time, "availability_time")
        )
        object.__setattr__(
            self, "ingestion_time", _ensure_utc(self.ingestion_time, "ingestion_time")
        )
        if self.processing_time is not None:
            object.__setattr__(
                self, "processing_time", _ensure_utc(self.processing_time, "processing_time")
            )
        if self.processing_time is not None and self.processing_time < self.ingestion_time:
            raise ValueError("processing_time cannot precede ingestion_time")
        if self.raw_checksum is not None and (
            len(self.raw_checksum) != 64
            or any(ch not in "0123456789abcdef" for ch in self.raw_checksum)
        ):
            raise ValueError("raw_checksum must be a lowercase SHA-256 hex digest")

    @property
    def observation_key(self) -> str:
        payload = {
            "instrument_id": str(self.instrument_id),
            "specification_id": str(self.specification_id),
            "source_id": str(self.source_id),
            "mapping_id": str(self.mapping_id),
            "run_id": str(self.run_id),
            "timeframe": self.timeframe.value,
            "bar_start_ns": self.bar_start_ns,
            "bar_end_ns": self.bar_end_ns,
            "open": str(self.open),
            "high": str(self.high),
            "low": str(self.low),
            "close": str(self.close),
            "volume": str(self.volume) if self.volume is not None else None,
            "volume_unit": self.volume_unit.value if self.volume_unit is not None else None,
        }
        return _sha256_hex(json.dumps(payload, sort_keys=True, separators=(",", ":")))


@dataclass(frozen=True)
class QuoteEvent:
    """Canonical bid/ask quote snapshot normalized to provider-neutral units."""

    instrument_id: UUID
    specification_id: UUID
    source_id: UUID
    mapping_id: UUID
    run_id: UUID
    event_time_ns: int
    bid: Decimal | int | str
    ask: Decimal | int | str
    bid_size: Decimal | int | str | None = None
    ask_size: Decimal | int | str | None = None
    availability_time: datetime = field(default_factory=lambda: datetime.now(UTC))
    ingestion_time: datetime = field(default_factory=lambda: datetime.now(UTC))
    processing_time: datetime | None = None
    provider_sequence: str | None = None
    provider_record_id: str | None = None
    normalizer_version: str = "v1"
    schema_version: str = "market.v1"
    raw_checksum: str | None = None
    revision_key: str | None = None

    def __post_init__(self) -> None:
        bid_value = _as_decimal(self.bid, field_name="bid")
        ask_value = _as_decimal(self.ask, field_name="ask")
        object.__setattr__(self, "bid", bid_value)
        object.__setattr__(self, "ask", ask_value)
        if self.bid_size is not None:
            object.__setattr__(self, "bid_size", _as_decimal(self.bid_size, field_name="bid_size"))
        if self.ask_size is not None:
            object.__setattr__(self, "ask_size", _as_decimal(self.ask_size, field_name="ask_size"))
        if (self.bid_size is None) != (self.ask_size is None):
            raise ValueError("bid_size and ask_size must be provided together")
        object.__setattr__(
            self, "availability_time", _ensure_utc(self.availability_time, "availability_time")
        )
        object.__setattr__(
            self, "ingestion_time", _ensure_utc(self.ingestion_time, "ingestion_time")
        )
        if self.processing_time is not None:
            object.__setattr__(
                self, "processing_time", _ensure_utc(self.processing_time, "processing_time")
            )
        if self.processing_time is not None and self.processing_time < self.ingestion_time:
            raise ValueError("processing_time cannot precede ingestion_time")
        if self.raw_checksum is not None and (
            len(self.raw_checksum) != 64
            or any(ch not in "0123456789abcdef" for ch in self.raw_checksum)
        ):
            raise ValueError("raw_checksum must be a lowercase SHA-256 hex digest")

    @property
    def observation_key(self) -> str:
        payload = {
            "instrument_id": str(self.instrument_id),
            "specification_id": str(self.specification_id),
            "source_id": str(self.source_id),
            "mapping_id": str(self.mapping_id),
            "run_id": str(self.run_id),
            "event_time_ns": self.event_time_ns,
            "bid": str(self.bid),
            "ask": str(self.ask),
            "bid_size": str(self.bid_size) if self.bid_size is not None else None,
            "ask_size": str(self.ask_size) if self.ask_size is not None else None,
        }
        return _sha256_hex(json.dumps(payload, sort_keys=True, separators=(",", ":")))


@dataclass(frozen=True)
class Spread:
    """Derived quote spread using the original bid/ask facts and price units."""

    instrument_id: UUID
    event_time_ns: int
    bid: Decimal | int | str
    ask: Decimal | int | str
    spread_price: Decimal | None = None
    spread_ticks: Decimal | None = None

    def __post_init__(self) -> None:
        bid_value = _as_decimal(self.bid, field_name="bid")
        ask_value = _as_decimal(self.ask, field_name="ask")
        object.__setattr__(self, "bid", bid_value)
        object.__setattr__(self, "ask", ask_value)
        if ask_value < bid_value:
            raise ValueError("ask must be greater than or equal to bid")
        if self.spread_price is None:
            object.__setattr__(self, "spread_price", ask_value - bid_value)
        else:
            object.__setattr__(
                self, "spread_price", _as_decimal(self.spread_price, field_name="spread_price")
            )
        if self.spread_ticks is not None:
            object.__setattr__(
                self, "spread_ticks", _as_decimal(self.spread_ticks, field_name="spread_ticks")
            )


@dataclass(frozen=True)
class MarketUniverse:
    """Exact Phase 3A universe definition: major Forex pairs, BTC, and ETH."""

    name: str = "Quantara Phase 3A"
    base_pairs: tuple[str, ...] = (
        "EUR/USD",
        "GBP/USD",
        "USD/JPY",
        "USD/CHF",
        "AUD/USD",
        "NZD/USD",
        "USD/CAD",
    )
    crypto_pairs: tuple[str, ...] = ("BTC/USD", "ETH/USD")

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", str(self.name).strip() or "Quantara Phase 3A")
        if not self.base_pairs:
            raise ValueError("base_pairs must not be empty")
        if not self.crypto_pairs:
            raise ValueError("crypto_pairs must not be empty")


InstrumentIdentity = InstrumentRef
