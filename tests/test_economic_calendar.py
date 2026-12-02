"""Tests for economic calendar client."""

from datetime import date
from unittest.mock import MagicMock, patch

from quantara.research.calendar import EconomicCalendarClient, EconomicEvent


def test_economic_event_creation() -> None:
    event = EconomicEvent(
        event_date=date(2026, 10, 7),
        country="united_states",
        event_name="Fed Interest Rate Decision",
        importance="high",
        actual=5.25,
        consensus=5.25,
        previous=5.50,
    )
    assert event.event_date == date(2026, 10, 7)
    assert event.event_name == "Fed Interest Rate Decision"
    assert event.actual == 5.25


@patch("openbb.obb")
def test_economic_calendar_client_mocked(mock_obb: MagicMock) -> None:
    mock_item = MagicMock()
    mock_item.date = "2026-10-07"
    mock_item.country = "united_states"
    mock_item.event = "CPI MoM"
    mock_item.importance = "high"
    mock_item.actual = 0.2
    mock_item.consensus = 0.3
    mock_item.previous = 0.2

    mock_res = MagicMock()
    mock_res.results = [mock_item]
    mock_obb.economy.calendar.return_value = mock_res

    client = EconomicCalendarClient(provider="tradingeconomics")
    events = client.get_events(start_date="2026-10-01", end_date="2026-10-10")

    assert len(events) == 1
    assert events[0].event_date == date(2026, 10, 7)
    assert events[0].event_name == "CPI MoM"
    assert events[0].actual == 0.2
