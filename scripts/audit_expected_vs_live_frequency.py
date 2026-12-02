#!/usr/bin/env python3
"""Read-only Phase A4 & A5 audit: Expected vs Live signal frequency & Founder-review list.

Computes expected signals per week over up to 1 year of historical closed bars for each
production enrolled strategy, compares against live executions/orders since 2026-11-21,
and compiles the founder-review list of strategies with live losses (no state mutations).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

_repo_root = Path(__file__).resolve().parent.parent
_src_dir = _repo_root / "src"
if str(_src_dir) not in sys.path:
    sys.path.insert(0, str(_src_dir))

import pandas as pd  # noqa: E402
from dotenv import load_dotenv  # noqa: E402
from sqlalchemy import text  # noqa: E402

load_dotenv(_repo_root / ".env")

from quantara.database import create_database_engine  # noqa: E402
from quantara.factory.lifecycle import LifecyclePolicyConfig  # noqa: E402
from quantara.features.cache import prepare_feature_cache  # noqa: E402
from quantara.features.registry import default_registry  # noqa: E402
from quantara.features.series import feature_context  # noqa: E402
from quantara.market_data import NormalizedCandle, Timeframe, VolumeUnit  # noqa: E402
from quantara.strategies.dsl import evaluate_entry_rule  # noqa: E402
from quantara.strategies.spec import classify_strategy_origin, parse_strategy_spec  # noqa: E402
from quantara.trading.coverage import (  # noqa: E402
    compute_spec_warmup_requirements,
)

DEFAULT_ACCOUNT_ID = UUID("a0000000-0000-4000-8000-000000000002")

_TF_ENUM = {
    1: Timeframe.M1,
    5: Timeframe.M5,
    15: Timeframe.M15,
    30: Timeframe.M30,
    60: Timeframe.H1,
    240: Timeframe.H4,
    1440: Timeframe.D1,
}
_TF_PARQUET = {
    1: "1m",
    5: "5m",
    15: "15m",
    30: "30m",
    60: "1h",
    240: "4h",
    1440: "1d",
}


def load_year_candles(data_dir: Path, symbol: str, tf_mins: int) -> tuple[list[NormalizedCandle], float]:
    """Load latest up-to-1-year closed candles from local Parquet archive."""
    sym_slug = symbol.lower().replace("/", "_")
    suffix = _TF_PARQUET.get(tf_mins, "15m")
    pq_path = data_dir / f"{sym_slug}_{suffix}.parquet"
    if not pq_path.exists():
        return [], 0.0

    df = pd.read_parquet(pq_path)
    if df.empty:
        return [], 0.0

    max_end_ns = int(df["bar_end_ns"].iloc[-1])
    one_year_ns = 365 * 86400 * 1_000_000_000
    cutoff_ns = max_end_ns - one_year_ns
    df_slice = df[df["bar_end_ns"] >= cutoff_ns]
    if df_slice.empty:
        df_slice = df

    span_days = max(1.0, (int(df_slice["bar_end_ns"].iloc[-1]) - int(df_slice["bar_start_ns"].iloc[0])) / (86400 * 1e9))
    tf_enum = _TF_ENUM.get(tf_mins, Timeframe.M15)
    inst_id = uuid4()
    spec_id = uuid4()
    src_id = uuid4()
    map_id = uuid4()
    run_id = uuid4()

    candles: list[NormalizedCandle] = []
    for row in df_slice.itertuples(index=False):
        s_ns = int(row.bar_start_ns)
        e_ns = int(row.bar_end_ns)
        dt_end = datetime.fromtimestamp(e_ns / 1e9, tz=UTC)
        candles.append(
            NormalizedCandle(
                instrument_id=inst_id,
                specification_id=spec_id,
                source_id=src_id,
                mapping_id=map_id,
                run_id=run_id,
                timeframe=tf_enum,
                bar_start_ns=s_ns,
                bar_end_ns=e_ns,
                open=Decimal(str(row.open)),
                high=Decimal(str(row.high)),
                low=Decimal(str(row.low)),
                close=Decimal(str(row.close)),
                volume=Decimal(str(row.volume)),
                volume_unit=VolumeUnit.BASE,
                availability_time=dt_end,
                ingestion_time=dt_end,
            )
        )
    return candles, span_days


def main() -> None:
    parser = argparse.ArgumentParser(description="Quantara Read-Only Frequency & Founder-Review Audit (A4/A5)")
    parser.add_argument("--date", default=datetime.now(UTC).strftime("%Y-%m-%d"))
    parser.add_argument("--since", default="2026-11-21T00:00:00+00:00")
    parser.add_argument("--account-id", default=str(DEFAULT_ACCOUNT_ID))
    args = parser.parse_args()

    engine = create_database_engine()
    account_id = UUID(args.account_id)
    since_dt = datetime.fromisoformat(args.since)

    with engine.connect() as conn:
        enrolled_rows = conn.execute(
            text(
                """
                SELECT e.strategy_id, COALESCE(e.origin, p.origin, 'production') AS origin
                FROM trading.enrolled_strategies e
                JOIN registry.promoted_strategies p ON e.strategy_id = p.strategy_id
                WHERE e.account_id = :account_id AND e.active = TRUE
                ORDER BY e.strategy_id
                """
            ),
            {"account_id": account_id},
        ).fetchall()

        live_orders_rows = conn.execute(
            text(
                """
                SELECT o.strategy_id, e.data_mode, e.execution_kind, e.realized_pnl, e.filled_at
                FROM trading.executions e
                JOIN trading.active_orders o ON e.order_id = o.order_id
                WHERE o.account_id = :account_id
                ORDER BY e.filled_at ASC
                """
            ),
            {"account_id": account_id},
        ).fetchall()

    # Aggregate DB execution stats per strategy across LIVE_FEED and HISTORICAL_REPLAY
    live_entries_since: dict[str, int] = defaultdict(int)
    live_exits_since: dict[str, int] = defaultdict(int)
    perf_by_strat: dict[str, dict[str, dict[str, float | int]]] = defaultdict(
        lambda: {
            "LIVE_FEED": {"exits": 0, "wins": 0, "losses": 0, "pnl": 0.0, "entries": 0},
            "HISTORICAL_REPLAY": {"exits": 0, "wins": 0, "losses": 0, "pnl": 0.0, "entries": 0},
        }
    )

    for sid, mode, kind, rpnl, filled_at in live_orders_rows:
        mode_key = "LIVE_FEED" if str(mode) == "LIVE_FEED" else "HISTORICAL_REPLAY"
        kind_u = str(kind or "").upper()
        pnl_f = float(rpnl) if rpnl is not None else 0.0
        is_exit = ("EXIT" in kind_u) or ("STOP_LOSS" in kind_u) or ("TAKE_PROFIT" in kind_u) or ("CLOSED" in kind_u) or (pnl_f != 0.0)
        if not is_exit:
            perf_by_strat[sid][mode_key]["entries"] += 1
            if mode_key == "LIVE_FEED" and filled_at >= since_dt:
                live_entries_since[sid] += 1
        else:
            perf_by_strat[sid][mode_key]["exits"] += 1
            perf_by_strat[sid][mode_key]["pnl"] += pnl_f
            if pnl_f > 0:
                perf_by_strat[sid][mode_key]["wins"] += 1
            elif pnl_f < 0:
                perf_by_strat[sid][mode_key]["losses"] += 1
            if mode_key == "LIVE_FEED" and filled_at >= since_dt:
                live_exits_since[sid] += 1

    specs_dir = _src_dir / "quantara" / "strategies" / "specs"
    data_dir = _repo_root / "data" / "historical"
    reg = default_registry()
    candle_cache: dict[tuple[str, int], tuple[list[NormalizedCandle], float]] = {}

    freq_rows: list[dict] = []
    silent_high_expected: list[dict] = []

    for sid, raw_orig in enrolled_rows:
        if classify_strategy_origin(sid, raw_orig) != "production":
            continue
        sf = specs_dir / f"{sid}.json"
        if not sf.exists():
            sf = specs_dir / "enrolled" / f"{sid}.json"
        if not sf.exists():
            freq_rows.append(
                {
                    "strategy_id": sid,
                    "symbol": None,
                    "timeframe": None,
                    "expected_per_week": None,
                    "live_entries_since_nov21": live_entries_since.get(sid, 0),
                    "live_exits_since_nov21": live_exits_since.get(sid, 0),
                    "note": "Missing spec JSON on disk",
                }
            )
            continue

        spec = parse_strategy_spec(sf.read_text(encoding="utf-8"))
        reqs = compute_spec_warmup_requirements(spec)
        if not reqs["symbols"]:
            freq_rows.append(
                {
                    "strategy_id": sid,
                    "symbol": f"RAW:{reqs['raw_instruments']}",
                    "timeframe": reqs["primary_timeframe"],
                    "expected_per_week": 0.0,
                    "live_entries_since_nov21": live_entries_since.get(sid, 0),
                    "live_exits_since_nov21": live_exits_since.get(sid, 0),
                    "note": "Unmatchable universe.instruments",
                }
            )
            continue

        sym = reqs["symbols"][0]
        tf_mins = reqs["primary_timeframe_minutes"]
        tf_label = reqs["primary_timeframe"]
        cache_key = (sym, tf_mins)
        if cache_key not in candle_cache:
            candle_cache[cache_key] = load_year_candles(data_dir, sym, tf_mins)
        candles, span_days = candle_cache[cache_key]

        exp_per_week = 0.0
        total_signals = 0
        note = "OK"
        if not candles:
            note = f"No parquet for {sym} {tf_label}"
        else:
            warmup = reqs["max_lookback_bars"]
            try:
                with feature_context():
                    fc = prepare_feature_cache(spec, candles, reg)
                for idx in range(min(len(candles), warmup), len(candles)):
                    if evaluate_entry_rule(spec.entry, fc, idx):
                        total_signals += 1
                weeks = max(1.0 / 7.0, span_days / 7.0)
                exp_per_week = round(total_signals / weeks, 2)
                note = f"{total_signals} signals over {span_days:.0f}d ({len(candles)} bars)"
            except Exception as exc:
                note = f"Eval error: {exc}"

        l_entries = live_entries_since.get(sid, 0)
        row = {
            "strategy_id": sid,
            "symbol": sym,
            "timeframe": tf_label,
            "expected_per_week": exp_per_week,
            "total_hist_signals": total_signals,
            "hist_span_days": round(span_days, 1),
            "live_entries_since_nov21": l_entries,
            "live_exits_since_nov21": live_exits_since.get(sid, 0),
            "note": note,
        }
        freq_rows.append(row)
        if l_entries == 0 and exp_per_week >= 1.0:
            silent_high_expected.append(row)

    # Phase A5: Founder-review list of strategies with live loss evidence (read-only)
    policy = LifecyclePolicyConfig()
    losing_review: list[dict] = []
    for sid, _ in enrolled_rows:
        if classify_strategy_origin(sid, "production") != "production":
            continue
        p_live = perf_by_strat[sid]["LIVE_FEED"]
        p_rep = perf_by_strat[sid]["HISTORICAL_REPLAY"]
        if p_live["pnl"] < 0 or p_live["losses"] > 0:
            total_combined = int(p_live["exits"]) + int(p_rep["exits"])
            reasons_not_flagged = []
            if total_combined < policy.min_trades_for_quarantine:
                reasons_not_flagged.append(
                    f"Combined completed trades ({total_combined}: {p_rep['exits']} replay + {p_live['exits']} live) "
                    f"< min_trades_for_quarantine ({policy.min_trades_for_quarantine})"
                )
            dd_pct = abs(min(0.0, float(p_live["pnl"]))) / 100000.0
            if dd_pct <= float(policy.warning_drawdown_multiplier * Decimal("0.05")):
                reasons_not_flagged.append(
                    f"Account-level DD {dd_pct:.4%} << warning threshold (5.00%) & quarantine threshold (7.50%)"
                )
            if int(p_rep["wins"]) > 0 and float(p_rep["pnl"]) > 0:
                reasons_not_flagged.append(
                    f"StrategyPerformanceTracker.sync_from_database mixes HISTORICAL_REPLAY wins ({p_rep['wins']}W/+${p_rep['pnl']:.2f}) with LIVE_FEED losses"
                )
            losing_review.append(
                {
                    "strategy_id": sid,
                    "replay_exits": p_rep["exits"],
                    "replay_wins": p_rep["wins"],
                    "replay_losses": p_rep["losses"],
                    "replay_pnl_usd": round(float(p_rep["pnl"]), 2),
                    "live_exits": p_live["exits"],
                    "live_wins": p_live["wins"],
                    "live_losses": p_live["losses"],
                    "live_pnl_usd": round(float(p_live["pnl"]), 2),
                    "why_not_flagged": reasons_not_flagged,
                }
            )

    payload = {
        "generated_at": datetime.now(UTC).isoformat(),
        "since": args.since,
        "total_strategies_evaluated": len(freq_rows),
        "silent_with_expected_ge_1_per_week": silent_high_expected,
        "all_frequencies": freq_rows,
        "founder_review_live_losses": losing_review,
    }

    out_dir = _repo_root / "docs" / "audits"
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"live_frequency_and_review_{args.date}.json"
    md_path = out_dir / f"live_frequency_and_review_{args.date}.md"
    json_path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")

    md = [
        "# Quantara Live Signal Frequency & Founder-Review Audit (Phase A4 & A5)",
        "",
        f"**Generated:** {payload['generated_at']}  ",
        f"**Live Window Start:** `{args.since}`  ",
        f"**Strategies with 0 Live Entries & Expected >= 1/week:** **{len(silent_high_expected)}**  ",
        f"**Strategies with Live Loss Evidence (Founder Review Only):** **{len(losing_review)}**  ",
        "",
        "## A4. Zero Live Signals Despite Expected >= 1/week",
        "",
        "| Strategy | Symbol | TF | Expected / Week | Live Entries | Historical Evidence |",
        "| :--- | :--- | :---: | :---: | :---: | :--- |",
    ]
    for r in sorted(silent_high_expected, key=lambda x: -(x["expected_per_week"] or 0)):
        md.append(
            f"| `{r['strategy_id']}` | `{r['symbol']}` | `{r['timeframe']}` | "
            f"**{r['expected_per_week']}** | {r['live_entries_since_nov21']} | {r['note']} |"
        )

    md.extend(
        [
            "",
            "## A5. Founder-Review List: Strategies with Live Losses (Read-Only)",
            "",
            "| Strategy | Replay (W/L/PnL) | Live (W/L/PnL) | Why Lifecycle Supervisor Did Not Flag Yet |",
            "| :--- | :---: | :---: | :--- |",
        ]
    )
    for item in losing_review:
        rep_str = f"{item['replay_wins']}W/{item['replay_losses']}L (${item['replay_pnl_usd']:+.2f})"
        live_str = f"{item['live_wins']}W/{item['live_losses']}L (${item['live_pnl_usd']:+.2f})"
        why_str = "; ".join(item["why_not_flagged"])
        md.append(f"| `{item['strategy_id']}` | {rep_str} | {live_str} | {why_str} |")

    md.append("")
    md_path.write_text("\n".join(md), encoding="utf-8")
    print(f"Wrote {md_path} and {json_path}")
    print(f"Silent (expected >= 1/wk): {len(silent_high_expected)} strategies")
    print(f"Founder-review live losses: {len(losing_review)} strategies")


if __name__ == "__main__":
    main()
