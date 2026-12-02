from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest

from quantara.market_data import (
    InstrumentMapping,
    InstrumentRef,
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    QuoteEvent,
    Timeframe,
    VolumeUnit,
)
from quantara.quality import (
    CoverageStatus,
    ExpectedInterval,
    QualityPage,
    QualityPolicy,
    QualitySeverity,
    evaluate_quality,
)

RUN_ID = UUID("eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee")
SOURCE_ID = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
INSTRUMENT_ID = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
SPECIFICATION_ID = UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc")
MAPPING_ID = UUID("dddddddd-dddd-4ddd-8ddd-dddddddddddd")
START = datetime(2026, 1, 1, tzinfo=UTC)
START_NS = 1_767_225_600_000_000_000
MINUTE_NS = 60_000_000_000
INSTRUMENT = InstrumentRef(
    instrument_id=INSTRUMENT_ID,
    specification_id=SPECIFICATION_ID,
    product_type=ProductType.FOREX,
    base="EUR",
    quote="USD",
    effective_start=START - timedelta(days=1),
    effective_end=START + timedelta(days=10),
)
MAPPING = InstrumentMapping(
    mapping_id=MAPPING_ID,
    instrument_id=INSTRUMENT_ID,
    source_id=SOURCE_ID,
    provider_symbol="EURUSD",
    effective_start=START - timedelta(days=1),
    effective_end=START + timedelta(days=10),
)
SPECIFICATION = InstrumentSpecification(
    specification_id=SPECIFICATION_ID,
    product_type=ProductType.FOREX,
    base="EUR",
    quote="USD",
    volume_unit=VolumeUnit.BASE,
    effective_start=START - timedelta(days=1),
    effective_end=START + timedelta(days=10),
)


def candle(
    *,
    start_ns: int = START_NS,
    open_value: str = "1.10",
    high: str = "1.20",
    low: str = "1.00",
    close: str = "1.15",
    volume: str | None = "10",
    volume_unit: VolumeUnit | None = VolumeUnit.BASE,
    run_id: UUID = RUN_ID,
    timeframe: Timeframe = Timeframe.M1,
) -> NormalizedCandle:
    return NormalizedCandle(
        instrument_id=INSTRUMENT_ID,
        specification_id=SPECIFICATION_ID,
        source_id=SOURCE_ID,
        mapping_id=MAPPING_ID,
        run_id=run_id,
        timeframe=timeframe,
        bar_start_ns=start_ns,
        bar_end_ns=start_ns + timeframe.seconds * 1_000_000_000,
        open=Decimal(open_value),
        high=Decimal(high),
        low=Decimal(low),
        close=Decimal(close),
        volume=Decimal(volume) if volume is not None else None,
        volume_unit=volume_unit,
        availability_time=START + timedelta(minutes=2),
        ingestion_time=START + timedelta(minutes=3),
        normalizer_version="normalizer.v1",
        schema_version="market.v1",
        raw_checksum="a" * 64,
    )


def quote(*, bid: str = "1.10", ask: str = "1.11", time_ns: int = START_NS) -> QuoteEvent:
    return QuoteEvent(
        instrument_id=INSTRUMENT_ID,
        specification_id=SPECIFICATION_ID,
        source_id=SOURCE_ID,
        mapping_id=MAPPING_ID,
        run_id=RUN_ID,
        event_time_ns=time_ns,
        bid=Decimal(bid),
        ask=Decimal(ask),
        availability_time=START + timedelta(minutes=2),
        ingestion_time=START + timedelta(minutes=3),
        normalizer_version="normalizer.v1",
        schema_version="market.v1",
    )


def evaluate(
    *records: NormalizedCandle | QuoteEvent,
    **options: object,
):
    return evaluate_quality(
        records,
        run_id=RUN_ID,
        instruments=(INSTRUMENT,),
        mappings=(MAPPING,),
        specifications=(SPECIFICATION,),
        **options,
    )


def check(report, name: str):
    return next(result for result in report.results if result.check_name == name)


def test_valid_candle_is_accepted() -> None:
    report = evaluate(candle())

    assert report.severity is QualitySeverity.ACCEPT
    assert report.accepted_observations == (candle(),)
    assert report.rejected_observation_keys == ()
    assert check(report, "schema_required_fields").check_version == "1"


def test_malformed_record_is_rejected() -> None:
    malformed = candle()
    object.__setattr__(malformed, "open", None)

    report = evaluate(malformed)

    assert report.severity is QualitySeverity.REJECT
    assert "open" in check(report, "schema_required_fields").details["issues"][0]["fields"]
    assert report.accepted_observations == ()


def test_unrecognized_record_type_is_rejected() -> None:
    report = evaluate_quality(
        (object(),),  # type: ignore[arg-type]
        run_id=RUN_ID,
    )

    assert report.severity is QualitySeverity.REJECT
    assert report.rejected_observation_keys == ("invalid-record:0",)


def test_invalid_ohlc_is_rejected() -> None:
    report = evaluate(candle(open_value="1.30", high="1.20"))

    assert check(report, "ohlc_relationships").severity is QualitySeverity.REJECT


def test_invalid_timestamp_is_rejected() -> None:
    invalid = candle()
    object.__setattr__(invalid, "bar_end_ns", invalid.bar_start_ns)

    report = evaluate(invalid)

    assert check(report, "timestamp_interval_validation").severity is QualitySeverity.REJECT


def test_non_utc_or_misordered_provenance_timestamp_is_rejected() -> None:
    invalid = candle()
    object.__setattr__(invalid, "availability_time", START.replace(tzinfo=None))

    report = evaluate(invalid)

    result = check(report, "timestamp_interval_validation")
    assert result.severity is QualitySeverity.REJECT
    assert "availability_time_timezone" in result.details["issues"][0]["fields"]


def test_missing_mapping_and_specification_are_rejected() -> None:
    missing_mapping = evaluate_quality(
        (candle(),),
        run_id=RUN_ID,
        instruments=(INSTRUMENT,),
        specifications=(SPECIFICATION,),
    )
    missing_specification = evaluate_quality(
        (candle(),),
        run_id=RUN_ID,
        instruments=(INSTRUMENT,),
        mappings=(MAPPING,),
    )

    assert (
        check(missing_mapping, "instrument_mapping_specification_resolution").severity
        is QualitySeverity.REJECT
    )
    assert (
        check(missing_specification, "instrument_mapping_specification_resolution").severity
        is QualitySeverity.REJECT
    )


def test_ambiguous_effective_mapping_is_rejected() -> None:
    second_mapping = replace(MAPPING, mapping_id=UUID("ffffffff-ffff-4fff-8fff-ffffffffffff"))
    report = evaluate_quality(
        (candle(),),
        run_id=RUN_ID,
        instruments=(INSTRUMENT,),
        mappings=(MAPPING, second_mapping),
        specifications=(SPECIFICATION,),
    )

    details = check(report, "instrument_mapping_specification_resolution").details
    assert (
        check(report, "instrument_mapping_specification_resolution").severity
        is QualitySeverity.REJECT
    )
    assert "ambiguous_effective_mapping" in details["issues"][0]["reasons"]


def test_expired_specification_and_invalid_specification_are_rejected() -> None:
    expired = replace(SPECIFICATION, effective_end=START)
    expired_report = evaluate_quality(
        (candle(),),
        run_id=RUN_ID,
        instruments=(INSTRUMENT,),
        mappings=(MAPPING,),
        specifications=(expired,),
    )
    invalid = replace(SPECIFICATION)
    object.__setattr__(invalid, "tick_size", Decimal("-1"))
    invalid_report = evaluate_quality(
        (candle(),),
        run_id=RUN_ID,
        instruments=(INSTRUMENT,),
        mappings=(MAPPING,),
        specifications=(invalid,),
    )

    for report in (expired_report, invalid_report):
        result = check(report, "instrument_mapping_specification_resolution")
        assert result.severity is QualitySeverity.REJECT


@pytest.mark.parametrize(
    ("value", "unit", "expected_field"),
    [
        ("-1", VolumeUnit.BASE, "negative_price"),
        ("-1", VolumeUnit.BASE, "negative_volume"),
    ],
)
def test_negative_price_or_volume_is_rejected(
    value: str,
    unit: VolumeUnit,
    expected_field: str,
) -> None:
    record = (
        candle(open_value=value)
        if expected_field == "negative_price"
        else candle(volume=value, volume_unit=unit)
    )
    report = evaluate(record)

    result = check(report, "price_quantity_volume_validation")
    assert result.severity is QualitySeverity.REJECT
    assert expected_field in result.details["issues"][0]["fields"]


def test_volume_requires_an_explicit_matching_unit_when_present() -> None:
    missing_unit = candle(volume_unit=None)
    mismatch = candle(volume_unit=VolumeUnit.TICK)

    missing_report = evaluate(missing_unit)
    mismatch_report = evaluate(mismatch)

    assert check(missing_report, "schema_required_fields").severity is QualitySeverity.REJECT
    mismatch_result = check(mismatch_report, "price_quantity_volume_validation")
    assert mismatch_result.severity is QualitySeverity.REJECT
    assert "volume_unit_mismatch" in mismatch_result.details["issues"][0]["fields"]


def test_decimal_outside_decimal_38_18_is_rejected() -> None:
    unrepresentable = candle()
    object.__setattr__(unrepresentable, "close", Decimal("1.0000000000000000001"))

    report = evaluate(unrepresentable)

    assert check(report, "schema_required_fields").severity is QualitySeverity.REJECT


def test_identical_duplicate_is_accepted_once_as_noop() -> None:
    record = candle()
    report = evaluate(record, record)

    assert check(report, "natural_observation_duplicates").severity is QualitySeverity.ACCEPT
    assert check(report, "natural_observation_duplicates").affected_count == 1
    assert report.duplicate_noop_count == 1
    assert len(report.accepted_observations) == 1


def test_conflicting_duplicate_is_rejected_without_revision_evidence() -> None:
    first = candle()
    second = candle(close="1.16")

    report = evaluate(first, second)

    assert check(report, "natural_observation_duplicates").severity is QualitySeverity.REJECT
    assert report.accepted_observations == ()


def test_conflicting_duplicate_with_distinct_revision_evidence_is_retained() -> None:
    first = replace(candle(), revision_key="revision-1")
    second = replace(candle(close="1.16"), revision_key="revision-2")

    report = evaluate(first, second)

    assert check(report, "natural_observation_duplicates").severity is QualitySeverity.ACCEPT
    assert len(report.accepted_observations) == 2


def test_out_of_order_records_warn_and_return_deterministic_sort() -> None:
    later = candle(start_ns=START_NS + MINUTE_NS)
    earlier = candle(start_ns=START_NS)

    report = evaluate(later, earlier)

    assert check(report, "provider_ordering").severity is QualitySeverity.WARNING
    assert [
        item.bar_start_ns
        for item in report.accepted_observations
        if isinstance(item, NormalizedCandle)
    ] == [
        START_NS,
        START_NS + MINUTE_NS,
    ]


def test_input_order_is_checked_per_instrument_timeframe_stream() -> None:
    five_minute = candle(
        start_ns=START_NS + 5 * MINUTE_NS,
        timeframe=Timeframe.M5,
    )
    one_minute = candle(start_ns=START_NS)

    report = evaluate(five_minute, one_minute)

    assert check(report, "provider_ordering").severity is QualitySeverity.ACCEPT


def test_overlapping_pages_are_detectable() -> None:
    report = evaluate(
        candle(),
        pages=(
            QualityPage("request", 0, START_NS, START_NS + 2 * MINUTE_NS),
            QualityPage("request", 1, START_NS + MINUTE_NS, START_NS + 3 * MINUTE_NS),
        ),
    )

    result = check(report, "overlapping_provider_pages")
    assert result.severity is QualitySeverity.WARNING
    assert result.affected_count == 2


def test_missing_expected_interval_is_warning_and_partial_coverage() -> None:
    report = evaluate(
        candle(),
        expected_intervals=(
            ExpectedInterval(START_NS, START_NS + MINUTE_NS),
            ExpectedInterval(START_NS + MINUTE_NS, START_NS + 2 * MINUTE_NS),
        ),
    )

    result = check(report, "expected_interval_coverage")
    assert result.severity is QualitySeverity.WARNING
    assert report.coverage_status is CoverageStatus.PARTIAL
    assert result.details["missing_intervals"] == [
        {"start_ns": START_NS + MINUTE_NS, "end_ns": START_NS + 2 * MINUTE_NS}
    ]


def test_exact_expected_coverage_is_complete() -> None:
    report = evaluate(
        candle(),
        expected_intervals=(ExpectedInterval(START_NS, START_NS + MINUTE_NS),),
    )

    assert report.coverage_status is CoverageStatus.COMPLETE
    assert check(report, "expected_interval_coverage").severity is QualitySeverity.ACCEPT


def test_declared_partial_dataset_is_never_complete() -> None:
    report = evaluate(
        candle(),
        expected_intervals=(ExpectedInterval(START_NS, START_NS + MINUTE_NS),),
        declared_partial=True,
    )

    assert report.coverage_status is CoverageStatus.PARTIAL
    assert check(report, "expected_interval_coverage").severity is QualitySeverity.WARNING


def test_suspicious_price_jump_warns_unless_policy_explicitly_rejects() -> None:
    first = candle()
    second = candle(
        start_ns=START_NS + MINUTE_NS,
        open_value="2.10",
        high="2.20",
        low="2.00",
        close="2.15",
    )
    policy = QualityPolicy(max_price_change_ratio={INSTRUMENT_ID: Decimal("0.1")})
    warning_report = evaluate(first, second, policy=policy)
    rejecting_report = evaluate(
        first,
        second,
        policy=replace(policy, reject_price_jumps=frozenset({INSTRUMENT_ID})),
    )

    assert check(warning_report, "suspicious_price_jumps").severity is QualitySeverity.WARNING
    assert check(rejecting_report, "suspicious_price_jumps").severity is QualitySeverity.REJECT


def test_crossed_quote_warns_by_default_and_rejects_only_with_rule() -> None:
    crossed = quote(bid="1.2", ask="1.1")
    warning_report = evaluate(crossed)
    rejecting_report = evaluate(
        crossed,
        policy=QualityPolicy(reject_crossed_quotes=frozenset({INSTRUMENT_ID})),
    )

    assert check(warning_report, "crossed_bid_ask_quotes").severity is QualitySeverity.WARNING
    assert len(warning_report.accepted_observations) == 1
    assert check(rejecting_report, "crossed_bid_ask_quotes").severity is QualitySeverity.REJECT


def test_zero_price_requires_explicit_instrument_policy_and_missing_volume_stays_null() -> None:
    zero = candle(open_value="0", high="1.20", low="0", close="1.15", volume=None, volume_unit=None)

    rejected = evaluate(zero)
    accepted = evaluate(zero, policy=QualityPolicy(allow_zero_prices=frozenset({INSTRUMENT_ID})))

    assert check(rejected, "price_quantity_volume_validation").severity is QualitySeverity.REJECT
    assert check(accepted, "price_quantity_volume_validation").severity is QualitySeverity.ACCEPT
    accepted_candle = accepted.accepted_observations[0]
    assert isinstance(accepted_candle, NormalizedCandle)
    assert accepted_candle.volume is None


def test_repeated_evaluation_is_identical() -> None:
    records = (candle(), quote(bid="2", ask="1"))
    options = {
        "expected_intervals": (ExpectedInterval(START_NS, START_NS + MINUTE_NS),),
        "pages": (QualityPage("request", 0, START_NS, START_NS + MINUTE_NS),),
        "policy": QualityPolicy(max_price_change_ratio={INSTRUMENT_ID: Decimal("0.2")}),
    }

    first = evaluate_quality(
        records,
        run_id=RUN_ID,
        instruments=(INSTRUMENT,),
        mappings=(MAPPING,),
        specifications=(SPECIFICATION,),
        **options,
    )
    second = evaluate_quality(
        records,
        run_id=RUN_ID,
        instruments=(INSTRUMENT,),
        mappings=(MAPPING,),
        specifications=(SPECIFICATION,),
        **options,
    )

    assert first == second


def test_effective_periods_are_half_open_and_expired_records_reject() -> None:
    expired_mapping = replace(MAPPING, effective_end=START)
    report = evaluate_quality(
        (candle(),),
        run_id=RUN_ID,
        instruments=(INSTRUMENT,),
        mappings=(expired_mapping,),
        specifications=(SPECIFICATION,),
    )

    assert (
        check(report, "instrument_mapping_specification_resolution").severity
        is QualitySeverity.REJECT
    )
