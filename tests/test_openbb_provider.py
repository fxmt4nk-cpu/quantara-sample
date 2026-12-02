"""Tests for OpenBB Equity HistoricalProvider."""

from datetime import UTC, datetime
from unittest.mock import MagicMock, patch
from uuid import uuid4

from quantara.ingestion.protocols import HistoricalProvider
from quantara.ingestion.providers.openbb_equity import OpenBBEquityProvider
from quantara.market_data import (
    CandleRequest,
    InstrumentMapping,
    InstrumentRef,
    ProductType,
    Timeframe,
)


def test_openbb_provider_satisfies_protocol() -> None:
    provider = OpenBBEquityProvider(source_id=uuid4())
    assert isinstance(provider, HistoricalProvider)
    assert provider.capabilities.supports_candles is True
    assert provider.cursor_is_safe("opaque_cursor") is True


@patch("openbb.obb")
def test_openbb_provider_fetch_page(mock_obb: MagicMock) -> None:
    source_id = uuid4()
    provider = OpenBBEquityProvider(source_id=source_id, provider="yfinance")

    mock_row = MagicMock()
    mock_row.model_dump.return_value = {
        "date": "2026-10-01",
        "open": 100.0,
        "high": 105.0,
        "low": 99.0,
        "close": 104.0,
        "volume": 1000,
    }
    mock_res = MagicMock()
    mock_res.results = [mock_row]
    mock_obb.equity.price.historical.return_value = mock_res

    instrument = InstrumentRef(
        instrument_id=uuid4(),
        specification_id=uuid4(),
        product_type=ProductType.INDEX,
        base="RELIANCE",
        quote="INR",
        effective_start=datetime(2026, 1, 1, tzinfo=UTC),
    )
    mapping = InstrumentMapping(
        mapping_id=uuid4(),
        instrument_id=instrument.instrument_id,
        source_id=source_id,
        provider_symbol="RELIANCE.NS",
        effective_start=datetime(2026, 1, 1, tzinfo=UTC),
    )
    request = CandleRequest(
        instrument=instrument,
        timeframe=Timeframe.D1,
        start_time=datetime(2026, 10, 1, 0, 0, tzinfo=UTC),
        end_time=datetime(2026, 10, 5, 0, 0, tzinfo=UTC),
    )

    page = provider.fetch_page(request, mapping, page_number=0, cursor=None)

    assert page.coverage_start == request.start_time
    assert page.coverage_end == request.end_time
    assert page.raw_page.source_id == source_id
    assert b"RELIANCE" in page.raw_page.payload or b"100.0" in page.raw_page.payload
