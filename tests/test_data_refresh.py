"""Unit tests for institutional market data refresh service, ADR-14 closed-bar causality, and SOL ban."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pyarrow.parquet as pq  # type: ignore[import-untyped]
import pytest

from quantara.factory.data_refresh import (
    BridgeUnavailableError,
    detect_candle_gaps,
    fetch_bridge_candles,
    normalize_symbol_name,
    refresh_symbol_history,
)


def test_normalize_symbol_name_and_sol_ban() -> None:
    bridge_sym, prefix = normalize_symbol_name("EUR/USD")
    assert bridge_sym == "EURUSD"
    assert prefix == "eur_usd"

    bridge_sym, prefix = normalize_symbol_name("XAU_USD")
    assert bridge_sym == "XAUUSD"
    assert prefix == "xau_usd"

    # Absolute SOL ban check
    for banned in ("SOL", "SOL/USD", "SOLUSDT", "sol_usd"):
        with pytest.raises(ValueError, match="banned"):
            normalize_symbol_name(banned)


def test_detect_candle_gaps_normal_vs_abnormal() -> None:
    # 15m timeframe: 900 seconds
    base_t = datetime(2026, 11, 17, 10, 0, tzinfo=UTC)  # Tuesday

    bars: list[dict[str, object]] = []
    # 5 continuous bars
    for i in range(5):
        st = base_t + timedelta(minutes=15 * i)
        et = st + timedelta(minutes=15)
        bars.append({
            "bar_start_ns": int(st.timestamp() * 1_000_000_000),
            "bar_end_ns": int(et.timestamp() * 1_000_000_000),
        })

    # Continuous bars: 0 gaps
    gaps = detect_candle_gaps(bars, timeframe_seconds=900, is_crypto=False, max_gap_bars=3)
    assert len(gaps) == 0

    # Inject an abnormal gap during Tuesday trading (missing 6 bars = 90 min)
    next_st = base_t + timedelta(minutes=15 * 11)
    next_et = next_st + timedelta(minutes=15)
    bars.append({
        "bar_start_ns": int(next_st.timestamp() * 1_000_000_000),
        "bar_end_ns": int(next_et.timestamp() * 1_000_000_000),
    })

    gaps = detect_candle_gaps(bars, timeframe_seconds=900, is_crypto=False, max_gap_bars=3)
    assert len(gaps) == 1
    assert gaps[0]["missing_bars"] == 6


def test_detect_candle_gaps_ignores_forex_weekend_closure() -> None:
    # Friday 21:45 UTC to Sunday 22:00 UTC
    fri_close_st = datetime(2026, 11, 20, 21, 45, tzinfo=UTC)
    fri_close_et = datetime(2026, 11, 20, 22, 0, tzinfo=UTC)

    sun_open_st = datetime(2026, 11, 22, 22, 0, tzinfo=UTC)
    sun_open_et = datetime(2026, 11, 22, 22, 15, tzinfo=UTC)

    bars = [
        {
            "bar_start_ns": int(fri_close_st.timestamp() * 1_000_000_000),
            "bar_end_ns": int(fri_close_et.timestamp() * 1_000_000_000),
        },
        {
            "bar_start_ns": int(sun_open_st.timestamp() * 1_000_000_000),
            "bar_end_ns": int(sun_open_et.timestamp() * 1_000_000_000),
        },
    ]

    # Forex weekend gap should be ignored
    gaps = detect_candle_gaps(bars, timeframe_seconds=900, is_crypto=False, max_gap_bars=3)
    assert len(gaps) == 0

    # For Crypto, weekend gap IS abnormal
    crypto_gaps = detect_candle_gaps(bars, timeframe_seconds=900, is_crypto=True, max_gap_bars=3)
    assert len(crypto_gaps) == 1


def test_fetch_bridge_candles_raises_when_bridge_unavailable() -> None:
    with pytest.raises(BridgeUnavailableError, match="Failed to connect to MT5 Bridge"):
        fetch_bridge_candles("http://127.0.0.1:59999", "EUR/USD", "15m", timeout=1)


def test_refresh_symbol_history_appends_and_deduplicates(tmp_path: Path) -> None:
    ref_now = datetime(2026, 11, 18, 14, 0, tzinfo=UTC)
    t0 = ref_now - timedelta(hours=2)

    # Mock raw candles returned by bridge (tuple of 7 elements)
    mock_raw: list[list[object]] = []
    for i in range(5):
        st = t0 + timedelta(minutes=15 * i)
        et = st + timedelta(minutes=15)
        st_ms = int(st.timestamp() * 1000)
        et_ms = int(et.timestamp() * 1000) - 1
        mock_raw.append([st_ms, "1.1000", "1.1010", "1.0990", "1.1005", "100", et_ms])

    with patch("quantara.factory.data_refresh.fetch_bridge_candles", return_value=mock_raw):
        res = refresh_symbol_history(
            symbol="EUR/USD",
            timeframe="15m",
            output_dir=tmp_path,
            base_url="http://mock-bridge:8001",
            reference_now=ref_now,
        )
        assert res.total_bars == 5
        assert res.new_bars_appended == 5
        assert res.output_path.exists()
        assert len(res.checksum) == 64

        # Verify Parquet table
        table = pq.read_table(res.output_path)
        assert len(table) == 5

        # Run refresh again with 2 overlapping bars and 2 new bars
        mock_raw_2: list[list[object]] = mock_raw[3:].copy()  # bars 3 and 4
        for i in range(5, 7):
            st = t0 + timedelta(minutes=15 * i)
            et = st + timedelta(minutes=15)
            st_ms = int(st.timestamp() * 1000)
            et_ms = int(et.timestamp() * 1000) - 1
            mock_raw_2.append([st_ms, "1.1005", "1.1020", "1.1000", "1.1015", "120", et_ms])

        with patch("quantara.factory.data_refresh.fetch_bridge_candles", return_value=mock_raw_2):
            res2 = refresh_symbol_history(
                symbol="EUR/USD",
                timeframe="15m",
                output_dir=tmp_path,
                base_url="http://mock-bridge:8001",
                reference_now=ref_now,
            )
            # Total should be 7 bars (5 original + 2 new appended)
            assert res2.total_bars == 7
            assert res2.new_bars_appended == 2


def test_refresh_symbol_history_discards_forming_unclosed_bars(tmp_path: Path) -> None:
    ref_now = datetime(2026, 11, 18, 14, 0, tzinfo=UTC)
    t_past = ref_now - timedelta(minutes=15)
    t_future = ref_now + timedelta(hours=3)  # Strictly future even after MT5 UTC+2 conversion

    mock_raw = [
        # Closed bar: ended 14:00
        [
            int(t_past.timestamp() * 1000),
            "1.1000",
            "1.1010",
            "1.0990",
            "1.1005",
            "100",
            int(ref_now.timestamp() * 1000),
        ],
        # Forming bar: ends in future after UTC conversion
        [
            int((t_future - timedelta(minutes=15)).timestamp() * 1000),
            "1.1005",
            "1.1020",
            "1.1000",
            "1.1015",
            "50",
            int(t_future.timestamp() * 1000),
        ],
    ]

    with patch("quantara.factory.data_refresh.fetch_bridge_candles", return_value=mock_raw):
        res = refresh_symbol_history(
            symbol="EUR/USD",
            timeframe="15m",
            output_dir=tmp_path,
            base_url="http://mock-bridge:8001",
            reference_now=ref_now,
        )
        assert res.total_bars == 1  # Only closed bar retained
