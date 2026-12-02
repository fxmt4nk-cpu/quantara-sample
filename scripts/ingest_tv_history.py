#!/usr/bin/env python3
"""CLI utility to ingest 5,000+ bar historical Parquet datasets.

Also screens high-momentum market assets via TradingView endpoints.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from quantara.ingestion.providers.tradingview import TradingViewProvider

TARGET_SYMBOLS = [
    ("OANDA:EURUSD", "EUR/USD"),
    ("OANDA:GBPUSD", "GBP/USD"),
    ("OANDA:USDJPY", "USD/JPY"),
    ("OANDA:XAUUSD", "XAU/USD"),
]


def ingest_history(count: int = 5000, output_dir: str = "data/historical") -> None:
    provider = TradingViewProvider()
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    print(f"=== INGESTING {count} BARS ACROSS INSTITUTIONAL FEEDS ===")
    for tv_sym, canon_sym in TARGET_SYMBOLS:
        print(f"Fetching {tv_sym} ({canon_sym})...", end=" ", flush=True)
        try:
            path = provider.save_to_parquet(
                symbol=tv_sym,
                timeframe="15",
                count=count,
                output_dir=out,
                canonical_symbol=canon_sym,
            )
            print(f"✓ Saved -> {path.name}")
        except Exception as exc:
            print(f"✗ Failed: {exc}")


def run_screener(market: str = "forex", limit: int = 15) -> None:
    provider = TradingViewProvider()
    print(f"\n=== TRADINGVIEW GLOBAL SCREENER: {market.upper()} (Top {limit}) ===")

    min_vol = 1_000_000.0 if market == "america" else 0.0
    min_price = 5.0 if market == "america" else 0.0

    items = provider.get_screener(
        market=market,
        limit=limit,
        min_volume=min_vol,
        min_price=min_price,
    )
    if not items:
        print("No items returned from screener.")
        return

    print(f"{'SYMBOL':<20} {'NAME':<12} {'CLOSE':<12} {'CHANGE %':<10} {'RSI':<8} {'MACD':<10}")
    print("-" * 75)
    for it in items:
        rsi_str = f"{it.rsi:.1f}" if it.rsi is not None else "-"
        macd_str = f"{it.macd:.4f}" if it.macd is not None else "-"
        print(
            f"{it.symbol:<20} {it.name:<12} {float(it.close):<12.4f} "
            f"{float(it.change_pct):>+8.2f}% {rsi_str:<8} {macd_str:<10}"
        )


def run_mtf(symbol: str = "FX:EURUSD", market: str = "forex") -> None:
    provider = TradingViewProvider()
    print(f"\n=== TRADINGVIEW MULTI-TIMEFRAME ALIGNMENT: {symbol} ===")
    try:
        summary = provider.get_multi_timeframe_consensus(symbol=symbol, market=market)
        print(f"Symbol:     {summary.symbol} ({summary.exchange})")
        print(f"Alignment:  {summary.alignment}")
        print(f"Score:      {summary.score:+d} / 4")
        print(f"Confidence: {summary.confidence}")
        print(f"Action:     {summary.action}")
        print("\n--- Timeframe Breakdown ---")
        for tf, metrics in summary.timeframes.items():
            bias = metrics.get("bias", "Neutral")
            rsi_val = metrics.get("rsi")
            rsi = f"{float(rsi_val):.1f}" if rsi_val is not None else "-"
            rec = f"{metrics.get('recommendation', 0.0):+.2f}"
            print(f"[{tf:>3}] Bias: {bias:<8} | RSI: {rsi:<5} | Rating: {rec}")
    except Exception as exc:
        print(f"✗ Failed: {exc}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="TradingView Historical Ingestion, Global Screener & Multi-Timeframe Alignment"
    )
    parser.add_argument(
        "--ingest", action="store_true", help="Ingest 5,000+ bar historical Parquet datasets"
    )
    parser.add_argument(
        "--count", type=int, default=5000, help="Number of historical candles to fetch"
    )
    parser.add_argument(
        "--screen", choices=["forex", "crypto", "america"], help="Run global market screener"
    )
    parser.add_argument(
        "--mtf", type=str, help="Run multi-timeframe alignment analysis on a symbol (e.g. FX:EURUSD)"
    )
    parser.add_argument(
        "--market", default="forex", choices=["forex", "crypto", "america"], help="Market classification"
    )
    parser.add_argument(
        "--limit", type=int, default=15, help="Number of screened assets to display"
    )
    parser.add_argument(
        "--out", default="data/historical", help="Output directory for Parquet shards"
    )

    args = parser.parse_args()
    if not args.ingest and not args.screen and not args.mtf:
        parser.print_help()
        sys.exit(1)

    if args.ingest:
        ingest_history(count=args.count, output_dir=args.out)

    if args.screen:
        run_screener(market=args.screen, limit=args.limit)

    if args.mtf:
        run_mtf(symbol=args.mtf, market=args.market)


if __name__ == "__main__":
    main()
