"""Bounded Coinbase historical-data benchmark; raw responses remain transient."""

from __future__ import annotations

import hashlib
import json
import time
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import UUID, uuid5

from quantara.market_data import (
    InstrumentMapping,
    InstrumentRef,
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    RawPage,
    Timeframe,
    VolumeUnit,
)
from quantara.normalization import (
    DeterministicNormalizer,
    EpochTimestampUnit,
    NormalizationConfig,
    NormalizationContext,
    NormalizationError,
    ProviderFieldMapping,
)
from quantara.quality import ExpectedInterval, QualityPage, QualityReport, evaluate_quality

_NAMESPACE = UUID("4f542c1a-ae29-5d07-837b-7a07b6283c9b")
_BASE_URL = "https://api.exchange.coinbase.com"
_START = datetime(2024, 2, 5, tzinfo=UTC)
_END = datetime(2024, 2, 12, tzinfo=UTC)
_PAGE_SPAN_MINUTES = 300
_PAGE_STEP_MINUTES = 299
_MAX_RETRIES = 3
_MAX_RESPONSE_BYTES = 2_000_000
_MIN_REQUEST_INTERVAL_SECONDS = 0.125
_PRODUCTS = ("BTC-USD", "ETH-USD")


class BenchmarkSourceError(RuntimeError):
    """A bounded public source request or response failed explicitly."""


class HttpTransport(Protocol):
    request_count: int
    retry_count: int

    def get(self, url: str) -> bytes: ...


class BenchmarkHttpClient:
    """Small public HTTP client with bounded retries and explicit limits."""

    def __init__(self, *, timeout_seconds: float = 20.0) -> None:
        self.timeout_seconds = timeout_seconds
        self.request_count = 0
        self.retry_count = 0
        self._last_request_started: float | None = None

    def get(self, url: str) -> bytes:
        for attempt in range(_MAX_RETRIES + 1):
            self._pace_request()
            self.request_count += 1
            request = Request(
                url,
                headers={
                    "Accept": "application/json",
                    "User-Agent": "Quantara/0.2 historical market-data benchmark",
                },
            )
            try:
                with urlopen(request, timeout=self.timeout_seconds) as response:
                    payload = response.read(_MAX_RESPONSE_BYTES + 1)
                    if len(payload) > _MAX_RESPONSE_BYTES:
                        raise BenchmarkSourceError(
                            f"response exceeded {_MAX_RESPONSE_BYTES} byte safety limit: {url}"
                        )
                    return bytes(payload)
            except HTTPError as error:
                if attempt >= _MAX_RETRIES or error.code not in {429, 500, 502, 503, 504}:
                    raise BenchmarkSourceError(f"Coinbase HTTP {error.code} for {url}") from error
                self._wait_before_retry(attempt, error.headers.get("Retry-After"))
            except (TimeoutError, URLError) as error:
                if attempt >= _MAX_RETRIES:
                    raise BenchmarkSourceError(f"Coinbase request failed for {url}") from error
                self._wait_before_retry(attempt, None)
        raise BenchmarkSourceError(f"Coinbase request exhausted retries: {url}")

    def _pace_request(self) -> None:
        now = time.monotonic()
        if self._last_request_started is not None:
            remaining = _MIN_REQUEST_INTERVAL_SECONDS - (now - self._last_request_started)
            if remaining > 0:
                time.sleep(remaining)
        self._last_request_started = time.monotonic()

    def _wait_before_retry(self, attempt: int, retry_after: str | None) -> None:
        self.retry_count += 1
        try:
            delay = min(5.0, max(0.0, float(retry_after))) if retry_after else 0.25 * (2**attempt)
        except ValueError:
            delay = 0.25 * (2**attempt)
        time.sleep(delay)


def run_coinbase_benchmark(
    client: HttpTransport,
    *,
    repeat_count: int = 2,
    retrieved_at: datetime | None = None,
) -> dict[str, object]:
    """Retrieve a fixed UTC window twice, normalize each row, then run 3F."""
    if repeat_count < 1 or repeat_count > 3:
        raise ValueError("repeat_count must be between 1 and 3")
    retrieval_time = datetime.now(UTC) if retrieved_at is None else _require_utc(retrieved_at)
    start_ns = _epoch_ns(_START)
    end_ns = _epoch_ns(_END)
    product_metadata = {symbol: _product_metadata(client, symbol) for symbol in _PRODUCTS}
    instruments = {
        symbol: _instrument_context(symbol, product_metadata[symbol]) for symbol in _PRODUCTS
    }

    passes: list[dict[str, object]] = []
    raw_digests: list[dict[str, str]] = []
    normalized_digests: list[str] = []
    quality_digests: list[str] = []
    for pass_number in range(repeat_count):
        pass_result, raw_hashes, normalized_hash, quality_hash = _run_pass(
            client,
            instruments,
            retrieval_time,
            start_ns,
            end_ns,
            pass_number,
        )
        passes.append(pass_result)
        raw_digests.append(raw_hashes)
        normalized_digests.append(normalized_hash)
        quality_digests.append(quality_hash)

    raw_equivalent = all(item == raw_digests[0] for item in raw_digests[1:])
    normalized_equivalent = all(item == normalized_digests[0] for item in normalized_digests[1:])
    quality_equivalent = all(item == quality_digests[0] for item in quality_digests[1:])
    return {
        "provider": "Coinbase Exchange",
        "venue": "Coinbase Exchange spot",
        "public_access": True,
        "authentication_required": False,
        "api_key_required": False,
        "retrieval_timestamp_utc": retrieval_time.isoformat(),
        "fixed_window": {
            "start_inclusive": _START.isoformat(),
            "end_exclusive": _END.isoformat(),
            "timeframe": "M1",
            "expected_intervals_per_product": int((end_ns - start_ns) // 60_000_000_000),
        },
        "source_urls": [f"{_BASE_URL}/products/{symbol}" for symbol in _PRODUCTS]
        + [f"{_BASE_URL}/products/{{product_id}}/candles"],
        "instrument_metadata": {
            symbol: {
                "id": metadata["id"],
                "base_currency": metadata["base_currency"],
                "quote_currency": metadata["quote_currency"],
                "quote_increment_current": metadata["quote_increment"],
                "status_current": metadata.get("status"),
            }
            for symbol, metadata in product_metadata.items()
        },
        "request_parameters": {
            "granularity_seconds": 60,
            "range_retrieval": (
                f"start/end UTC ISO8601; {_PAGE_SPAN_MINUTES}-minute spans "
                f"stepped by {_PAGE_STEP_MINUTES} minutes to make one-minute overlaps"
            ),
            "responses_per_request_limit": 300,
            "request_pacing_seconds": _MIN_REQUEST_INTERVAL_SECONDS,
            "retry_policy": f"up to {_MAX_RETRIES} retries for 429/5xx/network errors",
            "raw_payloads_persisted": False,
        },
        "http": {
            "requests_including_metadata": client.request_count,
            "retries": client.retry_count,
            "response_byte_limit": _MAX_RESPONSE_BYTES,
        },
        "passes": passes,
        "reproducibility": {
            "raw_page_checksums_equivalent": raw_equivalent,
            "normalized_content_equivalent": normalized_equivalent,
            "quality_summary_equivalent": quality_equivalent,
            "raw_page_sha256_by_pass": raw_digests,
            "normalized_content_sha256_by_pass": normalized_digests,
            "quality_summary_sha256_by_pass": quality_digests,
        },
        "restrictions_and_unknowns": [
            "Coinbase Market Data Terms allow personal/research purposes but restrict "
            "external redistribution.",
            "Persistent raw and Parquet retention, long-term backups, and exact "
            "commercial backtesting scope were not confirmed for this benchmark.",
            "The candle API warns historical rates may be incomplete and omits intervals "
            "with no ticks.",
            "The API response volume field is present but its unit was not documented in "
            "the reviewed endpoint reference; it is omitted from canonical normalization.",
            "The current product quote increment is recorded as metadata but is not "
            "asserted to be historically effective for the sample window.",
        ],
    }


def _product_metadata(client: HttpTransport, symbol: str) -> Mapping[str, object]:
    payload = client.get(f"{_BASE_URL}/products/{symbol}")
    value = _json_load(payload)
    if not isinstance(value, dict) or value.get("id") != symbol:
        raise BenchmarkSourceError(f"unexpected Coinbase product metadata for {symbol}")
    required = ("base_currency", "quote_currency", "quote_increment")
    if any(not isinstance(value.get(field), str) or not value[field] for field in required):
        raise BenchmarkSourceError(f"incomplete Coinbase product metadata for {symbol}")
    return value


def _run_pass(
    client: HttpTransport,
    contexts: Mapping[str, tuple[InstrumentRef, InstrumentMapping, InstrumentSpecification]],
    retrieval_time: datetime,
    start_ns: int,
    end_ns: int,
    pass_number: int,
) -> tuple[dict[str, object], dict[str, str], str, str]:
    observations: list[NormalizedCandle] = []
    pages: list[QualityPage] = []
    raw_hashes: dict[str, str] = {}
    normalization_errors: Counter[str] = Counter()
    rows_returned = 0
    config = NormalizationConfig(
        version="coinbase.exchange.candles.v1",
        field_mapping=ProviderFieldMapping(
            {
                "timestamp": "timestamp",
                "timeframe": "timeframe",
                "open": "open",
                "high": "high",
                "low": "low",
                "close": "close",
            }
        ),
        epoch_timestamp_unit=EpochTimestampUnit.SECONDS,
    )
    normalizer = DeterministicNormalizer(config)
    start = _START
    end = _END
    run_id = uuid5(_NAMESPACE, "run:" + "|".join(_PRODUCTS) + _START.isoformat())
    for symbol in _PRODUCTS:
        instrument, mapping, specification = contexts[symbol]
        page_number = 0
        cursor = start
        request_key = hashlib.sha256(
            f"{symbol}|M1|{_START.isoformat()}|{_END.isoformat()}".encode("ascii")
        ).hexdigest()
        while cursor < end:
            page_end = min(cursor + timedelta(minutes=_PAGE_SPAN_MINUTES), end)
            query = urlencode(
                {
                    "granularity": "60",
                    "start": _format_timestamp(cursor),
                    "end": _format_timestamp(page_end),
                }
            )
            url = f"{_BASE_URL}/products/{symbol}/candles?{query}"
            payload = client.get(url)
            raw_hashes[f"{symbol}:page:{page_number}"] = hashlib.sha256(payload).hexdigest()
            rows = _parse_candles(payload, symbol)
            rows_returned += len(rows)
            pages.append(
                QualityPage(
                    request_key=f"{request_key}:{symbol}",
                    page_number=page_number,
                    start_ns=_epoch_ns(cursor),
                    end_ns=_epoch_ns(page_end),
                )
            )
            raw_page = RawPage(
                source_id=mapping.source_id,
                request_key=request_key,
                page_number=page_number,
                received_at=retrieval_time,
                payload=payload,
            )
            context = NormalizationContext(
                instrument=instrument,
                mapping=mapping,
                specification=specification,
                run_id=run_id,
                availability_time=retrieval_time,
                ingestion_time=retrieval_time,
                raw_page=raw_page,
            )
            for row in rows:
                if not start_ns <= int(str(row["timestamp"])) * 1_000_000_000 < end_ns:
                    continue
                canonical: dict[str, object] = dict(row)
                canonical["timeframe"] = Timeframe.M1.value
                try:
                    result = normalizer.normalize_candle(canonical, context)
                except NormalizationError as error:
                    normalization_errors[str(error.code)] += 1
                else:
                    if not isinstance(result.observation, NormalizedCandle):
                        raise BenchmarkSourceError("candle normalizer returned a non-candle record")
                    observations.append(result.observation)
            page_number += 1
            cursor += timedelta(minutes=_PAGE_STEP_MINUTES)

    expected = [
        ExpectedInterval(
            start_ns=minute_ns,
            end_ns=minute_ns + 60_000_000_000,
            instrument_id=contexts[symbol][0].instrument_id,
            timeframe=Timeframe.M1,
        )
        for symbol in _PRODUCTS
        for minute_ns in range(start_ns, end_ns, 60_000_000_000)
    ]
    report = evaluate_quality(
        observations,
        run_id=run_id,
        instruments=[contexts[symbol][0] for symbol in _PRODUCTS],
        mappings=[contexts[symbol][1] for symbol in _PRODUCTS],
        specifications=[contexts[symbol][2] for symbol in _PRODUCTS],
        expected_intervals=expected,
        pages=pages,
    )
    normalized_hash = _normalized_fingerprint(observations, contexts)
    quality_hash = _quality_fingerprint(report)
    product_summaries = []
    for symbol in _PRODUCTS:
        instrument, mapping, specification = contexts[symbol]
        product_summaries.append(
            _product_summary(
                symbol,
                instrument,
                observations,
                expected,
                source_id=mapping.source_id,
                mapping_id=mapping.mapping_id,
                specification_id=specification.specification_id,
                run_id=run_id,
                configuration_hash=config.configuration_hash,
                page_checksums={
                    key: value for key, value in raw_hashes.items() if key.startswith(f"{symbol}:")
                },
            )
        )
    pass_result: dict[str, object] = {
        "pass": pass_number + 1,
        "rows_returned_from_all_pages": rows_returned,
        "normalized_observation_count": len(observations),
        "normalization_rejections_by_code": dict(sorted(normalization_errors.items())),
        "normalizer_version": config.version,
        "normalization_configuration_hash": config.configuration_hash,
        "normalized_order": (
            "provider response order retained through normalization; quality accepted "
            "output is deterministic"
        ),
        "products": product_summaries,
        "quality": _quality_summary(report),
        "raw_page_count": len(raw_hashes),
        "raw_page_sha256": raw_hashes,
        "raw_payload_location": None,
        "raw_payloads_retained": False,
    }
    return pass_result, raw_hashes, normalized_hash, quality_hash


def _instrument_context(
    symbol: str,
    metadata: Mapping[str, object],
) -> tuple[InstrumentRef, InstrumentMapping, InstrumentSpecification]:
    base = str(metadata["base_currency"])
    quote = str(metadata["quote_currency"])
    source_id = uuid5(_NAMESPACE, "source:coinbase-exchange")
    instrument_id = uuid5(_NAMESPACE, f"instrument:coinbase:spot:{symbol}")
    specification_id = uuid5(_NAMESPACE, f"specification:coinbase:spot:{symbol}")
    mapping_id = uuid5(_NAMESPACE, f"mapping:coinbase:spot:{symbol}")
    mapping = InstrumentMapping(
        mapping_id=mapping_id,
        instrument_id=instrument_id,
        source_id=source_id,
        provider_symbol=symbol,
        effective_start=_START,
        effective_end=_END,
    )
    instrument = InstrumentRef(
        instrument_id=instrument_id,
        specification_id=specification_id,
        product_type=ProductType.CRYPTO,
        base=base,
        quote=quote,
        venue="coinbase_exchange",
        effective_start=_START,
        effective_end=_END,
    )
    specification = InstrumentSpecification(
        specification_id=specification_id,
        product_type=ProductType.CRYPTO,
        base=base,
        quote=quote,
        venue="coinbase_exchange",
        tick_size=str(metadata["quote_increment"]),
        contract_multiplier="1",
        volume_unit=VolumeUnit.PROVIDER_DEFINED,
        effective_start=_START,
        effective_end=_END,
    )
    return instrument, mapping, specification


def _parse_candles(payload: bytes, symbol: str) -> list[dict[str, object]]:
    value = _json_load(payload)
    if not isinstance(value, list):
        raise BenchmarkSourceError(f"Coinbase candle response for {symbol} is not an array")
    if len(value) > 300:
        value = value[:300]
    records: list[dict[str, object]] = []
    for index, row in enumerate(value):
        if (
            not isinstance(row, list)
            or len(row) != 6
            or isinstance(row[0], bool)
            or not isinstance(row[0], int)
            or any(
                isinstance(item, bool) or not isinstance(item, (Decimal, int)) for item in row[1:]
            )
        ):
            raise BenchmarkSourceError(f"malformed candle row {index} for {symbol}")
        timestamp, low, high, opening, closing, volume = row
        records.append(
            {
                "timestamp": timestamp,
                "low": low,
                "high": high,
                "open": opening,
                "close": closing,
                "volume": volume,
            }
        )
    return records


def _json_load(payload: bytes) -> object:
    try:
        return json.loads(payload, parse_float=Decimal, parse_int=int)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise BenchmarkSourceError("provider returned invalid JSON") from error


def _quality_summary(report: QualityReport) -> dict[str, object]:
    checks = []
    for result in report.results:
        details: dict[str, object] = {}
        if result.check_name == "expected_interval_coverage":
            details = {
                "status": result.details.get("status"),
                "missing_interval_count": len(_detail_list(result.details, "missing_intervals")),
                "sample_missing_intervals": _detail_list(result.details, "missing_intervals")[:5],
                "fabricated_records": result.details.get("fabricated_records"),
            }
        elif result.check_name == "natural_observation_duplicates":
            details = {
                "identical_duplicate_noop_count": result.details.get(
                    "identical_duplicate_noop_count"
                ),
                "conflict_count": len(_detail_list(result.details, "conflicts")),
                "sample_conflicts": _detail_list(result.details, "conflicts")[:5],
            }
        elif result.check_name == "provider_ordering":
            details = {
                "regression_count": len(_detail_list(result.details, "regressions")),
                "sample_regressions": _detail_list(result.details, "regressions")[:5],
                "output_order": result.details.get("output_order"),
            }
        elif result.check_name == "overlapping_provider_pages":
            details = {
                "overlap_count": len(_detail_list(result.details, "overlaps")),
                "sample_overlaps": _detail_list(result.details, "overlaps")[:5],
            }
        elif result.check_name == "suspicious_price_jumps":
            details = {
                "jump_count": len(_detail_list(result.details, "jumps")),
                "sample_jumps": _detail_list(result.details, "jumps")[:5],
                "thresholds_configured_for": result.details.get("thresholds_configured_for"),
            }
        elif result.check_name == "crossed_bid_ask_quotes":
            details = {
                "crossed_quote_count": len(_detail_list(result.details, "crossed_quotes")),
            }
        elif "issues" in result.details:
            issues = _detail_list(result.details, "issues")
            details = {"issue_count": len(issues), "sample_issues": issues[:5]}
        else:
            details = dict(result.details)
        checks.append(
            {
                "check_name": result.check_name,
                "check_version": result.check_version,
                "severity": result.severity.value,
                "passed": result.passed,
                "evaluated_count": result.evaluated_count,
                "affected_count": result.affected_count,
                "affected_range_start_ns": result.affected_range_start_ns,
                "affected_range_end_ns": result.affected_range_end_ns,
                "details": details,
            }
        )
    return {
        "severity": report.severity.value,
        "coverage_status": report.coverage_status.value,
        "accepted_observation_count": len(report.accepted_observations),
        "rejected_observation_count": len(report.rejected_observation_keys),
        "identical_duplicate_noop_count": report.duplicate_noop_count,
        "checks": checks,
    }


def _product_summary(
    symbol: str,
    instrument: InstrumentRef,
    observations: Sequence[NormalizedCandle],
    expected: Sequence[ExpectedInterval],
    *,
    source_id: UUID,
    mapping_id: UUID,
    specification_id: UUID,
    run_id: UUID,
    configuration_hash: str,
    page_checksums: Mapping[str, str],
) -> dict[str, object]:
    rows = [row for row in observations if row.instrument_id == instrument.instrument_id]
    unique_intervals = {row.bar_start_ns for row in rows}
    expected_count = sum(
        interval.instrument_id == instrument.instrument_id for interval in expected
    )
    missing = expected_count - len(unique_intervals)
    return {
        "provider_symbol": symbol,
        "canonical_symbol": instrument.canonical_symbol,
        "venue": instrument.venue,
        "base_currency": instrument.base,
        "quote_currency": instrument.quote,
        "raw_normalized_rows_including_page_overlap": len(rows),
        "unique_bar_timestamps": len(unique_intervals),
        "expected_minute_intervals": expected_count,
        "missing_expected_intervals": missing,
        "timestamp_unit_from_api_schema": "Unix epoch seconds",
        "timezone": "UTC after epoch conversion",
        "bar_semantics": "endpoint documents bucket time as interval start",
        "bid_ask_available": False,
        "raw_volume_field_present": True,
        "raw_volume_unit": "unknown; omitted from normalized record",
        "normalized_volume": None,
        "provenance": {
            "source_id": str(source_id),
            "mapping_id": str(mapping_id),
            "instrument_id": str(instrument.instrument_id),
            "specification_id": str(specification_id),
            "run_id": str(run_id),
            "normalizer_version": "coinbase.exchange.candles.v1",
            "configuration_hash": configuration_hash,
            "raw_page_sha256": dict(sorted(page_checksums.items())),
            "raw_sample_location": None,
        },
    }


def _normalized_fingerprint(
    observations: Sequence[NormalizedCandle],
    contexts: Mapping[str, tuple[InstrumentRef, InstrumentMapping, InstrumentSpecification]],
) -> str:
    instrument_symbols = {context[0].instrument_id: symbol for symbol, context in contexts.items()}
    rows = [
        {
            "symbol": instrument_symbols[row.instrument_id],
            "bar_start_ns": row.bar_start_ns,
            "bar_end_ns": row.bar_end_ns,
            "open": str(row.open),
            "high": str(row.high),
            "low": str(row.low),
            "close": str(row.close),
            "volume": str(row.volume) if row.volume is not None else None,
            "volume_unit": row.volume_unit.value if row.volume_unit is not None else None,
        }
        for row in observations
    ]
    rows.sort(
        key=lambda row: (
            str(row["symbol"]),
            int(str(row["bar_start_ns"])),
            str(row["open"]),
            str(row["high"]),
            str(row["low"]),
            str(row["close"]),
        )
    )
    encoded = json.dumps(rows, sort_keys=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def _quality_fingerprint(report: QualityReport) -> str:
    value = {
        "severity": report.severity.value,
        "coverage": report.coverage_status.value,
        "accepted": len(report.accepted_observations),
        "rejected": len(report.rejected_observation_keys),
        "duplicate_noops": report.duplicate_noop_count,
        "checks": [
            {
                "name": result.check_name,
                "version": result.check_version,
                "severity": result.severity.value,
                "passed": result.passed,
                "evaluated": result.evaluated_count,
                "affected": result.affected_count,
                "range_start": result.affected_range_start_ns,
                "range_end": result.affected_range_end_ns,
                "details": result.details,
            }
            for result in report.results
        ],
    }
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def _detail_list(details: Mapping[str, object], key: str) -> list[object]:
    value = details.get(key)
    return value if isinstance(value, list) else []


def _format_timestamp(value: datetime) -> str:
    return _require_utc(value).isoformat(timespec="seconds").replace("+00:00", "Z")


def _require_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("benchmark timestamps must be timezone-aware")
    return value.astimezone(UTC)


def _epoch_ns(value: datetime) -> int:
    utc = _require_utc(value)
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    delta = utc - epoch
    return (delta.days * 86_400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1_000
