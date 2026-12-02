from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

import pytest

from quantara.market_data.benchmark.runner import (
    BenchmarkSourceError,
    _parse_candles,
    run_coinbase_benchmark,
)

FIXED_RETRIEVAL_TIME = datetime(2026, 10, 2, 12, tzinfo=UTC)
ONE_MINUTE = 60


class FixtureCoinbaseClient:
    def __init__(self) -> None:
        self.request_count = 0
        self.retry_count = 0

    def get(self, url: str) -> bytes:
        self.request_count += 1
        parsed = urlparse(url)
        if parsed.path.endswith("/products/BTC-USD"):
            return _product_payload("BTC-USD", "BTC")
        if parsed.path.endswith("/products/ETH-USD"):
            return _product_payload("ETH-USD", "ETH")
        query = parse_qs(parsed.query)
        start = datetime.fromisoformat(query["start"][0].replace("Z", "+00:00"))
        end = datetime.fromisoformat(query["end"][0].replace("Z", "+00:00"))
        start_seconds = int(start.timestamp())
        end_seconds = int(end.timestamp())
        timestamps = list(range(start_seconds, end_seconds + ONE_MINUTE, ONE_MINUTE))
        rows = [f"[{timestamp},99,101,100,100,1]" for timestamp in reversed(timestamps)]
        return ("[" + ",".join(rows) + "]").encode("ascii")


def _product_payload(symbol: str, base: str) -> bytes:
    return json.dumps(
        {
            "id": symbol,
            "base_currency": base,
            "quote_currency": "USD",
            "quote_increment": "0.01",
            "status": "online",
        },
        separators=(",", ":"),
    ).encode("ascii")


def test_coinbase_candle_parser_preserves_decimal_text() -> None:
    rows = _parse_candles(
        b"[[1707091200,1.10,1.20,1.15,1.18,2.50]]",
        "BTC-USD",
    )

    assert rows == [
        {
            "timestamp": 1_707_091_200,
            "low": Decimal("1.10"),
            "high": Decimal("1.20"),
            "open": Decimal("1.15"),
            "close": Decimal("1.18"),
            "volume": Decimal("2.50"),
        }
    ]


@pytest.mark.parametrize(
    "payload",
    [
        b'{"error":"bad response"}',
        b"[[1707091200,1,2,1.5,1.7]]",
        b"[[1707091200,1,2,1.5,1.7,1.0,9]]",
        b"[[true,1,2,1.5,1.7,1.0]]",
    ],
)
def test_coinbase_candle_parser_rejects_malformed_rows(payload: bytes) -> None:
    with pytest.raises(BenchmarkSourceError):
        _parse_candles(payload, "BTC-USD")


def test_coinbase_benchmark_uses_existing_normalizer_and_quality_engine() -> None:
    client = FixtureCoinbaseClient()
    report = run_coinbase_benchmark(
        client,
        repeat_count=2,
        retrieved_at=FIXED_RETRIEVAL_TIME,
    )

    first_pass = report["passes"][0]
    assert isinstance(first_pass, dict)
    assert first_pass["normalization_rejections_by_code"] == {}
    assert first_pass["normalization_configuration_hash"]
    assert first_pass["raw_payloads_retained"] is False
    assert first_pass["raw_payload_location"] is None
    assert first_pass["quality"]["coverage_status"] == "partial"
    assert first_pass["quality"]["severity"] == "warning"
    assert first_pass["quality"]["identical_duplicate_noop_count"] == 68

    checks = {check["check_name"]: check for check in first_pass["quality"]["checks"]}
    assert checks["ohlc_relationships"]["severity"] == "accept"
    assert checks["price_quantity_volume_validation"]["severity"] == "accept"
    assert checks["instrument_mapping_specification_resolution"]["severity"] == "accept"
    assert checks["overlapping_provider_pages"]["severity"] == "warning"
    assert checks["provider_ordering"]["severity"] == "warning"

    btc_summary = first_pass["products"][0]
    assert btc_summary["provider_symbol"] == "BTC-USD"
    assert btc_summary["quote_currency"] == "USD"
    assert btc_summary["normalized_volume"] is None
    assert btc_summary["provenance"]["raw_sample_location"] is None

    repeatability = report["reproducibility"]
    assert repeatability["raw_page_checksums_equivalent"] is True
    assert repeatability["normalized_content_equivalent"] is True
    assert repeatability["quality_summary_equivalent"] is True
    assert client.request_count == 138


def test_coinbase_benchmark_rejects_naive_retrieval_timestamp() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        run_coinbase_benchmark(
            FixtureCoinbaseClient(),
            repeat_count=1,
            retrieved_at=datetime(2026, 10, 2),
        )
