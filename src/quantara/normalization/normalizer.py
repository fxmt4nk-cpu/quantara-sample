"""Exact deterministic transformations from provider records to Phase 3A models."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation, localcontext

from quantara.market_data import NormalizedCandle, QuoteEvent, Timeframe, VolumeUnit
from quantara.normalization.errors import NormalizationError, NormalizationErrorCode
from quantara.normalization.types import (
    CandleTimestampSemantics,
    NormalizationConfig,
    NormalizationContext,
    NormalizationResult,
    NormalizationTrace,
)

_TIMESTAMP_RE = re.compile(
    r"^(?P<whole>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})"
    r"(?:\.(?P<fraction>\d{1,9}))?"
    r"(?P<offset>Z|[+-]\d{2}:\d{2})$"
)
_MIN_INT64 = -(2**63)
_MAX_INT64 = 2**63 - 1
_NANOSECONDS_PER_SECOND = 1_000_000_000
_CANDLE_FIELDS = frozenset(
    {
        "timestamp",
        "timeframe",
        "open",
        "high",
        "low",
        "close",
        "volume",
        "provider_sequence",
        "provider_record_id",
        "provider_timestamp",
    }
)
_QUOTE_FIELDS = frozenset(
    {
        "timestamp",
        "bid",
        "ask",
        "bid_size",
        "ask_size",
        "provider_sequence",
        "provider_record_id",
        "provider_timestamp",
    }
)
_CANDLE_REQUIRED = frozenset({"timestamp", "timeframe", "open", "high", "low", "close"})
_QUOTE_REQUIRED = frozenset({"timestamp", "bid", "ask"})


class DeterministicNormalizer:
    """Normalize one explicit provider mapping/configuration into canonical facts.

    No clock, randomness, I/O, network, database, or environment is consulted.
    """

    def __init__(self, config: NormalizationConfig) -> None:
        self.config = config

    def normalize_candle(
        self,
        record: Mapping[str, object],
        context: NormalizationContext,
    ) -> NormalizationResult:
        try:
            return self._normalize_candle(record, context)
        except NormalizationError as error:
            if error.trace is None:
                error.trace = self._failure_trace(context)
            raise

    def _normalize_candle(
        self,
        record: Mapping[str, object],
        context: NormalizationContext,
    ) -> NormalizationResult:
        self._validate_context(context)
        self._validate_field_map(_CANDLE_FIELDS, _CANDLE_REQUIRED)
        timeframe = self._timeframe(self._required(record, "timeframe"))
        timestamp_value = self._required(record, "timestamp")
        timestamp_ns = self._timestamp_ns(timestamp_value)
        bar_duration_ns = timeframe.seconds * _NANOSECONDS_PER_SECOND
        if self.config.timestamp_semantics is CandleTimestampSemantics.BAR_END:
            bar_start_ns = timestamp_ns - bar_duration_ns
            bar_end_ns = timestamp_ns
        else:
            bar_start_ns = timestamp_ns
            bar_end_ns = timestamp_ns + bar_duration_ns
        self._int64(bar_start_ns, "timestamp")
        self._int64(bar_end_ns, "timestamp")
        self._validate_effective_interval(context, bar_start_ns, bar_end_ns)

        open_value = self._decimal(self._required(record, "open"), "open")
        high_value = self._decimal(self._required(record, "high"), "high")
        low_value = self._decimal(self._required(record, "low"), "low")
        close_value = self._decimal(self._required(record, "close"), "close")
        if (
            high_value < max(open_value, close_value)
            or low_value > min(open_value, close_value)
            or high_value < low_value
        ):
            raise NormalizationError(
                NormalizationErrorCode.INVALID_OHLC,
                "OHLC values violate high/low enclosure constraints",
            )

        volume_field = self.config.field_mapping.provider_field("volume")
        volume_value: Decimal | None = None
        volume_unit: VolumeUnit | None = None
        if volume_field is not None:
            raw_volume = record.get(volume_field)
            if raw_volume is None:
                if self.config.volume_required:
                    raise NormalizationError(
                        NormalizationErrorCode.MISSING_REQUIRED_FIELD,
                        "required volume field is missing",
                        field_name="volume",
                    )
            else:
                if self.config.volume_unit is None:
                    raise NormalizationError(
                        NormalizationErrorCode.UNKNOWN_VOLUME_UNIT,
                        "volume has no explicitly configured canonical unit",
                        field_name="volume",
                    )
                if self.config.volume_unit is not context.specification.volume_unit:
                    raise NormalizationError(
                        NormalizationErrorCode.UNKNOWN_VOLUME_UNIT,
                        "configured volume unit conflicts with the instrument specification",
                        field_name="volume",
                    )
                volume_value = self._decimal(raw_volume, "volume")
                volume_unit = self.config.volume_unit
        elif self.config.volume_required:
            raise NormalizationError(
                NormalizationErrorCode.MISSING_REQUIRED_FIELD,
                "required volume is not mapped",
                field_name="volume",
            )

        provider_timestamp, provider_timestamp_ns = self._provider_timestamp(record, context)
        observation = NormalizedCandle(
            instrument_id=context.instrument.instrument_id,
            specification_id=context.specification.specification_id,
            source_id=context.mapping.source_id,
            mapping_id=context.mapping.mapping_id,
            run_id=context.run_id,
            timeframe=timeframe,
            bar_start_ns=bar_start_ns,
            bar_end_ns=bar_end_ns,
            open=open_value,
            high=high_value,
            low=low_value,
            close=close_value,
            volume=volume_value,
            volume_unit=volume_unit,
            provider_sequence=self._optional_identifier(record, "provider_sequence"),
            provider_record_id=self._optional_identifier(record, "provider_record_id"),
            availability_time=self._aware_time(context.availability_time, "availability_time"),
            ingestion_time=self._aware_time(context.ingestion_time, "ingestion_time"),
            processing_time=(
                self._aware_time(context.processing_time, "processing_time")
                if context.processing_time is not None
                else None
            ),
            normalizer_version=self.config.version,
            schema_version="market.v1",
            raw_checksum=self._raw_checksum(context),
        )
        return NormalizationResult(
            observation=observation,
            trace=self._trace(context, provider_timestamp, provider_timestamp_ns),
        )

    def normalize_candles(
        self,
        records: Iterable[tuple[Mapping[str, object], NormalizationContext]],
    ) -> tuple[NormalizationResult, ...]:
        results = [self.normalize_candle(record, context) for record, context in records]
        return tuple(sorted(results, key=self._result_sort_key))

    def normalize_quotes(
        self,
        records: Iterable[tuple[Mapping[str, object], NormalizationContext]],
    ) -> tuple[NormalizationResult, ...]:
        results = [self.normalize_quote(record, context) for record, context in records]
        return tuple(sorted(results, key=self._result_sort_key))

    @staticmethod
    def _result_sort_key(
        result: NormalizationResult,
    ) -> tuple[str, str, str, str, int, int, str]:
        trace = result.trace
        return (
            result.observation.observation_key,
            str(trace.source_id),
            str(trace.mapping_id),
            trace.raw_checksum or "",
            trace.page_number if trace.page_number is not None else -1,
            trace.provider_timestamp_ns if trace.provider_timestamp_ns is not None else -1,
            trace.request_key or "",
        )

    def normalize_quote(
        self,
        record: Mapping[str, object],
        context: NormalizationContext,
    ) -> NormalizationResult:
        try:
            return self._normalize_quote(record, context)
        except NormalizationError as error:
            if error.trace is None:
                error.trace = self._failure_trace(context)
            raise

    def _normalize_quote(
        self,
        record: Mapping[str, object],
        context: NormalizationContext,
    ) -> NormalizationResult:
        self._validate_context(context)
        self._validate_field_map(_QUOTE_FIELDS, _QUOTE_REQUIRED)
        timestamp_ns = self._timestamp_ns(self._required(record, "timestamp"))
        self._int64(timestamp_ns, "timestamp")
        self._validate_effective_interval(context, timestamp_ns, timestamp_ns + 1)

        bid_size_field = self.config.field_mapping.provider_field("bid_size")
        ask_size_field = self.config.field_mapping.provider_field("ask_size")
        bid_size_raw = record.get(bid_size_field) if bid_size_field is not None else None
        ask_size_raw = record.get(ask_size_field) if ask_size_field is not None else None
        if bid_size_raw is not None or ask_size_raw is not None:
            raise NormalizationError(
                NormalizationErrorCode.INVALID_PROVIDER_MAPPING,
                "the canonical QuoteEvent contract has no quote-size unit field",
                field_name="bid_size/ask_size",
            )

        provider_timestamp, provider_timestamp_ns = self._provider_timestamp(record, context)
        try:
            observation = QuoteEvent(
                instrument_id=context.instrument.instrument_id,
                specification_id=context.specification.specification_id,
                source_id=context.mapping.source_id,
                mapping_id=context.mapping.mapping_id,
                run_id=context.run_id,
                event_time_ns=timestamp_ns,
                bid=self._decimal(self._required(record, "bid"), "bid"),
                ask=self._decimal(self._required(record, "ask"), "ask"),
                availability_time=self._aware_time(context.availability_time, "availability_time"),
                ingestion_time=self._aware_time(context.ingestion_time, "ingestion_time"),
                processing_time=(
                    self._aware_time(context.processing_time, "processing_time")
                    if context.processing_time is not None
                    else None
                ),
                provider_sequence=self._optional_identifier(record, "provider_sequence"),
                provider_record_id=self._optional_identifier(record, "provider_record_id"),
                normalizer_version=self.config.version,
                schema_version="market.v1",
                raw_checksum=self._raw_checksum(context),
            )
        except ValueError as error:
            raise NormalizationError(
                NormalizationErrorCode.INVALID_OBSERVATION,
                "quote fields violate the canonical QuoteEvent contract",
            ) from error
        return NormalizationResult(
            observation=observation,
            trace=self._trace(context, provider_timestamp, provider_timestamp_ns),
        )

    def _validate_context(self, context: NormalizationContext) -> None:
        if context.specification is None:
            raise NormalizationError(
                NormalizationErrorCode.MISSING_INSTRUMENT_SPEC,
                "instrument specification is required",
            )
        if context.instrument.specification_id != context.specification.specification_id:
            raise NormalizationError(
                NormalizationErrorCode.INVALID_INSTRUMENT_SPEC,
                "instrument and specification identities do not match",
            )
        if (
            context.mapping.instrument_id != context.instrument.instrument_id
            or not context.mapping.provider_symbol
        ):
            raise NormalizationError(
                NormalizationErrorCode.INVALID_PROVIDER_MAPPING,
                "provider mapping is incomplete or targets another instrument",
            )
        tick_size = self._decimal(context.specification.tick_size, "tick_size")
        contract_multiplier = self._decimal(
            context.specification.contract_multiplier, "contract_multiplier"
        )
        if tick_size <= 0 or contract_multiplier <= 0:
            raise NormalizationError(
                NormalizationErrorCode.INVALID_INSTRUMENT_SPEC,
                "tick size and contract multiplier must be positive",
            )
        for name, value in (
            ("availability_time", context.availability_time),
            ("ingestion_time", context.ingestion_time),
            ("processing_time", context.processing_time),
        ):
            if value is not None:
                self._aware_time(value, name)
        if context.ingestion_time < context.availability_time:
            raise NormalizationError(
                NormalizationErrorCode.INVALID_OBSERVATION,
                "ingestion_time cannot precede availability_time",
            )
        if context.processing_time is not None and context.processing_time < context.ingestion_time:
            raise NormalizationError(
                NormalizationErrorCode.INVALID_OBSERVATION,
                "processing_time cannot precede ingestion_time",
            )
        if context.raw_page is not None and (
            context.raw_page.source_id != context.mapping.source_id
            or not context.raw_page.request_key
            or context.raw_page.page_number < 0
        ):
            raise NormalizationError(
                NormalizationErrorCode.INVALID_OBSERVATION,
                "raw-page provenance does not match the mapping source",
            )
        self._raw_checksum(context)

    def _validate_field_map(
        self,
        allowed: frozenset[str],
        required: frozenset[str],
    ) -> None:
        unknown = set(self.config.field_mapping.fields) - allowed
        if unknown:
            field = sorted(unknown)[0]
            raise NormalizationError(
                NormalizationErrorCode.UNKNOWN_FIELD_MAPPING,
                f"unsupported canonical field mapping: {field}",
                field_name=field,
            )
        missing = required - set(self.config.field_mapping.fields)
        if missing:
            field = sorted(missing)[0]
            raise NormalizationError(
                NormalizationErrorCode.MISSING_REQUIRED_FIELD,
                f"required canonical field is not mapped: {field}",
                field_name=field,
            )

    def _required(self, record: Mapping[str, object], canonical_field: str) -> object:
        provider_field = self.config.field_mapping.provider_field(canonical_field)
        if provider_field is None:
            raise NormalizationError(
                NormalizationErrorCode.MISSING_REQUIRED_FIELD,
                f"required canonical field is not mapped: {canonical_field}",
                field_name=canonical_field,
            )
        if provider_field not in record or record[provider_field] is None:
            raise NormalizationError(
                NormalizationErrorCode.MISSING_REQUIRED_FIELD,
                f"required provider field is missing: {provider_field}",
                field_name=canonical_field,
            )
        return record[provider_field]

    def _timeframe(self, value: object) -> Timeframe:
        if not isinstance(value, str):
            raise NormalizationError(
                NormalizationErrorCode.INVALID_TIMEFRAME,
                "timeframe must be a canonical string or explicit alias",
                field_name="timeframe",
            )
        aliases = dict(self.config.timeframe_aliases)
        if value in aliases:
            return aliases[value]
        try:
            return Timeframe(value)
        except ValueError as error:
            raise NormalizationError(
                NormalizationErrorCode.INVALID_TIMEFRAME,
                "timeframe is not canonical and has no explicit alias",
                field_name="timeframe",
            ) from error

    def _timestamp_ns(self, value: object) -> int:
        try:
            if isinstance(value, datetime):
                aware = self._aware_time(value, "timestamp")
                return self._datetime_epoch_ns(aware)
            if isinstance(value, bool):
                raise ValueError("boolean is not a timestamp")
            if isinstance(value, int):
                unit = self.config.epoch_timestamp_unit
                if unit is None:
                    raise ValueError("numeric timestamp requires an explicit epoch unit")
                return value * unit.nanoseconds
            if not isinstance(value, str):
                raise ValueError("timestamp must be an aware datetime, ISO-8601 string, or integer")
            match = _TIMESTAMP_RE.fullmatch(value)
            if match is None:
                try:
                    naive = datetime.fromisoformat(value)
                except ValueError as error:
                    raise ValueError(
                        "timestamp is not strict ISO-8601 with an explicit offset"
                    ) from error
                if naive.tzinfo is None or naive.utcoffset() is None:
                    raise AmbiguousLocalTimestamp
                return self._datetime_epoch_ns(naive.astimezone(UTC))
            fraction = (match.group("fraction") or "").ljust(9, "0")
            offset = "+00:00" if match.group("offset") == "Z" else match.group("offset")
            instant = datetime.fromisoformat(f"{match.group('whole')}{offset}").astimezone(UTC)
            return self._datetime_epoch_ns(instant) + (int(fraction) if fraction else 0)
        except NormalizationError:
            raise
        except AmbiguousLocalTimestamp as error:
            raise NormalizationError(
                NormalizationErrorCode.AMBIGUOUS_TIMESTAMP,
                "timestamp has no explicit timezone/offset",
                field_name="timestamp",
            ) from error
        except (OverflowError, OSError, TypeError, ValueError) as error:
            raise NormalizationError(
                NormalizationErrorCode.INVALID_TIMESTAMP,
                "timestamp cannot be represented as a UTC epoch-nanosecond instant",
                field_name="timestamp",
            ) from error

    @staticmethod
    def _datetime_epoch_ns(value: datetime) -> int:
        utc = value.astimezone(UTC)
        delta = utc - datetime(1970, 1, 1, tzinfo=UTC)
        return (
            delta.days * 86_400 + delta.seconds
        ) * _NANOSECONDS_PER_SECOND + delta.microseconds * 1_000

    def _aware_time(self, value: datetime, field_name: str) -> datetime:
        if not isinstance(value, datetime):
            raise NormalizationError(
                NormalizationErrorCode.INVALID_TIMESTAMP,
                f"{field_name} must be a datetime",
                field_name=field_name,
            )
        if value.tzinfo is None or value.utcoffset() is None:
            raise NormalizationError(
                NormalizationErrorCode.AMBIGUOUS_TIMESTAMP,
                f"{field_name} must include an explicit timezone",
                field_name=field_name,
            )
        if value.replace(fold=1 - value.fold).utcoffset() != value.utcoffset():
            round_trip = value.astimezone(UTC).astimezone(value.tzinfo)
            if round_trip.replace(tzinfo=None) != value.replace(tzinfo=None):
                raise NormalizationError(
                    NormalizationErrorCode.INVALID_TIMESTAMP,
                    f"{field_name} falls in a nonexistent local-time interval",
                    field_name=field_name,
                )
            if value.fold == 0:
                raise NormalizationError(
                    NormalizationErrorCode.AMBIGUOUS_TIMESTAMP,
                    f"{field_name} falls in an ambiguous local-time interval",
                    field_name=field_name,
                )
        return value.astimezone(UTC)

    def _decimal(self, value: object, field_name: str) -> Decimal:
        if isinstance(value, (bool, float)):
            raise NormalizationError(
                NormalizationErrorCode.INVALID_DECIMAL,
                f"{field_name} must not use binary floating point",
                field_name=field_name,
            )
        if not isinstance(value, (Decimal, int, str)):
            raise NormalizationError(
                NormalizationErrorCode.INVALID_DECIMAL,
                f"{field_name} must be Decimal, integer, or decimal text",
                field_name=field_name,
            )
        try:
            decimal_value = Decimal(value)
        except (InvalidOperation, TypeError, ValueError) as error:
            raise NormalizationError(
                NormalizationErrorCode.INVALID_DECIMAL,
                f"{field_name} is not valid decimal input",
                field_name=field_name,
            ) from error
        if not decimal_value.is_finite():
            raise NormalizationError(
                NormalizationErrorCode.INVALID_DECIMAL,
                f"{field_name} must be finite",
                field_name=field_name,
            )
        if decimal_value != 0 and decimal_value.adjusted() > 19:
            raise NormalizationError(
                NormalizationErrorCode.UNREPRESENTABLE_DECIMAL,
                f"{field_name} exceeds Decimal(38,18) precision",
                field_name=field_name,
            )
        if decimal_value != 0 and decimal_value.adjusted() < -18:
            raise NormalizationError(
                NormalizationErrorCode.UNREPRESENTABLE_DECIMAL,
                f"{field_name} exceeds Decimal(38,18) scale",
                field_name=field_name,
            )
        if decimal_value == 0:
            return Decimal(0)
        try:
            with localcontext() as context:
                context.prec = max(80, len(decimal_value.as_tuple().digits) + 32)
                represented = decimal_value.quantize(Decimal("1e-18"))
        except InvalidOperation as error:
            raise NormalizationError(
                NormalizationErrorCode.UNREPRESENTABLE_DECIMAL,
                f"{field_name} cannot be represented as Decimal(38,18)",
                field_name=field_name,
            ) from error
        if represented != decimal_value:
            raise NormalizationError(
                NormalizationErrorCode.UNREPRESENTABLE_DECIMAL,
                f"{field_name} would require rounding at scale 18",
                field_name=field_name,
            )
        return decimal_value

    def _validate_effective_interval(
        self,
        context: NormalizationContext,
        start_ns: int,
        end_ns: int,
    ) -> None:
        instrument_start = self._datetime_epoch_ns(context.instrument.effective_start)
        specification_start = self._datetime_epoch_ns(context.specification.effective_start)
        mapping_start = self._datetime_epoch_ns(context.mapping.effective_start)
        if start_ns < max(instrument_start, specification_start, mapping_start):
            raise NormalizationError(
                NormalizationErrorCode.INVALID_OBSERVATION,
                "event interval precedes instrument, specification, or mapping validity",
            )
        for end, field_name in (
            (context.instrument.effective_end, "instrument"),
            (context.specification.effective_end, "specification"),
            (context.mapping.effective_end, "mapping"),
        ):
            if end is not None and end_ns > self._datetime_epoch_ns(end):
                raise NormalizationError(
                    NormalizationErrorCode.INVALID_OBSERVATION,
                    f"event interval exceeds {field_name} validity",
                )

    def _provider_timestamp(
        self,
        record: Mapping[str, object],
        context: NormalizationContext,
    ) -> tuple[datetime | None, int | None]:
        provider_field = self.config.field_mapping.provider_field("provider_timestamp")
        if provider_field is not None and record.get(provider_field) is not None:
            try:
                timestamp_ns = self._timestamp_ns(record[provider_field])
                self._int64(timestamp_ns, "provider_timestamp")
            except NormalizationError as error:
                raise NormalizationError(
                    error.code,
                    "provider timestamp cannot be represented exactly",
                    field_name="provider_timestamp",
                ) from error
            return self._datetime_from_epoch_ns(timestamp_ns), timestamp_ns
        if context.provider_timestamp is not None:
            value = self._aware_time(context.provider_timestamp, "provider_timestamp")
            return value, self._datetime_epoch_ns(value)
        if context.raw_page is not None:
            page_timestamp = context.raw_page.provider_timestamp
            return (
                (page_timestamp, self._datetime_epoch_ns(page_timestamp))
                if page_timestamp is not None
                else (None, None)
            )
        return None, None

    @staticmethod
    def _datetime_from_epoch_ns(value: int) -> datetime:
        try:
            return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=value // 1_000)
        except OverflowError as error:
            raise NormalizationError(
                NormalizationErrorCode.INVALID_TIMESTAMP,
                "provider timestamp is outside the datetime range",
                field_name="provider_timestamp",
            ) from error

    def _raw_checksum(self, context: NormalizationContext) -> str | None:
        page_checksum = context.raw_page.payload_sha256 if context.raw_page is not None else None
        if context.raw_page is not None and (
            hashlib.sha256(context.raw_page.payload).hexdigest() != page_checksum
        ):
            raise NormalizationError(
                NormalizationErrorCode.INVALID_OBSERVATION,
                "raw page payload does not match its declared checksum",
                field_name="raw_checksum",
            )
        if context.raw_checksum is not None and (
            len(context.raw_checksum) != 64
            or any(character not in "0123456789abcdef" for character in context.raw_checksum)
        ):
            raise NormalizationError(
                NormalizationErrorCode.INVALID_OBSERVATION,
                "raw_checksum must be lowercase SHA-256 hex",
                field_name="raw_checksum",
            )
        if page_checksum is not None and context.raw_checksum not in (None, page_checksum):
            raise NormalizationError(
                NormalizationErrorCode.INVALID_OBSERVATION,
                "explicit raw checksum conflicts with the raw page",
                field_name="raw_checksum",
            )
        return context.raw_checksum or page_checksum

    def _trace(
        self,
        context: NormalizationContext,
        provider_timestamp: datetime | None,
        provider_timestamp_ns: int | None,
    ) -> NormalizationTrace:
        return NormalizationTrace(
            source_id=context.mapping.source_id,
            mapping_id=context.mapping.mapping_id,
            instrument_id=context.instrument.instrument_id,
            specification_id=context.specification.specification_id,
            run_id=context.run_id,
            normalization_version=self.config.version,
            configuration_hash=self.config.configuration_hash,
            configuration_version_id=self.config.configuration_version_id,
            raw_checksum=self._raw_checksum(context),
            request_key=context.raw_page.request_key if context.raw_page else None,
            page_number=context.raw_page.page_number if context.raw_page else None,
            provider_timestamp=provider_timestamp,
            provider_timestamp_ns=provider_timestamp_ns,
        )

    def _failure_trace(self, context: NormalizationContext) -> NormalizationTrace:
        timestamp = context.provider_timestamp
        timestamp_ns = None
        if timestamp is None and context.raw_page is not None:
            timestamp = context.raw_page.provider_timestamp
        if (
            timestamp is not None
            and timestamp.tzinfo is not None
            and timestamp.utcoffset() is not None
        ):
            timestamp_ns = self._datetime_epoch_ns(timestamp)
        specification = context.specification
        return NormalizationTrace(
            source_id=context.mapping.source_id,
            mapping_id=context.mapping.mapping_id,
            instrument_id=context.instrument.instrument_id,
            specification_id=(
                specification.specification_id
                if specification is not None
                else context.instrument.specification_id
            ),
            run_id=context.run_id,
            normalization_version=self.config.version,
            configuration_hash=self.config.configuration_hash,
            configuration_version_id=self.config.configuration_version_id,
            raw_checksum=(
                context.raw_checksum
                or (context.raw_page.payload_sha256 if context.raw_page is not None else None)
            ),
            request_key=context.raw_page.request_key if context.raw_page is not None else None,
            page_number=context.raw_page.page_number if context.raw_page is not None else None,
            provider_timestamp=timestamp,
            provider_timestamp_ns=timestamp_ns,
        )

    def _optional_identifier(
        self, record: Mapping[str, object], canonical_field: str
    ) -> str | None:
        provider_field = self.config.field_mapping.provider_field(canonical_field)
        if provider_field is None:
            return None
        value = record.get(provider_field)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise NormalizationError(
                NormalizationErrorCode.INVALID_PROVIDER_MAPPING,
                f"{canonical_field} must be text or an integer",
                field_name=canonical_field,
            )
        return str(value)

    @staticmethod
    def _int64(value: int, field_name: str) -> None:
        if not _MIN_INT64 <= value <= _MAX_INT64:
            raise NormalizationError(
                NormalizationErrorCode.INVALID_TIMESTAMP,
                f"{field_name} is outside signed int64 nanosecond range",
                field_name=field_name,
            )


class AmbiguousLocalTimestamp(ValueError):
    """Internal sentinel for an otherwise parseable timestamp with no offset."""
