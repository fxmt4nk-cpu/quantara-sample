#!/usr/bin/env python3
"""Live LLM Path Benchmark & Condition Funnel Diagnostic Runner (Step 5.2).

Runs N sprints through the actual Nim / LLM client (not fallback templates),
evaluating condition funnels, pre-flight trade counts, relaxation effectiveness,
and failure blockers across instruments.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Ensure repo root is on sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from quantara.factory.bandit import CellBanditAllocator
from quantara.factory.data_feed import fetch_real_parquet_candles
from quantara.factory.hypothesis_schema import (
    compile_structured_hypothesis_to_spec,
    validate_structured_hypothesis,
)
from quantara.factory.preflight import attempt_preflight_with_relaxation
from quantara.strategies.universe import get_instrument

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("live_benchmark")


def run_live_benchmark(
    sprints: int = 10,
    symbols: list[str] | None = None,
    output_path: Path | None = None,
) -> dict[str, Any]:
    target_symbols = symbols or ["EUR/USD", "GBP/USD", "USD/JPY", "XAU/USD", "BTC/USD", "ETH/USD"]
    bandit = CellBanditAllocator()

    from scripts.run_hermes_alpha_orchestrator import HermesAlphaOrchestrator
    orchestrator = HermesAlphaOrchestrator()

    results: list[dict[str, Any]] = []
    start_time = time.time()

    print("==================================================================")
    print("🚀 Alpha Factory Live LLM Path Benchmark (Real LLM Client)")
    print(f"Total Sprints: {sprints} | Target Symbols: {target_symbols}")
    print("==================================================================")

    for i in range(1, sprints + 1):
        sym = target_symbols[(i - 1) % len(target_symbols)]
        cell = bandit.select_cell(sym)
        inst = get_instrument(sym)
        tf = cell.timeframe
        theme = cell.theme

        print(f"\n[Sprint {i}/{sprints}] Symbol: {sym} | TF: {tf} | Theme: {theme}")
        sprint_start = time.time()

        # Call live LLM formulation
        structured_hypo, llm_ok, attempts_made, last_err = orchestrator.formulate_structured_hypothesis(
            symbol=sym,
            timeframe=tf,
            theme=theme,
            past_trials=[],
            sprint_idx=i,
        )

        sprint_time = time.time() - sprint_start

        if not llm_ok or structured_hypo is None:
            results.append({
                "sprint": i,
                "symbol": sym,
                "theme": theme,
                "timeframe": tf,
                "status": "LLM_ERROR",
                "error": last_err or "LLM generation failed",
                "trades": 0,
                "elapsed": sprint_time,
                "funnel": None,
                "relaxation_used": False,
            })
            continue

        # Load real candles
        try:
            candles = fetch_real_parquet_candles(sym, tf, limit=14000)
            if not candles or len(candles) < 200:
                results.append({
                    "sprint": i,
                    "symbol": sym,
                    "theme": theme,
                    "timeframe": tf,
                    "status": "DATA_ERROR",
                    "error": "Insufficient candles",
                    "trades": 0,
                    "elapsed": sprint_time,
                    "funnel": None,
                    "relaxation_used": False,
                })
                continue
        except Exception as e:
            results.append({
                "sprint": i,
                "symbol": sym,
                "theme": theme,
                "timeframe": tf,
                "status": "DATA_ERROR",
                "error": str(e),
                "trades": 0,
                "elapsed": sprint_time,
                "funnel": None,
                "relaxation_used": False,
            })
            continue

        # Compile hypothesis to spec
        try:
            compiled_spec = compile_structured_hypothesis_to_spec(
                structured_hypo,
                instrument=inst,
                symbol=sym,
                timeframe=tf,
            )
        except Exception as comp_err:
            results.append({
                "sprint": i,
                "symbol": sym,
                "theme": theme,
                "timeframe": tf,
                "status": "COMPILE_ERROR",
                "error": str(comp_err),
                "trades": 0,
                "elapsed": sprint_time,
                "funnel": None,
                "relaxation_used": False,
            })
            continue

        # Evaluate preflight
        preflight_res = attempt_preflight_with_relaxation(
            spec=compiled_spec,
            candles=candles,
            instrument=inst,
            parameter_bounds=structured_hypo.parameter_bounds,
            min_signals_total=30,
        )

        funnel_dict = preflight_res.funnel.to_dict() if preflight_res.funnel else {}
        funnel_str = preflight_res.funnel.compact_str() if preflight_res.funnel else ""

        results.append({
            "sprint": i,
            "symbol": sym,
            "theme": theme,
            "timeframe": tf,
            "status": "PASSED" if preflight_res.passed else preflight_res.reason,
            "trades": preflight_res.trade_count,
            "elapsed": time.time() - sprint_start,
            "funnel": funnel_dict,
            "funnel_str": funnel_str,
            "relaxation_used": preflight_res.relaxation_attempts > 0,
            "relaxation_attempts": preflight_res.relaxation_attempts,
            "used_fallback": structured_hypo.used_fallback,
            "truncated_filters": structured_hypo.truncated_filters,
        })
        print(f"  Outcome: {'PASSED' if preflight_res.passed else preflight_res.reason} (Trades: {preflight_res.trade_count}) | Funnel: {funnel_str}")

    total_wall_time = time.time() - start_time
    passed_cnt = sum(1 for r in results if r["status"] == "PASSED")
    pass_rate = (passed_cnt / len(results) * 100.0) if results else 0.0

    summary = {
        "benchmark_timestamp": datetime.now(UTC).isoformat(),
        "total_sprints": len(results),
        "passed": passed_cnt,
        "pass_rate_pct": round(pass_rate, 2),
        "total_wall_time_sec": round(total_wall_time, 2),
        "average_sprint_sec": round(total_wall_time / len(results), 3) if results else 0.0,
        "results": results,
    }

    if output_path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        # Generate markdown report
        lines = [
            "# Alpha Factory Live LLM Path Benchmark Report",
            "",
            f"**Execution Date**: {datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S UTC')}  ",
            f"**Total Sprints Evaluated**: {len(results)}  ",
            f"**Pre-Flight Pass Rate**: **{pass_rate:.1f}%** ({passed_cnt}/{len(results)})  ",
            f"**Average Evaluation Time**: **{summary['average_sprint_sec']}s**  ",
            "",
            "## Sprint Details",
            "",
            "| # | Symbol | TF | Theme | Status | Trades | Relaxed | Funnel |",
            "| :---: | :---: | :---: | :--- | :---: | :---: | :---: | :--- |",
        ]
        for r in results:
            lines.append(
                f"| {r['sprint']} | {r['symbol']} | {r['timeframe']} | {r['theme']} | {r['status']} | {r['trades']} | {r.get('relaxation_used', False)} | `{r.get('funnel_str', '')}` |"
            )
        output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"\n✅ Live benchmark report written to: {output_path}")

    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Alpha Factory Live LLM Path Benchmark")
    parser.add_argument("--sprints", type=int, default=10, help="Number of live LLM sprints")
    parser.add_argument("--output", default="docs/benchmarks/live_path_benchmark.md", help="Output markdown path")
    args = parser.parse_args()

    run_live_benchmark(sprints=args.sprints, output_path=Path(args.output))
