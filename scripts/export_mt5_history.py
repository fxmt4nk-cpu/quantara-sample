#!/usr/bin/env python3
"""Export up to 100,000 historical bars per symbol/timeframe from MT5 Bridge into Parquet.

Formats data identically to Quantara canonical Historical Parquet archives.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("mt5_exporter")

SYMBOLS = [
    ("XAUUSD", "xau_usd"),
    ("EURUSD", "eur_usd"),
    ("GBPUSD", "gbp_usd"),
    ("USDJPY", "usd_jpy"),
    ("BTCUSD", "btc_usd"),
]

TIMEFRAMES = [
    ("M1", "1m"),
    ("M5", "5m"),
    ("M15", "15m"),
    ("M30", "30m"),
    ("H1", "1h"),
    ("H4", "4h"),
    ("D1", "1d"),
]

SCHEMA = pa.schema([
    ("bar_start_ns", pa.int64()),
    ("bar_end_ns", pa.int64()),
    ("open", pa.string()),
    ("high", pa.string()),
    ("low", pa.string()),
    ("close", pa.string()),
    ("volume", pa.string()),
])


def export_history(
    base_url: str = "http://127.0.0.1:8001",
    output_dir: str = "data/historical",
    count: int = 100000,
    skip_existing: bool = False,
) -> None:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    total_tasks = len(SYMBOLS) * len(TIMEFRAMES)
    current = 0

    logger.info("Starting historical export for %d shards (max %d bars/shard)", total_tasks, count)

    for mt5_sym, clean_sym in SYMBOLS:
        for tf_param, tf_name in TIMEFRAMES:
            current += 1
            file_path = out / f"{clean_sym}_{tf_name}.parquet"

            if skip_existing and file_path.exists():
                try:
                    meta = pq.read_metadata(file_path)
                    # Complete if >= 99,990 bars OR higher timeframe with full broker history
                    is_complete = meta.num_rows >= (count - 10) or (
                        tf_name in ("1h", "4h", "1d") and meta.num_rows >= 2000
                    )
                    if is_complete:
                        logger.info(
                            "[%d/%d] Skipping %s (already complete, %d bars)",
                            current,
                            total_tasks,
                            file_path.name,
                            meta.num_rows,
                        )
                        continue
                except Exception:
                    pass

            url = f"{base_url}/candles/{mt5_sym}?timeframe={tf_param}&count={count}"

            logger.info("[%d/%d] Fetching %s (%s)...", current, total_tasks, mt5_sym, tf_param)
            t0 = time.time()

            try:
                headers = {"User-Agent": "Quantara-History-Exporter"}
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=120) as resp:
                    raw_data = json.loads(resp.read().decode("utf-8"))

                if not raw_data:
                    logger.warning("Empty response for %s %s", mt5_sym, tf_param)
                    continue

                n_bars = len(raw_data)
                start_dt = datetime.fromtimestamp(raw_data[0][0] / 1000, tz=UTC)
                end_dt = datetime.fromtimestamp(raw_data[-1][0] / 1000, tz=UTC)

                data = {
                    "bar_start_ns": [int(r[0]) * 1_000_000 for r in raw_data],
                    "bar_end_ns": [int(r[6]) * 1_000_000 for r in raw_data],
                    "open": [str(r[1]) for r in raw_data],
                    "high": [str(r[2]) for r in raw_data],
                    "low": [str(r[3]) for r in raw_data],
                    "close": [str(r[4]) for r in raw_data],
                    "volume": [str(r[5]) for r in raw_data],
                }

                table = pa.Table.from_pydict(data, schema=SCHEMA)
                pq.write_table(table, file_path, compression="snappy")

                elapsed = time.time() - t0
                logger.info(
                    "✓ Saved %d bars -> %s (span: %s to %s, %.1fs)",
                    n_bars,
                    file_path.name,
                    start_dt.strftime("%Y-%m-%d"),
                    end_dt.strftime("%Y-%m-%d"),
                    elapsed,
                )

            except Exception as exc:
                logger.error("✗ Failed to export %s %s: %s", mt5_sym, tf_param, exc)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Export MT5 historical candles into Parquet")
    parser.add_argument("--url", default="http://127.0.0.1:8001", help="MT5 Bridge base URL")
    parser.add_argument("--out", default="data/historical", help="Output directory")
    parser.add_argument("--count", type=int, default=100000, help="Max candle count per shard")
    parser.add_argument(
        "--skip-existing", action="store_true", help="Skip shards that already exist"
    )

    args = parser.parse_args()
    export_history(
        base_url=args.url,
        output_dir=args.out,
        count=args.count,
        skip_existing=args.skip_existing,
    )
