#!/usr/bin/env python3
"""Read-only Phase B1 audit: Measure historical Parquet dataset depth, span, gaps, duplicates, and Stage-2 readiness."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

_repo_root = Path(__file__).resolve().parent.parent
_src_dir = _repo_root / "src"
if str(_src_dir) not in sys.path:
    sys.path.insert(0, str(_src_dir))

import pandas as pd  # noqa: E402

from quantara.factory.data_feed import TIMEFRAME_MIN_SPAN_DAYS  # noqa: E402
from quantara.factory.stage2_validator import STAGE2_MIN_CANDLE_COUNT  # noqa: E402

TF_SECONDS = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400,
}

TF_CANON = {
    "1m": "M1",
    "5m": "M5",
    "15m": "M15",
    "30m": "M30",
    "1h": "H1",
    "4h": "H4",
    "1d": "D1",
}


def inspect_parquet_file(path: Path) -> dict:
    """Measure rows, UTC timestamps, span, gaps, duplicates, and Stage-2 sufficiency for one parquet."""
    df = pd.read_parquet(path)
    tf_raw = path.stem.split("_")[-1].lower()
    tf_canon = TF_CANON.get(tf_raw, tf_raw.upper())
    n_rows = int(len(df))
    dups = int(df["bar_start_ns"].duplicated().sum()) if "bar_start_ns" in df.columns else 0
    is_monotonic = bool(df["bar_start_ns"].is_monotonic_increasing) if n_rows > 0 else False

    if n_rows > 0:
        s_ns = int(df["bar_start_ns"].iloc[0])
        e_ns = int(df["bar_end_ns"].iloc[-1])
        first_dt = datetime.fromtimestamp(s_ns / 1e9, tz=UTC)
        last_dt = datetime.fromtimestamp(e_ns / 1e9, tz=UTC)
        total_span_days = max(0.0, (e_ns - s_ns) / (86400.0 * 1e9))
        # Exact 70% slice boundary as used in load_market_candles(holdout_ratio=0.30)
        split_idx = max(1, int(n_rows * 0.7))
        train_end_ns = int(df["bar_end_ns"].iloc[split_idx - 1])
        train_span_days = max(0.0, (train_end_ns - s_ns) / (86400.0 * 1e9))
        utc_sane = bool(
            first_dt.year >= 1970
            and last_dt.year <= 2030
            and (df["bar_end_ns"] > df["bar_start_ns"]).all()
            and is_monotonic
        )
    else:
        first_dt = datetime.fromtimestamp(0, tz=UTC)
        last_dt = first_dt
        total_span_days = 0.0
        train_span_days = 0.0
        utc_sane = False

    step_ns = TF_SECONDS.get(tf_raw, 900) * 1_000_000_000
    diffs = df["bar_start_ns"].diff().dropna() if n_rows > 1 else pd.Series(dtype="int64")
    # Raw bar-to-bar step gaps > 2x bar interval (for FX includes weekend closures; > 3 days flags unexpected outages)
    raw_gaps = int((diffs > step_ns * 2).sum()) if len(diffs) > 0 else 0
    unexpected_long_gaps = int((diffs > 3 * 86400 * 1_000_000_000).sum()) if len(diffs) > 0 else 0

    min_count = STAGE2_MIN_CANDLE_COUNT.get(tf_canon, 0)
    min_span_days = float(TIMEFRAME_MIN_SPAN_DAYS.get(tf_raw, 365))

    count_ok = n_rows >= min_count
    span_ok = train_span_days >= min_span_days
    stage2_ready = count_ok and span_ok and dups == 0 and utc_sane

    return {
        "file": path.name,
        "timeframe": tf_canon,
        "rows": n_rows,
        "first_bar_utc": first_dt.strftime("%Y-%m-%d %H:%M"),
        "last_bar_utc": last_dt.strftime("%Y-%m-%d %H:%M"),
        "total_span_days": round(total_span_days, 1),
        "train_70_span_days": round(train_span_days, 1),
        "raw_gaps_gt_2x_bar": raw_gaps,
        "long_gaps_gt_3d": unexpected_long_gaps,
        "duplicates": dups,
        "utc_monotonic_ok": utc_sane,
        "stage2_min_count": min_count,
        "stage2_min_train_days": int(min_span_days),
        "count_ok": count_ok,
        "span_ok": span_ok,
        "stage2_ready": stage2_ready,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Measure historical Parquet depth for Stage-2 validation")
    parser.add_argument("--date", default=datetime.now(UTC).strftime("%Y-%m-%d"))
    parser.add_argument("--data-dir", default=str(_repo_root / "data" / "historical"))
    parser.add_argument("--out-dir", default=str(_repo_root / "docs" / "audits"))
    args = parser.parse_args()

    data_dir = Path(args.data_dir)
    records = [inspect_parquet_file(p) for p in sorted(data_dir.glob("*.parquet"))]

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    md_path = out_dir / f"data_depth_{args.date}.md"
    json_path = out_dir / f"data_depth_{args.date}.json"

    ready_count = sum(1 for r in records if r["stage2_ready"])
    failed_records = [r for r in records if not r["stage2_ready"]]

    lines = [
        "# Quantara Historical Data Depth & Stage-2 Readiness Audit (Phase B1)",
        "",
        f"**Generated:** {datetime.now(UTC).isoformat()}  ",
        f"**Files Measured:** {len(records)}  ",
        f"**Stage-2 Ready:** {ready_count} / {len(records)}  ",
        f"**Short / Non-Ready:** {len(failed_records)}  ",
        "",
        "> Note: `AUD/USD` and `USD/CAD` currently have **0** historical Parquet files in `data/historical/`.",
        "",
        "## All Historical Parquet Archives",
        "",
        "| File | TF | Rows | First Bar (UTC) | Last Bar (UTC) | Span (d) | 70% Train (d) | Gaps (>2x / >3d) | Dups | UTC OK | Min Rows | Min Train (d) | Stage-2 Ready |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for r in records:
        status = "YES" if r["stage2_ready"] else "**NO**"
        lines.append(
            f"| `{r['file']}` | `{r['timeframe']}` | {r['rows']:,} | {r['first_bar_utc']} | {r['last_bar_utc']} | "
            f"{r['total_span_days']} | {r['train_70_span_days']} | {r['raw_gaps_gt_2x_bar']} / {r['long_gaps_gt_3d']} | "
            f"{r['duplicates']} | {r['utc_monotonic_ok']} | {r['stage2_min_count']:,} | {r['stage2_min_train_days']} | {status} |"
        )
    lines.append("")

    md_path.write_text("\n".join(lines), encoding="utf-8")
    json_path.write_text(json.dumps({"generated_at": datetime.now(UTC).isoformat(), "files": records}, indent=2), encoding="utf-8")
    print(f"Wrote {md_path} ({ready_count}/{len(records)} Stage-2 ready)")


if __name__ == "__main__":
    main()
