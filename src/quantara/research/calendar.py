"""Economic calendar client and data structures."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any


@dataclass(frozen=True)
class EconomicEvent:
    """Represents a scheduled macroeconomic event."""

    event_date: date
    country: str
    event_name: str
    importance: str
    actual: float | None = None
    consensus: float | None = None
    previous: float | None = None


class EconomicCalendarClient:
    """Fetch and normalize economic events via OpenBB."""

    def __init__(self, provider: str = "tradingeconomics") -> None:
        self.provider = provider

    def get_events(
        self,
        start_date: str,
        end_date: str,
        country: str = "united_states",
        importance: str = "high",
    ) -> Sequence[EconomicEvent]:
        """Fetch economic calendar events within range."""
        from openbb import obb

        try:
            economy: Any = getattr(obb, "economy", None)
            if economy is None:
                return ()
            res = economy.calendar(
                start_date=start_date,
                end_date=end_date,
                provider=self.provider,
                country=country,
                importance=importance,
            )
        except Exception:
            # Safe empty fallback on API error/no connection
            return ()

        events = []
        data: Sequence[Any] = getattr(res, "results", None) or ()
        for item in data:
            d_val = getattr(item, "date", None)
            if isinstance(d_val, datetime):
                parsed_date = d_val.date()
            elif isinstance(d_val, date):
                parsed_date = d_val
            elif isinstance(d_val, str):
                parsed_date = datetime.fromisoformat(d_val.split("T")[0]).date()
            else:
                continue

            events.append(
                EconomicEvent(
                    event_date=parsed_date,
                    country=getattr(item, "country", country),
                    event_name=getattr(item, "event", "") or getattr(item, "name", ""),
                    importance=getattr(item, "importance", importance),
                    actual=getattr(item, "actual", None),
                    consensus=getattr(item, "consensus", None),
                    previous=getattr(item, "previous", None),
                )
            )
        return tuple(events)
