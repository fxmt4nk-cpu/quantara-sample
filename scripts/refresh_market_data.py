#!/usr/bin/env python3
"""CLI utility to refresh local institutional Parquet market data via read-only MT5 Bridge.

Enforces ADR-14 closed-bar causality, absolute SOL ban, and generates SHA-256 digests.
"""

from __future__ import annotations

import argparse
import logging
import sys

from quantara.factory.data_refresh import (
    BridgeUnavailableError,
    refresh_symbol_history,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("quantara.refresh_market_data")

ALLOWED_UNIVERSE: list[str] = [
    "EUR/USD",
    "GBP/USD",
    "USD/JPY",
    "AUD/USD",
    "USD/CAD",
    "XAU/USD",
    "BTC/USD",
    "ETH/USD",
]


def main() -> int:
    parser = argparse.ArgumentParser(description="Refresh institutional market data Parquet archives")
    parser.add_argument("--symbol", help="Instrument symbol (e.g. EUR/USD, XAU/USD)")
    parser.add_argument("--all-symbols", action="store_true", help="Refresh all supported instruments")
    parser.add_argument("--timeframe", default="15m", help="Candle timeframe (e.g. 15m, 1h, 5m)")
    parser.add_argument("--count", type=int, default=100000, help="Number of bars to fetch")
    parser.add_argument("--out", default="data/historical", help="Output directory for Parquet archives")
    parser.add_argument("--bridge-url", default=None, help="Bridge base URL (default auto-probes 8002/8001)")

    args = parser.parse_args()

    symbols_to_refresh: list[str] = []
    if args.all_symbols:
        symbols_to_refresh = list(ALLOWED_UNIVERSE)
    elif args.symbol:
        symbols_to_refresh = [args.symbol]
    else:
        parser.error("Must specify either --symbol or --all-symbols")

    success_count = 0
    fail_count = 0

    for sym in symbols_to_refresh:
        logger.info("Starting refresh for %s (%s)...", sym, args.timeframe)
        try:
            res = refresh_symbol_history(
                symbol=sym,
                timeframe=args.timeframe,
                output_dir=args.out,
                base_url=args.bridge_url,
                count=args.count,
            )
            logger.info(
                "✓ Refreshed %s %s: %d total bars (+%d new), span %s -> %s, sha256: %s...%s",
                res.symbol,
                res.timeframe,
                res.total_bars,
                res.new_bars_appended,
                res.start_time.strftime("%Y-%m-%d"),
                res.end_time.strftime("%Y-%m-%d %H:%M"),
                res.checksum[:8],
                res.checksum[-8:],
            )
            if res.gaps_detected:
                logger.warning("  Detected %d abnormal gaps during open market hours!", len(res.gaps_detected))
            success_count += 1
        except BridgeUnavailableError as b_err:
            logger.error("✗ Bridge unavailable for %s: %s", sym, b_err)
            fail_count += 1
        except Exception as exc:
            logger.error("✗ Failed to refresh %s: %s", sym, exc)
            fail_count += 1

    logger.info("Refresh complete: %d succeeded, %d failed", success_count, fail_count)
    return 0 if fail_count == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
