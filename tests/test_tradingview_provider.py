"""Unit tests for TradingView market data ingestion and global screener provider."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest

from quantara.ingestion.providers.tradingview import ScreenerItem, TradingViewProvider


@pytest.fixture
def sample_raw_candles() -> list[dict[str, object]]:
    return [
        {
            "time": 1793292300,
            "open": 1.1163,
            "high": 1.11645,
            "low": 1.11591,
            "close": 1.11636,
            "volume": 1357,
        },
        {
            "time": 1793293200,
            "open": 1.11636,
            "high": 1.11699,
            "low": 1.11634,
            "close": 1.1166,
            "volume": 1794,
        },
    ]


@pytest.fixture
def sample_screener_json() -> str:
    import json

    data = {
        "total_count": 2,
        "market": "forex",
        "results": [
            {
                "symbol": "OANDA:EURUSD",
                "name": "EURUSD",
                "close": 1.1168,
                "change_pct": 0.85,
                "volume": 150000,
                "rsi": 62.5,
                "macd": 0.0012,
            },
            {
                "symbol": "OANDA:GBPUSD",
                "name": "GBPUSD",
                "close": 1.3350,
                "change_pct": 0.20,
                "volume": 90000,
                "rsi": 48.0,
                "macd": -0.0005,
            },
        ],
    }
    return json.dumps(data)


def test_screener_item_to_dict() -> None:
    item = ScreenerItem(
        symbol="OANDA:EURUSD",
        name="EURUSD",
        close=Decimal("1.1168"),
        change_pct=Decimal("0.85"),
        volume=Decimal("150000"),
        rsi=Decimal("62.5"),
        macd=Decimal("0.0012"),
    )
    d = item.to_dict()
    assert d["symbol"] == "OANDA:EURUSD"
    assert d["close"] == "1.1168"
    assert d["change_pct"] == "0.85"
    assert d["rsi"] == "62.5"


def test_tradingview_fetch_candles_mocked(sample_raw_candles: list[dict[str, object]]) -> None:
    provider = TradingViewProvider()
    with patch.object(provider, "fetch_raw_candles", return_value=sample_raw_candles):
        candles = provider.fetch_candles("OANDA:EURUSD", timeframe="15", count=2)
        assert len(candles) == 2
        assert candles[0].open == Decimal("1.1163")
        assert candles[0].high == Decimal("1.11645")
        assert candles[0].close == Decimal("1.11636")
        assert candles[0].volume == Decimal("1357")
        assert candles[1].close == Decimal("1.1166")


def test_tradingview_save_to_parquet(
    sample_raw_candles: list[dict[str, object]], tmp_path: Path
) -> None:
    import pyarrow.parquet as pq

    provider = TradingViewProvider()
    with patch.object(provider, "fetch_raw_candles", return_value=sample_raw_candles):
        parquet_file = provider.save_to_parquet(
            "OANDA:EURUSD",
            timeframe="15",
            count=2,
            output_dir=tmp_path,
        )
        assert parquet_file.exists()
        table = pq.read_table(parquet_file)
        assert len(table) == 2
        assert "open" in table.column_names
        assert "close" in table.column_names
        assert table["close"][0].as_py() == "1.11636"


def test_tradingview_get_screener_and_high_momentum(sample_screener_json: str) -> None:
    provider = TradingViewProvider()
    with patch.object(provider, "_run_node_command", return_value=sample_screener_json):
        items = provider.get_screener(market="forex", limit=2)
        assert len(items) == 2
        assert items[0].symbol == "OANDA:EURUSD"
        assert items[0].change_pct == Decimal("0.85")
        assert items[0].rsi == Decimal("62.5")

        momentum = provider.get_high_momentum_universe(
            market="forex", limit=1, min_rsi=55.0, min_change_pct=0.5
        )
        assert len(momentum) == 1
        assert momentum[0].symbol == "OANDA:EURUSD"
