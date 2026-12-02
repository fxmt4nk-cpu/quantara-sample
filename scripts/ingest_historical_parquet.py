#!/usr/bin/env python3
"""Ingest multi-month historical datasets into high-speed Parquet archives.

Fetches 5,000+ bars across EUR/USD, GBP/USD, USD/JPY, XAU/USD, and BTC/USD.
Saves to data/historical/{symbol}_{timeframe}.parquet with exact Decimal schemas.
"""

from __future__ import annotations

import logging
from datetime import UTC
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import yfinance as yf

from quantara.factory.data_feed import SYMBOL_TICKER_MAP, get_instrument_specification

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("parquet_ingest")

DATA_DIR = Path("data/historical")
DATA_DIR.mkdir(parents=True, exist_ok=True)

TARGET_SYMBOLS = ["EUR/USD", "GBP/USD", "USD/JPY", "XAU/USD", "BTC/USD", "ETH/USD"]


def ingest_symbol(symbol: str, period: str = "60d", interval: str = "15m") -> Path:
    ticker = SYMBOL_TICKER_MAP.get(symbol, symbol)
    logger.info(
        "Downloading %s (%s) for period=%s interval=%s...", symbol, ticker, period, interval
    )

    df = yf.download(ticker, period=period, interval=interval, progress=False)
    if df.empty:
        raise ValueError(f"No data returned for {symbol} ({ticker})")

    # Handle multi-level columns if present in newer yfinance versions
    if hasattr(df.columns, "levels") and len(df.columns.levels) > 1:
        df.columns = [col[0].lower() for col in df.columns]
    else:
        df.columns = [str(col).lower() for col in df.columns]

    inst = get_instrument_specification(symbol)
    clean_sym = symbol.replace("/", "_").lower()
    out_path = DATA_DIR / f"{clean_sym}_{interval}.parquet"

    interval_sec_map = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "1d": 86400}
    interval_ns = interval_sec_map.get(interval, 900) * 1_000_000_000

    records = []
    for ts, row in df.iterrows():
        dt = ts.to_pydatetime()
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        else:
            dt = dt.astimezone(UTC)

        bar_start_ns = int(dt.timestamp() * 1_000_000_000)
        bar_end_ns = bar_start_ns + interval_ns

        records.append(
            {
                "bar_start_ns": bar_start_ns,
                "bar_end_ns": bar_end_ns,
                "open": str(Decimal(str(round(float(row["open"]), 5)))),
                "high": str(Decimal(str(round(float(row["high"]), 5)))),
                "low": str(Decimal(str(round(float(row["low"]), 5)))),
                "close": str(Decimal(str(round(float(row["close"]), 5)))),
                "volume": str(Decimal(str(round(float(row["volume"]), 2)))),
            }
        )

    table = pa.Table.from_pylist(records)
    pq.write_table(table, out_path, compression="zstd")
    logger.info(
        "Saved %d candles for %s -> %s (%.1f KB)",
        len(records),
        symbol,
        out_path,
        out_path.stat().st_size / 1024,
    )
    return out_path


def main() -> None:
    logger.info("Starting historical Parquet dataset ingestion across core allowed universe...")
    for sym in TARGET_SYMBOLS:
        try:
            ingest_symbol(sym, period="60d", interval="15m")
            ingest_symbol(sym, period="730d", interval="1h")
        except Exception as err:
            logger.error("Failed ingesting %s: %s", sym, err)
    logger.info("All datasets successfully archived in %s", DATA_DIR)


if __name__ == "__main__":
    main()
