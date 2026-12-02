"""Unit tests for Alpha Factory market data freshness, calendar awareness, and training span validation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest

from quantara.factory.data_feed import (
    DataStalenessError,
    InsufficientHistoryError,
    check_data_freshness,
    check_training_history_span,
    load_market_candles,
)
from quantara.market_data import NormalizedCandle, Timeframe, VolumeUnit


def _create_mock_candle_series(
    start_time: datetime,
    count: int = 100,
    interval_minutes: int = 15,
) -> list[NormalizedCandle]:
    """Helper to create synthetic candles with specific timestamps."""
    candles: list[NormalizedCandle] = []
    price = Decimal("1.1000")

    for i in range(count):
        bar_start = start_time + timedelta(minutes=interval_minutes * i)
        bar_end = bar_start + timedelta(minutes=interval_minutes)
        c = NormalizedCandle(
            instrument_id=uuid4(),
            specification_id=uuid4(),
            source_id=uuid4(),
            mapping_id=uuid4(),
            run_id=uuid4(),
            timeframe=Timeframe.M15,
            bar_start_ns=int(bar_start.timestamp() * 1_000_000_000),
            bar_end_ns=int(bar_end.timestamp() * 1_000_000_000),
            open=price,
            high=price + Decimal("0.0010"),
            low=price - Decimal("0.0010"),
            close=price + Decimal("0.0002"),
            volume=Decimal("500"),
            volume_unit=VolumeUnit.CONTRACT,
            availability_time=bar_end,
            ingestion_time=bar_end,
        )
        candles.append(c)
    return candles


def test_data_freshness_passes_for_recent_candles() -> None:
    now = datetime(2026, 11, 18, 14, 0, tzinfo=UTC)  # Wednesday
    start = now - timedelta(hours=10)
    candles = _create_mock_candle_series(start, count=40, interval_minutes=15)

    is_fresh, age_days, msg = check_data_freshness(
        candles, symbol="EUR/USD", max_stale_days=3, reference_time=now
    )
    assert is_fresh is True
    assert age_days < 1.0
    assert "fresh" in msg.lower()


def test_data_freshness_fails_for_stale_candles_during_trading_week() -> None:
    now = datetime(2026, 11, 18, 14, 0, tzinfo=UTC)  # Wednesday
    start = now - timedelta(days=10)  # 10 days old
    candles = _create_mock_candle_series(start, count=40, interval_minutes=15)

    is_fresh, age_days, msg = check_data_freshness(
        candles, symbol="EUR/USD", max_stale_days=3, reference_time=now
    )
    assert is_fresh is False
    assert age_days > 3.0
    assert "stale" in msg.lower()


def test_data_freshness_weekend_calendar_awareness_forex() -> None:
    # Saturday afternoon: markets closed
    saturday_now = datetime(2026, 11, 21, 16, 0, tzinfo=UTC)
    # Friday night close at 21:45 UTC
    friday_close_start = datetime(2026, 11, 20, 21, 45, tzinfo=UTC)
    candles = _create_mock_candle_series(friday_close_start, count=1, interval_minutes=15)

    is_fresh, age_days, msg = check_data_freshness(
        candles, symbol="EUR/USD", max_stale_days=3, reference_time=saturday_now
    )
    assert is_fresh is True
    assert "weekend" in msg.lower()


def test_data_freshness_crypto_evaluated_continuously() -> None:
    # Saturday afternoon: crypto trades 24/7
    saturday_now = datetime(2026, 11, 21, 16, 0, tzinfo=UTC)
    # 5 days old crypto bar
    stale_start = saturday_now - timedelta(days=5)
    candles = _create_mock_candle_series(stale_start, count=4, interval_minutes=15)

    is_fresh, age_days, msg = check_data_freshness(
        candles, symbol="BTC/USD", max_stale_days=3, reference_time=saturday_now
    )
    assert is_fresh is False
    assert age_days >= 4.0
    assert "crypto" in msg.lower()


def test_load_market_candles_raises_staleness_error_when_stale_and_not_allowed(
    tmp_path: Path,
) -> None:
    # Mock candle list that is 10 days stale
    now = datetime(2026, 11, 18, 14, 0, tzinfo=UTC)
    start = now - timedelta(days=10)
    mock_candles = _create_mock_candle_series(start, count=100, interval_minutes=15)

    with (
        patch("quantara.factory.data_feed._generate_synthetic_candles", return_value=mock_candles),
        pytest.raises(DataStalenessError, match="stale"),
    ):
        load_market_candles(
            symbol="EUR/USD",
            count=100,
            allow_synthetic=True,
            max_stale_days=3,
            allow_stale_data=False,
            data_dir=tmp_path,
        )


def test_load_market_candles_allows_stale_data_when_explicitly_flagged() -> None:
    now = datetime(2026, 11, 18, 14, 0, tzinfo=UTC)
    start = now - timedelta(days=10)
    mock_candles = _create_mock_candle_series(start, count=100, interval_minutes=15)

    with patch("quantara.factory.data_feed._generate_synthetic_candles", return_value=mock_candles):
        train, holdout = load_market_candles(
            symbol="EUR/USD",
            count=100,
            allow_synthetic=True,
            max_stale_days=3,
            allow_stale_data=True,
        )
        assert len(train) > 0
        assert len(holdout) > 0


def test_check_training_history_span_validation() -> None:
    start = datetime(2025, 1, 1, 0, 0, tzinfo=UTC)
    # 50 days of history
    short_candles = _create_mock_candle_series(start, count=50, interval_minutes=1440)  # 50 daily bars

    # M15 requires 365 days
    is_suff, actual_d, req_d = check_training_history_span(short_candles, Timeframe.M15, "EUR/USD")
    assert is_suff is False
    assert actual_d < 60.0
    assert req_d == 365.0

    # 400 days of history
    long_candles = _create_mock_candle_series(start, count=400, interval_minutes=1440)
    is_suff_long, actual_long, req_long = check_training_history_span(long_candles, Timeframe.M15, "EUR/USD")
    assert is_suff_long is True
    assert actual_long >= 365.0


def test_load_market_candles_enforces_min_span() -> None:
    start = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    # 30 days of 15m candles
    short_candles = _create_mock_candle_series(start, count=2880, interval_minutes=15)  # 30 days

    with (
        patch("quantara.factory.data_feed._generate_synthetic_candles", return_value=short_candles),
        pytest.raises(InsufficientHistoryError, match="Insufficient historical data span"),
    ):
        load_market_candles(
            symbol="EUR/USD",
            count=2880,
            allow_synthetic=True,
            allow_stale_data=True,
            timeframe=Timeframe.M15,
            enforce_min_span=True,
        )


def test_tool_bridge_catches_insufficient_history_and_returns_data_error() -> None:
    from quantara.factory.tool_bridge import AlphaFactoryToolBridge

    bridge = AlphaFactoryToolBridge()
    with patch(
        "quantara.factory.tool_bridge.load_market_candles",
        side_effect=InsufficientHistoryError("Simulated archive span shortfall"),
    ):
        res = bridge.run_research_cycle(
            symbol="EUR/USD",
            theme_str="LONDON_SWEEP",
            timeframe="15m",
            fast_mode=False,
        )
        assert res["status"] == "failed"
        assert res["outcome_class"] == "DATA_ERROR"
        assert res["verdict"] == "FAILED_INSUFFICIENT_HISTORY"
        assert "INSUFFICIENT_HISTORY" in res["reasons"]
