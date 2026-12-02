"""Unit tests for News Shield Pre-News Protocol (Question 4)."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
import pytest

from quantara.trading.news_guard import EconomicEvent, NewsCalendarGuard


def test_normal_operations_on_non_news_day() -> None:
    guard = NewsCalendarGuard()
    now = datetime(2026, 11, 18, 14, 0, tzinfo=UTC)

    # No news scheduled -> 100% undisturbed operations
    action = guard.evaluate_pre_news_position_shield("EURUSD", Decimal("-15.00"), now)
    assert action == "HOLD"

    action = guard.evaluate_pre_news_position_shield("EURUSD", Decimal("45.00"), now)
    assert action == "HOLD"


def test_pre_news_shield_actions_on_news_day() -> None:
    now = datetime(2026, 11, 18, 14, 25, tzinfo=UTC) # 5 mins before 14:30 US CPI
    event = EconomicEvent(
        event_id="cpi-1",
        name="US CPI YoY",
        currency="USD",
        impact="HIGH",
        event_time=datetime(2026, 11, 18, 14, 30, tzinfo=UTC),
    )
    guard = NewsCalendarGuard(events=[event], blackout_minutes_before=15, blackout_minutes_after=15)

    # 1. Floating loss -> Cut pre-news to preserve capital
    loss_action = guard.evaluate_pre_news_position_shield("EURUSD", Decimal("-22.50"), now)
    assert loss_action == "CLOSE_PRE_NEWS"

    # 2. Floating flat/breakeven -> Cut pre-news
    flat_action = guard.evaluate_pre_news_position_shield("EURUSD", Decimal("0.00"), now)
    assert flat_action == "CLOSE_PRE_NEWS"

    # 3. Floating strong profit -> Lock Breakeven
    profit_action = guard.evaluate_pre_news_position_shield("EURUSD", Decimal("85.00"), now)
    assert profit_action == "LOCK_BREAKEVEN"

    # 4. Unrelated currency (e.g. AUDJPY when USD event is on) -> undisturbed
    unrelated_action = guard.evaluate_pre_news_position_shield("AUDJPY", Decimal("-10.00"), now)
    assert unrelated_action == "HOLD"
