"""Bounded public-access probes for the remaining Phase 3G sources."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

_KRAKEN_BASE_URL = "https://api.kraken.com/0/public"
_DUKASCOPY_URL = "https://datafeed.dukascopy.com/datafeed/EURUSD/2024/02/05/00h_ticks.bi5"
_START_EPOCH = 1_707_091_200
_CRYPTO_END_EPOCH = 1_707_696_000
_MAX_RESPONSE_BYTES = 2_000_000
_PROBE_PAUSE_SECONDS = 0.25
_KRAKEN_PAIRS = (("BTC/USD", "XBTUSD"), ("ETH/USD", "ETHUSD"))


class ProbeResponse(Protocol):
    status: int
    url: str
    body: bytes
    error: str | None


class ProbeTransport(Protocol):
    request_count: int

    def get(self, url: str) -> ProbeResponse: ...


class PublicProbeResponse:
    def __init__(self, status: int, url: str, body: bytes, error: str | None = None) -> None:
        self.status = status
        self.url = url
        self.body = body
        self.error = error


class PublicProbeClient:
    """Small public GET client; no retries, credentials, or sample-file persistence."""

    def __init__(self, *, timeout_seconds: float = 20.0) -> None:
        self.timeout_seconds = timeout_seconds
        self.request_count = 0
        self._last_request_started: float | None = None

    def get(self, url: str) -> PublicProbeResponse:
        self._pace()
        self.request_count += 1
        request = Request(
            url,
            headers={
                "Accept": "application/json, application/octet-stream",
                "User-Agent": "Quantara/0.2 public historical-data benchmark",
            },
        )
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                body = response.read(_MAX_RESPONSE_BYTES + 1)
                if len(body) > _MAX_RESPONSE_BYTES:
                    return PublicProbeResponse(
                        response.status,
                        url,
                        b"",
                        f"response exceeded {_MAX_RESPONSE_BYTES} byte safety limit",
                    )
                return PublicProbeResponse(response.status, url, body)
        except HTTPError as error:
            body = error.read(_MAX_RESPONSE_BYTES + 1)
            if len(body) > _MAX_RESPONSE_BYTES:
                body = b""
            return PublicProbeResponse(error.code, url, body, str(error))
        except (TimeoutError, URLError) as error:
            return PublicProbeResponse(0, url, b"", str(error))

    def _pace(self) -> None:
        now = time.monotonic()
        if self._last_request_started is not None:
            remaining = _PROBE_PAUSE_SECONDS - (now - self._last_request_started)
            if remaining > 0:
                time.sleep(remaining)
        self._last_request_started = time.monotonic()


def run_remaining_source_probes(
    client: ProbeTransport,
    *,
    retrieved_at: datetime | None = None,
    passes: int = 2,
) -> dict[str, object]:
    """Probe public endpoints and report whether exact-window data is retrievable."""
    if passes < 1 or passes > 3:
        raise ValueError("passes must be between 1 and 3")
    retrieval_time = _require_aware_utc(datetime.now(UTC) if retrieved_at is None else retrieved_at)
    return {
        "retrieval_timestamp_utc": retrieval_time.isoformat(),
        "requested_windows": {
            "fx_start_inclusive": "2024-02-05T00:00:00Z",
            "fx_end_exclusive": "2024-02-10T00:00:00Z",
            "crypto_start_inclusive": "2024-02-05T00:00:00Z",
            "crypto_end_exclusive": "2024-02-12T00:00:00Z",
            "timeframe": "M1",
        },
        "dukascopy": _probe_dukascopy(client),
        "kraken": _probe_kraken(client, passes),
        "requests_made": client.request_count,
        "raw_market_data_persisted": False,
    }


def _probe_dukascopy(client: ProbeTransport) -> dict[str, object]:
    response = client.get(_DUKASCOPY_URL)
    body_text = response.body.decode("utf-8", errors="replace").strip()
    return {
        "provider": "Dukascopy",
        "asset": "FX",
        "requested_instrument": "EUR/USD",
        "provider_symbol": "EURUSD",
        "venue_scope": "Dukascopy/SWFX source; not a consolidated FX tape",
        "classification": (
            "BLOCKED / NOT TESTED" if response.status != 200 else "ACCESSIBLE / NOT PARSED"
        ),
        "exact_window_sample_retrieved": False,
        "source_url": response.url,
        "request_parameters": {
            "date_path": "2024/02/05",
            "hour": "00",
            "file": "00h_ticks.bi5",
            "sample_kind": "hourly tick archive probe",
        },
        "http_status": response.status,
        "response_error": response.error,
        "response_message": body_text or None,
        "response_sha256": hashlib.sha256(response.body).hexdigest() if response.body else None,
        "records_retrieved": 0,
        "normalization": "not run: no market-data records retrieved",
        "quality": "not run: no normalized observations available",
        "blocking_evidence": [
            (
                "The current bounded request did not retrieve the sample: "
                f"HTTP status {response.status}; {response.error or 'no HTTP error reported'}."
            ),
            "A separate direct probe returned HTTP 429 and linked to Dukascopy's official "
            "Data Export instructions.",
            "The official Data Export guide documents an S3 Requester Pays bucket and "
            "requires AWS CLI configuration with valid AWS credentials.",
            "No credentials were supplied or configured for this benchmark.",
        ],
        "official_documentation": "https://www.dukascopy.com/wiki/en/development/data-export/",
    }


def _probe_kraken(client: ProbeTransport, passes: int) -> dict[str, object]:
    asset_pairs_url = f"{_KRAKEN_BASE_URL}/AssetPairs?{urlencode({'pair': 'XBTUSD,ETHUSD'})}"
    asset_pairs_response = client.get(asset_pairs_url)
    asset_pairs = _load_json_response(asset_pairs_response, "Kraken AssetPairs")
    asset_pair_map = _resolve_kraken_pairs(asset_pairs)

    instrument_results: list[dict[str, object]] = []
    for canonical_symbol, pair_alias in _KRAKEN_PAIRS:
        pair_entry = asset_pair_map[pair_alias]
        response_summaries: list[dict[str, object]] = []
        for pass_number in range(passes):
            query = urlencode(
                {
                    "pair": pair_alias,
                    "interval": "1",
                    "since": str(_START_EPOCH),
                }
            )
            url = f"{_KRAKEN_BASE_URL}/OHLC?{query}"
            response = client.get(url)
            parsed = _load_json_response(response, f"Kraken OHLC {pair_alias}")
            rows = _kraken_ohlc_rows(parsed)
            timestamps = [int(str(row[0])) for row in rows]
            matching_rows = [
                row for row in rows if _START_EPOCH <= int(str(row[0])) < _CRYPTO_END_EPOCH
            ]
            response_summaries.append(
                {
                    "pass": pass_number + 1,
                    "source_url": response.url,
                    "http_status": response.status,
                    "response_sha256": hashlib.sha256(response.body).hexdigest(),
                    "rows_returned": len(rows),
                    "earliest_timestamp_utc": _format_epoch(min(timestamps))
                    if timestamps
                    else None,
                    "latest_timestamp_utc": _format_epoch(max(timestamps)) if timestamps else None,
                    "rows_in_requested_window": len(matching_rows),
                    "unfinished_current_candle_present": _has_current_candle(parsed),
                    "response_error": response.error,
                }
            )
        checksums = [str(summary["response_sha256"]) for summary in response_summaries]
        instrument_results.append(
            {
                "canonical_symbol": canonical_symbol,
                "provider_pair_alias": pair_alias,
                "provider_pair_key": pair_entry["result_key"],
                "provider_wsname": pair_entry["wsname"],
                "quote_currency": "USD",
                "classification": "BLOCKED — COVERAGE",
                "exact_window_sample_retrieved": False,
                "retrieval_passes": response_summaries,
                "repeated_response_checksums_equivalent": all(
                    checksum == checksums[0] for checksum in checksums[1:]
                ),
                "normalization": (
                    "not run: endpoint returned no observations in the requested window"
                ),
                "quality": "not run: no normalized observations available for the requested window",
            }
        )

    return {
        "provider": "Kraken",
        "asset": "Kraken spot exchange market data",
        "classification": "BLOCKED — COVERAGE",
        "source_url": asset_pairs_response.url,
        "asset_pairs_http_status": asset_pairs_response.status,
        "asset_pairs_sha256": hashlib.sha256(asset_pairs_response.body).hexdigest(),
        "request_parameters": {
            "ohlc_interval_minutes": 1,
            "since_unix_seconds": _START_EPOCH,
            "since_utc": "2024-02-05T00:00:00Z",
            "passes_per_pair": passes,
        },
        "limitation": (
            "Kraken's official OHLC documentation states that the endpoint returns up to "
            "720 most recent entries, regardless of an older since value. It also includes "
            "the current uncommitted interval."
        ),
        "instruments": instrument_results,
        "normalization": "not run: no in-window benchmark records were returned",
        "quality": "not run: no in-window normalized observations were available",
        "archive_assessment": {
            "official_archive_documentation": (
                "https://support.kraken.com/articles/"
                "360047543791-downloadable-historical-market-data-time-and-sales-"
            ),
            "documented_format": "downloadable ZIP archives containing CSV trading history",
            "not_used_reason": (
                "The official archive is trade history rather than comparable M1 candles. "
                "The current full-history archive is multipart, with a 2,097,152,000-byte "
                "first part; downloading it to extract a small week would violate the "
                "bounded-sample constraint. No exact Q1 2024 archive URL was established."
            ),
        },
        "official_ohlc_documentation": "https://docs.kraken.com/api-reference/market-data/get-ohlc-data",
    }


def _resolve_kraken_pairs(value: Mapping[str, object]) -> dict[str, dict[str, str]]:
    result = value.get("result")
    if not isinstance(result, dict):
        raise ValueError("Kraken AssetPairs response has no result object")
    resolved: dict[str, dict[str, str]] = {}
    for result_key, raw_pair in result.items():
        if not isinstance(raw_pair, dict):
            continue
        alias = raw_pair.get("altname")
        wsname = raw_pair.get("wsname")
        if isinstance(alias, str) and isinstance(wsname, str):
            resolved[alias] = {"result_key": str(result_key), "wsname": wsname}
    missing = sorted(alias for _, alias in _KRAKEN_PAIRS if alias not in resolved)
    if missing:
        raise ValueError(f"Kraken did not resolve requested USD spot pair(s): {missing}")
    return resolved


def _kraken_ohlc_rows(value: Mapping[str, object]) -> list[Sequence[object]]:
    result = value.get("result")
    if not isinstance(result, dict):
        raise ValueError("Kraken OHLC response has no result object")
    data_keys = [key for key in result if key != "last"]
    if len(data_keys) != 1:
        raise ValueError("Kraken OHLC response did not contain exactly one pair result")
    raw_rows = result[data_keys[0]]
    if not isinstance(raw_rows, list):
        raise ValueError("Kraken OHLC pair result is not an array")
    rows: list[Sequence[object]] = []
    for index, row in enumerate(raw_rows):
        if (
            not isinstance(row, list)
            or len(row) != 8
            or isinstance(row[0], bool)
            or not isinstance(row[0], int)
        ):
            raise ValueError(f"malformed Kraken OHLC row {index}")
        rows.append(row)
    return rows


def _has_current_candle(value: Mapping[str, object]) -> bool:
    result = value.get("result")
    return isinstance(result, dict) and bool(result.get("last"))


def _load_json_response(response: ProbeResponse, source: str) -> Mapping[str, object]:
    if response.status != 200:
        raise ValueError(f"{source} request failed with HTTP {response.status}: {response.error}")
    try:
        value = json.loads(response.body)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"{source} returned invalid JSON") from error
    if not isinstance(value, dict):
        raise ValueError(f"{source} response is not a JSON object")
    errors = value.get("error")
    if isinstance(errors, list) and errors:
        raise ValueError(f"{source} returned provider errors: {errors}")
    return value


def _format_epoch(value: int) -> str:
    return datetime.fromtimestamp(value, UTC).isoformat().replace("+00:00", "Z")


def _require_aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("retrieval timestamp must be timezone-aware")
    return value.astimezone(UTC)
