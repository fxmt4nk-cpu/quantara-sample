#!/usr/bin/env python3
"""Deep Institutional Historical Data Ingestion & Parquet Archiver for Quantara.

Fetches multi-year institutional tick-derived candle datasets (M5, M15, H1, D1)
via Dukascopy institutional Swiss feed, seamlessly merges with existing clean archives,
deduplicates on bar timestamps, and enforces canonical Quantara Parquet schemas (ADR-12/14).
"""

from __future__ import annotations

import argparse
import json
import logging
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("deep_ingest")

SCHEMA = pa.schema([
    ("bar_start_ns", pa.int64()),
    ("bar_end_ns", pa.int64()),
    ("open", pa.string()),
    ("high", pa.string()),
    ("low", pa.string()),
    ("close", pa.string()),
    ("volume", pa.string()),
])

# Canonical symbols mapped to dukascopy instruments
SYMBOL_MAP = [
    ("EUR/USD", "eurusd", "eur_usd"),
    ("GBP/USD", "gbpusd", "gbp_usd"),
    ("USD/JPY", "usdjpy", "usd_jpy"),
    ("XAU/USD", "xauusd", "xau_usd"),
    ("BTC/USD", "btcusd", "btc_usd"),
]

# Timeframe mapping (dukascopy_tf, canonical_tf_name, duration_sec)
TIMEFRAME_MAP = {
    "15m": ("m15", "15m", 15 * 60),
    "5m": ("m5", "5m", 5 * 60),
    "1h": ("h1", "1h", 60 * 60),
    "1d": ("d1", "1d", 24 * 60 * 60),
}


def download_dukascopy(
    instrument: str,
    timeframe: str,
    from_date: str,
    to_date: str,
    tmp_dir: Path,
) -> list[dict[str, Any]]:
    """Download historical JSON data using dukascopy-node CLI."""
    cmd = [
        "npx",
        "-y",
        "dukascopy-node",
        "-i",
        instrument,
        "-from",
        from_date,
        "-to",
        to_date,
        "-t",
        timeframe,
        "-f",
        "json",
        "-v",
        "-s",
        "--directory",
        str(tmp_dir),
    ]
    logger.info("Executing Dukascopy download: %s %s [%s -> %s]...", instrument, timeframe, from_date, to_date)
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        logger.warning("Download command exited with code %d: %s", proc.returncode, proc.stderr[:300])

    # Find the resulting JSON file in tmp_dir
    json_files = list(tmp_dir.glob(f"{instrument}-{timeframe}-*.json"))
    if not json_files:
        logger.error("No JSON output file found for %s %s in %s", instrument, timeframe, tmp_dir)
        return []

    target_file = json_files[0]
    try:
        data = json.loads(target_file.read_text(encoding="utf-8"))
        logger.info("Successfully loaded %d candles from %s", len(data), target_file.name)
        target_file.unlink(missing_ok=True)
        return data
    except Exception as exc:
        logger.error("Failed to read JSON %s: %s", target_file, exc)
        return []


def load_existing_records(file_path: Path) -> dict[int, dict[str, Any]]:
    """Load existing Parquet records indexed by bar_start_ns."""
    if not file_path.exists():
        return {}
    try:
        table = pq.read_table(file_path)
        records: dict[int, dict[str, Any]] = {}
        df = table.to_pandas()
        for _, row in df.iterrows():
            start_ns = int(row["bar_start_ns"])
            records[start_ns] = {
                "bar_start_ns": start_ns,
                "bar_end_ns": int(row["bar_end_ns"]),
                "open": str(row["open"]),
                "high": str(row["high"]),
                "low": str(row["low"]),
                "close": str(row["close"]),
                "volume": str(row["volume"]),
            }
        logger.info("Found %d existing records in %s", len(records), file_path.name)
        return records
    except Exception as exc:
        logger.warning("Could not read existing %s: %s", file_path, exc)
        return {}


def ingest_instrument(
    symbol_display: str,
    instrument: str,
    clean_sym: str,
    timeframe_key: str,
    from_date: str,
    to_date: str,
    output_dir: Path,
) -> Path | None:
    """Ingest, merge, and save deep historical Parquet dataset."""
    dukas_tf, tf_name, step_sec = TIMEFRAME_MAP[timeframe_key]
    out_file = output_dir / f"{clean_sym}_{tf_name}.parquet"

    with tempfile.TemporaryDirectory() as tmp_dir:
        raw_candles = download_dukascopy(instrument, dukas_tf, from_date, to_date, Path(tmp_dir))
        if not raw_candles:
            logger.warning("No candles received for %s (%s)", symbol_display, tf_name)
            return None

        # Load existing clean records to preserve what we had
        merged_records = load_existing_records(out_file)

        # Merge incoming candles
        step_ns = step_sec * 1_000_000_000
        for bar in raw_candles:
            # dukascopy timestamps are milliseconds
            ts_ms = int(bar["timestamp"])
            start_ns = ts_ms * 1_000_000
            end_ns = start_ns + step_ns

            # Enforce clean exact Decimal strings
            merged_records[start_ns] = {
                "bar_start_ns": start_ns,
                "bar_end_ns": end_ns,
                "open": str(Decimal(str(bar["open"]))),
                "high": str(Decimal(str(bar["high"]))),
                "low": str(Decimal(str(bar["low"]))),
                "close": str(Decimal(str(bar["close"]))),
                "volume": str(Decimal(str(bar.get("volume", 0.0)))),
            }

        # Sort chronologically by start timestamp
        sorted_keys = sorted(merged_records.keys())
        sorted_records = [merged_records[k] for k in sorted_keys]

        # Convert to Arrow Table
        data_dict = {
            "bar_start_ns": [r["bar_start_ns"] for r in sorted_records],
            "bar_end_ns": [r["bar_end_ns"] for r in sorted_records],
            "open": [r["open"] for r in sorted_records],
            "high": [r["high"] for r in sorted_records],
            "low": [r["low"] for r in sorted_records],
            "close": [r["close"] for r in sorted_records],
            "volume": [r["volume"] for r in sorted_records],
        }
        table = pa.Table.from_pydict(data_dict, schema=SCHEMA)
        pq.write_table(table, out_file, compression="zstd")

        first_dt = datetime.fromtimestamp(sorted_keys[0] / 1e9, tz=UTC).strftime("%Y-%m-%d")
        last_dt = datetime.fromtimestamp(sorted_keys[-1] / 1e9, tz=UTC).strftime("%Y-%m-%d")
        logger.info(
            "✓ ARCHIVED %s %s -> %s (%d total candles, span %s to %s, %.1f KB)",
            symbol_display,
            tf_name,
            out_file.name,
            len(sorted_records),
            first_dt,
            last_dt,
            out_file.stat().st_size / 1024,
        )
        return out_file


def main() -> None:
    parser = argparse.ArgumentParser(description="Deep Historical Parquet Ingestor for Quantara")
    parser.add_argument("--out", default="data/historical", help="Output directory for Parquet archives")
    parser.add_argument("--symbols", nargs="+", default=["eurusd", "xauusd", "gbpusd", "usdjpy", "btcusd"], help="Instruments to fetch")
    parser.add_argument("--timeframes", nargs="+", default=["15m", "1h"], help="Timeframes to fetch (15m, 5m, 1h, 1d)")
    parser.add_argument("--from-date", default="2025-01-01", help="Start date (YYYY-MM-DD)")
    parser.add_argument("--to-date", default="2026-11-01", help="End date (YYYY-MM-DD)")
    args = parser.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    logger.info("=== STARTING DEEP HISTORICAL INGESTION [%s to %s] ===", args.from_date, args.to_date)
    for sym_disp, inst, clean in SYMBOL_MAP:
        if inst not in args.symbols and clean not in args.symbols:
            continue
        for tf in args.timeframes:
            try:
                ingest_instrument(sym_disp, inst, clean, tf, args.from_date, args.to_date, out_dir)
            except Exception as exc:
                logger.error("Failed ingesting %s %s: %s", inst, tf, exc)

    logger.info("=== HISTORICAL INGESTION COMPLETE ===")


if __name__ == "__main__":
    main()
