from __future__ import annotations

import json
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import pytest

from quantara.market_data.benchmark.remaining import (
    PublicProbeResponse,
    run_remaining_source_probes,
)

RETRIEVED_AT = datetime(2026, 10, 2, 12, tzinfo=UTC)
LATEST_EPOCH = 1_790_901_420


class FixtureTransport:
    def __init__(self) -> None:
        self.request_count = 0
        self.urls: list[str] = []

    def get(self, url: str) -> PublicProbeResponse:
        self.request_count += 1
        self.urls.append(url)
        parsed = urlparse(url)
        if parsed.hostname == "datafeed.dukascopy.com":
            return PublicProbeResponse(
                429,
                url,
                b'{"error":"Too Many Requests"}',
                "HTTP Error 429",
            )
        if parsed.path.endswith("/AssetPairs"):
            return PublicProbeResponse(
                200,
                url,
                json.dumps(
                    {
                        "error": [],
                        "result": {
                            "XXBTZUSD": {"altname": "XBTUSD", "wsname": "XBT/USD"},
                            "XETHZUSD": {"altname": "ETHUSD", "wsname": "ETH/USD"},
                        },
                    }
                ).encode(),
            )
        params = parse_qs(parsed.query)
        assert params["interval"] == ["1"]
        assert params["since"] == ["1707091200"]
        body = json.dumps(
            {
                "error": [],
                "result": {
                    "XXBTZUSD" if params["pair"] == ["XBTUSD"] else "XETHZUSD": [
                        [LATEST_EPOCH, "100", "102", "99", "101", "100.5", "12", 34]
                    ],
                    "last": LATEST_EPOCH,
                },
            }
        ).encode()
        return PublicProbeResponse(200, url, body)


def test_remaining_source_probes_report_access_and_exact_window_limits() -> None:
    client = FixtureTransport()
    report = run_remaining_source_probes(
        client,
        retrieved_at=RETRIEVED_AT,
        passes=2,
    )

    dukascopy = report["dukascopy"]
    assert dukascopy["classification"] == "BLOCKED / NOT TESTED"
    assert dukascopy["exact_window_sample_retrieved"] is False
    assert dukascopy["http_status"] == 429
    assert dukascopy["records_retrieved"] == 0
    assert "2024/02/05/00h_ticks.bi5" in dukascopy["source_url"]
    assert dukascopy["normalization"].startswith("not run")

    kraken = report["kraken"]
    assert kraken["classification"] == "BLOCKED — COVERAGE"
    assert kraken["asset_pairs_http_status"] == 200
    assert len(kraken["instruments"]) == 2
    for instrument in kraken["instruments"]:
        assert instrument["exact_window_sample_retrieved"] is False
        assert instrument["classification"] == "BLOCKED — COVERAGE"
        assert instrument["repeated_response_checksums_equivalent"] is True
        assert [run["rows_in_requested_window"] for run in instrument["retrieval_passes"]] == [
            0,
            0,
        ]
        assert all(run["rows_returned"] == 1 for run in instrument["retrieval_passes"])
        assert instrument["normalization"].startswith("not run")
    assert report["raw_market_data_persisted"] is False
    assert client.request_count == 6


def test_remaining_source_probes_reject_naive_retrieval_time() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        run_remaining_source_probes(
            FixtureTransport(),
            retrieved_at=datetime(2026, 10, 2),
        )
