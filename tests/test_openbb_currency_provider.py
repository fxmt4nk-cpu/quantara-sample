"""Tests for OpenBB Currency/Forex HistoricalProvider."""

from datetime import UTC, datetime
from unittest.mock import MagicMock, patch
from uuid import uuid4

from quantara.ingestion.protocols import HistoricalProvider
from quantara.ingestion.providers.openbb_currency import OpenBBCurrencyProvider
from quantara.market_data import (
    CandleRequest,
    InstrumentMapping,
    InstrumentRef,
    ProductType,
    Timeframe,
)


def test_openbb_currency_provider_satisfies_protocol() -> None:
    provider = OpenBBCurrencyProvider(source_id=uuid4())
    assert isinstance(provider, HistoricalProvider)
    assert provider.capabilities.supports_candles is True
    assert provider.cursor_is_safe("opaque_cursor") is True


@patch("openbb.obb")
def test_openbb_currency_provider_fetch_page(mock_obb: MagicMock) -> None:
    source_id = uuid4()
    provider = OpenBBCurrencyProvider(source_id=source_id, provider="yfinance")

    mock_row = MagicMock()
    mock_row.model_dump.return_value = {
        "date": "2026-10-01",
        "open": 1.0850,
        "high": 1.0890,
        "low": 1.0820,
        "close": 1.0875,
        "volume": 50000,
    }
    mock_res = MagicMock()
    mock_res.results = [mock_row]
    mock_obb.currency.price.historical.return_value = mock_res

    instrument = InstrumentRef(
        instrument_id=uuid4(),
        specification_id=uuid4(),
        product_type=ProductType.FOREX,
        base="EUR",
        quote="USD",
        effective_start=datetime(2026, 1, 1, tzinfo=UTC),
    )
    mapping = InstrumentMapping(
        mapping_id=uuid4(),
        instrument_id=instrument.instrument_id,
        source_id=source_id,
        provider_symbol="EURUSD=X",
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
    assert b"1.0875" in page.raw_page.payload
