from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest

from quantara.market_data import (
    InstrumentMapping,
    InstrumentRef,
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    QuoteEvent,
    RawPage,
    Timeframe,
    VolumeUnit,
)
from quantara.normalization import (
    CandleTimestampSemantics,
    DeterministicNormalizer,
    EpochTimestampUnit,
    NormalizationConfig,
    NormalizationContext,
    NormalizationError,
    NormalizationErrorCode,
    ProviderFieldMapping,
)

SOURCE_ID = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
INSTRUMENT_ID = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
SPECIFICATION_ID = UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc")
MAPPING_ID = UUID("dddddddd-dddd-4ddd-8ddd-dddddddddddd")
RUN_ID = UUID("eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee")
START = datetime(2026, 1, 1, tzinfo=UTC)
INGESTED = START + timedelta(minutes=5)
BASE_CANDLE_FIELDS = {
    "timestamp": "ts",
    "timeframe": "tf",
    "open": "o",
    "high": "h",
    "low": "l",
    "close": "c",
}


def context(
    *,
    raw_page: RawPage | None = None,
    specification_id: UUID = SPECIFICATION_ID,
    volume_unit: VolumeUnit = VolumeUnit.BASE,
) -> NormalizationContext:
    return NormalizationContext(
        instrument=InstrumentRef(
            instrument_id=INSTRUMENT_ID,
            specification_id=specification_id,
            product_type=ProductType.FOREX,
            base="EUR",
            quote="USD",
            effective_start=START - timedelta(days=2),
            effective_end=START + timedelta(days=365),
        ),
        mapping=InstrumentMapping(
            mapping_id=MAPPING_ID,
            instrument_id=INSTRUMENT_ID,
            source_id=SOURCE_ID,
            provider_symbol="EURUSD",
            effective_start=START - timedelta(days=1),
            effective_end=START + timedelta(days=30),
        ),
        specification=InstrumentSpecification(
            specification_id=specification_id,
            product_type=ProductType.FOREX,
            base="EUR",
            quote="USD",
            tick_size="0.00001",
            contract_multiplier="1",
            volume_unit=volume_unit,
            effective_start=START - timedelta(days=1),
            effective_end=START + timedelta(days=30),
        ),
        run_id=RUN_ID,
        availability_time=START + timedelta(minutes=3),
        ingestion_time=INGESTED,
        raw_page=raw_page,
    )


def candle_config(
    *,
    version: str = "normalizer.v1",
    aliases: tuple[tuple[str, Timeframe], ...] = (),
    timestamp_semantics: CandleTimestampSemantics = CandleTimestampSemantics.BAR_START,
    epoch_unit: EpochTimestampUnit | None = None,
    volume_unit: VolumeUnit | None = None,
    volume_required: bool = False,
    extra_fields: dict[str, str] | None = None,
    configuration_version_id: UUID | None = None,
) -> NormalizationConfig:
    fields = dict(BASE_CANDLE_FIELDS)
    if extra_fields:
        fields.update(extra_fields)
    return NormalizationConfig(
        version=version,
        field_mapping=ProviderFieldMapping(fields),
        timeframe_aliases=aliases,
        timestamp_semantics=timestamp_semantics,
        epoch_timestamp_unit=epoch_unit,
        volume_unit=volume_unit,
        volume_required=volume_required,
        configuration_version_id=configuration_version_id,
    )


def candle_record(
    *,
    timestamp: object = "2026-01-01T00:00:00Z",
    timeframe: object = "M1",
    open_value: object = "1.10000",
    high: object = "1.20000",
    low: object = "1.00000",
    close: object = "1.15000",
    extras: dict[str, object] | None = None,
) -> dict[str, object]:
    record: dict[str, object] = {
        "ts": timestamp,
        "tf": timeframe,
        "o": open_value,
        "h": high,
        "l": low,
        "c": close,
    }
    if extras:
        record.update(extras)
    return record


def test_repeated_normalization_is_deterministic_and_preserves_provenance() -> None:
    raw_page = RawPage(
        source_id=SOURCE_ID,
        request_key="request-key",
        page_number=3,
        received_at=START + timedelta(minutes=2),
        payload=b"raw-page",
        provider_timestamp=START + timedelta(minutes=1),
    )
    normalizer = DeterministicNormalizer(candle_config())

    first = normalizer.normalize_candle(candle_record(), context(raw_page=raw_page))
    second = normalizer.normalize_candle(candle_record(), context(raw_page=raw_page))

    assert first == second
    assert isinstance(first.observation, NormalizedCandle)
    assert first.observation.source_id == SOURCE_ID
    assert first.observation.mapping_id == MAPPING_ID
    assert first.observation.instrument_id == INSTRUMENT_ID
    assert first.observation.specification_id == SPECIFICATION_ID
    assert first.observation.run_id == RUN_ID
    assert first.observation.raw_checksum == raw_page.payload_sha256
    assert first.trace.request_key == "request-key"
    assert first.trace.page_number == 3
    assert first.trace.provider_timestamp_ns == 1_767_225_660_000_000_000
    assert first.trace.configuration_hash == candle_config().configuration_hash


def test_timestamp_utc_offset_and_nanoseconds_are_normalized_exactly() -> None:
    normalizer = DeterministicNormalizer(candle_config())
    timestamp = "2026-01-01T01:00:00.123456789+01:00"
    result = normalizer.normalize_candle(
        candle_record(timestamp=timestamp),
        context(),
    )

    assert isinstance(result.observation, NormalizedCandle)
    assert result.observation.bar_start_ns == 1_767_225_600_123_456_789
    assert result.observation.bar_end_ns == 1_767_225_660_123_456_789


@pytest.mark.parametrize(
    ("value", "code"),
    [
        (datetime(2026, 1, 1), NormalizationErrorCode.AMBIGUOUS_TIMESTAMP),
        (
            datetime(2026, 11, 1, 1, 30, tzinfo=ZoneInfo("America/New_York")),
            NormalizationErrorCode.AMBIGUOUS_TIMESTAMP,
        ),
        (
            datetime(2026, 3, 8, 2, 30, tzinfo=ZoneInfo("America/New_York")),
            NormalizationErrorCode.INVALID_TIMESTAMP,
        ),
        ("2026-01-01T00:00:00", NormalizationErrorCode.AMBIGUOUS_TIMESTAMP),
        ("2026-02-30T00:00:00Z", NormalizationErrorCode.INVALID_TIMESTAMP),
        (1_767_225_600, NormalizationErrorCode.INVALID_TIMESTAMP),
    ],
)
def test_timestamp_errors_are_structured(value: object, code: NormalizationErrorCode) -> None:
    normalizer = DeterministicNormalizer(candle_config())

    with pytest.raises(NormalizationError) as error:
        normalizer.normalize_candle(candle_record(timestamp=value), context())

    assert error.value.code is code
    assert error.value.field_name == "timestamp"


def test_integer_epoch_requires_explicit_unit() -> None:
    normalizer = DeterministicNormalizer(candle_config(epoch_unit=EpochTimestampUnit.NANOSECONDS))
    result = normalizer.normalize_candle(
        candle_record(timestamp=1_767_225_600_000_000_000),
        context(),
    )

    assert isinstance(result.observation, NormalizedCandle)
    assert result.observation.bar_start_ns == 1_767_225_600_000_000_000


def test_bar_end_semantics_are_an_explicit_conversion() -> None:
    normalizer = DeterministicNormalizer(
        candle_config(timestamp_semantics=CandleTimestampSemantics.BAR_END)
    )
    result = normalizer.normalize_candle(
        candle_record(timestamp="2026-01-01T00:01:00Z"),
        context(),
    )

    assert isinstance(result.observation, NormalizedCandle)
    assert result.observation.bar_start_ns == 1_767_225_600_000_000_000
    assert result.observation.bar_end_ns == 1_767_225_660_000_000_000


@pytest.mark.parametrize("timeframe", [item.value for item in Timeframe])
def test_all_canonical_timeframes_are_supported(timeframe: str) -> None:
    result = DeterministicNormalizer(candle_config()).normalize_candle(
        candle_record(timeframe=timeframe),
        context(),
    )
    assert isinstance(result.observation, NormalizedCandle)
    assert result.observation.timeframe is Timeframe(timeframe)


def test_explicit_timeframe_alias_and_ambiguous_alias_rejection() -> None:
    normalizer = DeterministicNormalizer(candle_config(aliases=(("1-minute", Timeframe.M1),)))
    result = normalizer.normalize_candle(candle_record(timeframe="1-minute"), context())
    assert isinstance(result.observation, NormalizedCandle)
    assert result.observation.timeframe is Timeframe.M1

    with pytest.raises(NormalizationError) as error:
        DeterministicNormalizer(candle_config()).normalize_candle(
            candle_record(timeframe="1-minute"),
            context(),
        )
    assert error.value.code is NormalizationErrorCode.INVALID_TIMEFRAME


@pytest.mark.parametrize(
    ("value", "code"),
    [
        ("not-a-number", NormalizationErrorCode.INVALID_DECIMAL),
        (1.1, NormalizationErrorCode.INVALID_DECIMAL),
        ("0.0000000000000000001", NormalizationErrorCode.UNREPRESENTABLE_DECIMAL),
        ("100000000000000000000", NormalizationErrorCode.UNREPRESENTABLE_DECIMAL),
    ],
)
def test_decimal_errors_never_silently_round(value: object, code: NormalizationErrorCode) -> None:
    with pytest.raises(NormalizationError) as error:
        DeterministicNormalizer(candle_config()).normalize_candle(
            candle_record(open_value=value, high="100000000000000000000"),
            context(),
        )
    assert error.value.code is code


def test_decimal_38_18_boundary_is_accepted_exactly() -> None:
    maximum = Decimal("99999999999999999999.999999999999999999")
    result = DeterministicNormalizer(candle_config()).normalize_candle(
        candle_record(open_value=maximum, high=maximum, low=maximum, close=maximum),
        context(),
    )
    assert isinstance(result.observation, NormalizedCandle)
    assert result.observation.open == maximum


def test_trailing_zero_precision_and_timezones_are_preserved_logically() -> None:
    offset = timezone(timedelta(hours=4))
    timestamp = datetime(2026, 1, 1, 4, 0, tzinfo=offset)
    result = DeterministicNormalizer(candle_config()).normalize_candle(
        candle_record(
            timestamp=timestamp,
            open_value=Decimal("1.2300000000000000000"),
            high="1.30000",
        ),
        context(),
    )
    assert isinstance(result.observation, NormalizedCandle)
    assert result.observation.open == Decimal("1.2300000000000000000")
    assert result.observation.bar_start_ns == 1_767_225_600_000_000_000


def test_ohlc_relationships_and_missing_required_fields_are_rejected() -> None:
    normalizer = DeterministicNormalizer(candle_config())
    with pytest.raises(NormalizationError) as error:
        normalizer.normalize_candle(candle_record(high="1.05"), context())
    assert error.value.code is NormalizationErrorCode.INVALID_OHLC

    with pytest.raises(NormalizationError) as error:
        normalizer.normalize_candle({"ts": "2026-01-01T00:00:00Z"}, context())
    assert error.value.code is NormalizationErrorCode.MISSING_REQUIRED_FIELD
    assert error.value.trace is not None
    assert error.value.trace.run_id == RUN_ID


def test_invalid_records_retain_raw_page_and_configuration_trace() -> None:
    page = RawPage(
        source_id=SOURCE_ID,
        request_key="failed-request",
        page_number=9,
        received_at=INGESTED,
        payload=b"evidence",
    )
    with pytest.raises(NormalizationError) as error:
        DeterministicNormalizer(candle_config()).normalize_candle(
            candle_record(high="0.5"),
            context(raw_page=page),
        )

    assert error.value.trace is not None
    assert error.value.trace.request_key == "failed-request"
    assert error.value.trace.page_number == 9
    assert error.value.trace.raw_checksum == page.payload_sha256
    assert error.value.trace.configuration_hash == candle_config().configuration_hash


def test_volume_requires_explicit_semantics_and_matches_specification() -> None:
    record = candle_record(extras={"v": "12.5"})
    mapping = dict(BASE_CANDLE_FIELDS, volume="v")
    unknown_unit = DeterministicNormalizer(NormalizationConfig("n1", ProviderFieldMapping(mapping)))
    with pytest.raises(NormalizationError) as error:
        unknown_unit.normalize_candle(record, context())
    assert error.value.code is NormalizationErrorCode.UNKNOWN_VOLUME_UNIT

    known_unit = DeterministicNormalizer(
        NormalizationConfig(
            "n1",
            ProviderFieldMapping(mapping),
            volume_unit=VolumeUnit.BASE,
            volume_required=True,
        )
    )
    result = known_unit.normalize_candle(record, context())
    assert isinstance(result.observation, NormalizedCandle)
    assert result.observation.volume == Decimal("12.5")
    assert result.observation.volume_unit is VolumeUnit.BASE

    with pytest.raises(NormalizationError) as error:
        known_unit.normalize_candle(record, context(volume_unit=VolumeUnit.TICK))
    assert error.value.code is NormalizationErrorCode.UNKNOWN_VOLUME_UNIT


def test_missing_required_volume_is_not_fabricated() -> None:
    config = NormalizationConfig(
        "n1",
        ProviderFieldMapping(dict(BASE_CANDLE_FIELDS, volume="v")),
        volume_unit=VolumeUnit.BASE,
        volume_required=True,
    )
    with pytest.raises(NormalizationError) as error:
        DeterministicNormalizer(config).normalize_candle(candle_record(), context())
    assert error.value.code is NormalizationErrorCode.MISSING_REQUIRED_FIELD


def test_specification_identity_must_match_instrument() -> None:
    normalizer_context = context()
    mismatched_context = replace(
        normalizer_context,
        specification=replace(normalizer_context.specification, specification_id=uuid4()),
    )
    with pytest.raises(NormalizationError) as error:
        DeterministicNormalizer(candle_config()).normalize_candle(
            candle_record(),
            mismatched_context,
        )
    assert error.value.code is NormalizationErrorCode.INVALID_INSTRUMENT_SPEC


def test_quote_normalization_preserves_exact_bid_ask_and_raw_page_lineage() -> None:
    raw_page = RawPage(
        source_id=SOURCE_ID,
        request_key="quote-request",
        page_number=1,
        received_at=INGESTED,
        payload=b"quote",
    )
    config = NormalizationConfig(
        "quote.v1",
        ProviderFieldMapping({"timestamp": "time", "bid": "b", "ask": "a"}),
    )
    result = DeterministicNormalizer(config).normalize_quote(
        {
            "time": "2026-01-01T00:00:00.000000123Z",
            "b": "1.100000000000000001",
            "a": "1.100000000000000002",
            "unmapped": "ignored",
        },
        context(raw_page=raw_page),
    )

    assert isinstance(result.observation, QuoteEvent)
    assert result.observation.event_time_ns == 1_767_225_600_000_000_123
    assert result.observation.bid == Decimal("1.100000000000000001")
    assert result.observation.ask == Decimal("1.100000000000000002")
    assert result.observation.raw_checksum == raw_page.payload_sha256
    assert result.trace.page_number == 1
    assert result.trace.request_key == "quote-request"


def test_quote_sizes_are_rejected_because_contract_has_no_size_units() -> None:
    config = NormalizationConfig(
        "quote.v1",
        ProviderFieldMapping({"timestamp": "time", "bid": "b", "ask": "a", "bid_size": "bs"}),
    )
    with pytest.raises(NormalizationError) as error:
        DeterministicNormalizer(config).normalize_quote(
            {"time": "2026-01-01T00:00:00Z", "b": "1", "a": "2", "bs": "10"},
            context(),
        )
    assert error.value.code is NormalizationErrorCode.INVALID_PROVIDER_MAPPING


def test_quote_normalization_preserves_crossed_bid_ask_for_quality_classification() -> None:
    config = NormalizationConfig(
        "quote.v1",
        ProviderFieldMapping({"timestamp": "time", "bid": "b", "ask": "a"}),
    )
    result = DeterministicNormalizer(config).normalize_quote(
        {"time": "2026-01-01T00:00:00Z", "b": "2", "a": "1"},
        context(),
    )
    assert isinstance(result.observation, QuoteEvent)
    assert result.observation.bid == Decimal("2")
    assert result.observation.ask == Decimal("1")


def test_configuration_identity_covers_behavior_and_is_order_independent() -> None:
    first = NormalizationConfig(
        "n1",
        ProviderFieldMapping(dict(BASE_CANDLE_FIELDS)),
        timeframe_aliases=(("1m", Timeframe.M1),),
    )
    reordered_fields = dict(reversed(tuple(BASE_CANDLE_FIELDS.items())))
    second = NormalizationConfig(
        "n1",
        ProviderFieldMapping(reordered_fields),
        timeframe_aliases=(("1m", Timeframe.M1),),
    )
    changed = NormalizationConfig(
        "n2",
        ProviderFieldMapping(reordered_fields),
        timeframe_aliases=(("1m", Timeframe.M1),),
    )

    assert first.configuration_hash == second.configuration_hash
    assert first.configuration_hash != changed.configuration_hash


def test_batch_normalization_sorts_deterministically_and_preserves_duplicates() -> None:
    normalizer = DeterministicNormalizer(candle_config())
    earlier = candle_record(timestamp="2026-01-01T00:00:00Z")
    later = candle_record(timestamp="2026-01-01T00:01:00Z")
    records = ((later, context()), (earlier, context()), (earlier, context()))

    forward = normalizer.normalize_candles(records)
    reversed_order = normalizer.normalize_candles(reversed(records))

    assert forward == reversed_order
    assert len(forward) == 3
    assert [item.observation.bar_start_ns for item in forward] == sorted(
        item.observation.bar_start_ns for item in forward
    )


def test_normalization_does_not_mutate_raw_record() -> None:
    record = candle_record()
    before = record.copy()
    DeterministicNormalizer(candle_config()).normalize_candle(record, context())
    assert record == before


def test_unknown_canonical_mapping_is_rejected() -> None:
    config = candle_config(extra_fields={"midpoint": "mid"})
    with pytest.raises(NormalizationError) as error:
        DeterministicNormalizer(config).normalize_candle(
            candle_record(extras={"mid": "1.1"}),
            context(),
        )
    assert error.value.code is NormalizationErrorCode.UNKNOWN_FIELD_MAPPING
