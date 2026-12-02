#!/usr/bin/env python3
"""Audit Parquet coverage for Alpha Factory validation."""

from pathlib import Path

required_symbols = ["xau_usd", "eur_usd", "gbp_usd", "usd_jpy", "btc_usd"]
repo_root = Path(__file__).resolve().parents[1]
parquet_dir = repo_root / "data/historical"

all_present = True
for sym in required_symbols:
    path = parquet_dir / f"{sym}_15m.parquet"
    if path.exists():
        size_kb = path.stat().st_size // 1024
        print(f"✅ {sym}: {path} ({size_kb} KB)")
    else:
        print(f"❌ {sym}: MISSING - run export_mt5_history.py")
        all_present = False

if all_present:
    print("\nAll 5 required institutional Parquet datasets verified.")
else:
    raise SystemExit(1)
