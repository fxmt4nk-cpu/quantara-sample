"""Unit tests for Hybrid A+B Weekend Policy."""

from datetime import UTC, datetime
import pytest

from quantara.backtesting.calendar import should_close_for_weekend


def test_crypto_never_closes_for_weekend() -> None:
    # Friday 21:30 UTC
    fri_night = datetime(2026, 11, 20, 21, 30, tzinfo=UTC)
    assert not should_close_for_weekend(fri_night, "BTCUSD")
    assert not should_close_for_weekend(fri_night, "ETHUSD")
    assert not should_close_for_weekend(fri_night, "BTC/USD")

    # Saturday 12:00 UTC
    sat_noon = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
    assert not should_close_for_weekend(sat_noon, "BTCUSD")


def test_forex_closes_friday_flat_by_default() -> None:
    # Friday 19:30 UTC (Before cutoff)
    fri_before = datetime(2026, 11, 20, 19, 30, tzinfo=UTC)
    assert not should_close_for_weekend(fri_before, "EURUSD")

    # Friday 20:15 UTC (Cutoff window - Option A: exit flat)
    fri_cutoff = datetime(2026, 11, 20, 20, 15, tzinfo=UTC)
    assert should_close_for_weekend(fri_cutoff, "EURUSD")
    assert should_close_for_weekend(fri_cutoff, "XAUUSD")
    assert should_close_for_weekend(fri_cutoff, "GBPUSD")


def test_forex_swing_runner_exception_allowed_over_weekend() -> None:
    # Friday 20:30 UTC - Position is in strong profit with Breakeven stop locked (Option B)
    fri_cutoff = datetime(2026, 11, 20, 20, 30, tzinfo=UTC)
    assert not should_close_for_weekend(
        fri_cutoff,
        "EURUSD",
        is_in_strong_profit=True,
        stop_at_breakeven=True,
    )

    # If in profit but stop is NOT at breakeven -> MUST close
    assert should_close_for_weekend(
        fri_cutoff,
        "EURUSD",
        is_in_strong_profit=True,
        stop_at_breakeven=False,
    )

    # If stop at breakeven but NOT in strong profit -> MUST close
    assert should_close_for_weekend(
        fri_cutoff,
        "EURUSD",
        is_in_strong_profit=False,
        stop_at_breakeven=True,
    )
