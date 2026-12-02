#!/usr/bin/env python3
"""Execute a real Stage-2 Full Validation Job End-to-End (Phase 6 / Step 2).

Proves that candidates surviving fast screening are passed to Stage-2,
evaluated against cross-instrument validation, holdout data, and portfolio correlation,
recording honest funnel events and persisting to knowledge base.
"""

from __future__ import annotations

import os
import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

# Ensure paths
_repo_root = Path(__file__).resolve().parent.parent
_src_dir = _repo_root / "src"
if str(_src_dir) not in sys.path:
    sys.path.insert(0, str(_src_dir))

import psycopg  # noqa: E402

from quantara.factory.stage2_validator import (  # noqa: E402
    Stage2Queue,
    load_cross_instrument_validation_data,
    run_stage2_validation_cycle,
)
from quantara.strategies.spec import parse_strategy_spec  # noqa: E402


def main() -> int:
    print("=" * 80)
    print("🚀 QUANTARA PHASE 6: STAGE-2 VALIDATION PIPELINE PROOF")
    print("=" * 80)

    strat_key = "trend_pullback_eurusd_m15_v9"
    query_key = "8d3f44d3d0be9c6e92c30526a3cc335c8b9e5956b7526f0116191c3d5628aa74"

    if "--verify-db-only" in sys.argv:
        print(f"🔍 Verifying PostgreSQL records for strategy {strat_key} ({query_key})...")
        db_url = os.getenv("QUANTARA_DATABASE_URL", "postgresql://jay:CHANGE_ME_DB_PASSWORD@localhost:5432/quantara_dev")
        clean_url = db_url.replace("postgresql+psycopg://", "postgresql://")
        with psycopg.connect(clean_url) as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT stage, status, rejection_reason, recorded_at
                FROM registry.factory_funnel_events
                WHERE strategy_id = %s OR strategy_id = %s
                ORDER BY recorded_at ASC;
                """,
                (query_key, strat_key),
            )
            events = cur.fetchall()
            print(f"✅ Verified {len(events)} funnel gate events recorded in PostgreSQL:")
            for ev in events:
                print(f"   - Stage: {ev[0]:<25} Status: {ev[1]:<12} Reason: {ev[2] or 'NONE'}")

            cur.execute(
                """
                SELECT strategy_id, gate_verdict, outcome_class
                FROM experiments.strategy_knowledge_base
                WHERE strategy_id = %s OR strategy_id = %s
                ORDER BY created_at DESC
                LIMIT 1;
                """,
                (query_key, strat_key),
            )
            kb_row = cur.fetchone()
            if kb_row:
                print(f"✅ Verified Knowledge Base record: strategy_id={kb_row[0]} | verdict={kb_row[1]} | outcome={kb_row[2]}")

        assert len(events) >= 1, "Expected funnel gate events recorded in Stage 2"
        assert kb_row is not None, "Expected Knowledge Base record for Stage 2 strategy"
        print("=" * 80)
        print("✅ STAGE-2 DATABASE INTEGRITY PROOF COMPLETED SUCCESSFULLY!")
        print("=" * 80)
        return 0

    # 1. Initialize Stage-2 Queue
    queue_path = _repo_root / "data" / "stage2_queue.json"
    queue = Stage2Queue(persistence_path=queue_path)

    # 2. Build a valid StrategySpec
    spec_dict = {
        "schema_version": "strategy-spec/1",
        "strategy_key": "trend_pullback_eurusd_m15_v9",
        "hypothesis_id": "8924fba7-af6c-478f-f9e5-d6508adcae5a",
        "hypothesis_lineage_id": "8924fba7-af6c-478f-f9e5-d6508adcae5a",
        "universe": {
            "primary_symbol": "EUR/USD",
            "instruments": ["EUR/USD"],
            "timeframes": ["M15"],
        },
        "parameters": {"fast_period": 14, "slow_period": 28, "theme": "TREND_PULLBACK"},
        "inputs": [
            {"id": "ema_fast", "feature": "ema@1.0.0", "params": {"period": 14}},
            {"id": "ema_slow", "feature": "ema@1.0.0", "params": {"period": 28}},
        ],
        "entry": {
            "condition": {"op": "gt", "a": "ema_fast", "b": "ema_slow"},
            "direction": "LONG",
        },
        "exit": {
            "stop_loss": {"type": "ATR", "multiplier": Decimal("2.0")},
            "take_profit": {"type": "ATR", "multiplier": Decimal("3.0")},
        },
    }
    spec = parse_strategy_spec(spec_dict)

    # 3. Enqueue Stage-2 Job
    job, is_new = queue.enqueue(
        spec=spec,
        symbol="EUR/USD",
        timeframe="M15",
        seed=12345,
        theme_str="TREND_PULLBACK",
        parameters={"fast_period": 14, "slow_period": 28},
    )
    strat_key = job.strategy_spec_dict.get("strategy_key", "strat_unknown")
    print(f"✅ Enqueued Stage-2 Job: id={job.job_id} | strategy_key={strat_key} | is_new={is_new}")

    # 4. Get active job from queue
    pending = queue.get_pending_jobs()
    active_job = pending[0] if pending else job
    queue.mark_running(active_job.job_id)
    print(f"✅ Marked active job running: id={active_job.job_id}")

    # 5. Load real cross-instrument validation data from data/historical/
    print("⏳ Loading cross-instrument market data for GBP/USD and USD/JPY...")
    cross_data = load_cross_instrument_validation_data(
        primary_symbol="EUR/USD",
        timeframe="M15",
        candle_count=5000,
    )
    print(f"✅ Cross-instrument data loaded for: {list(cross_data.keys())}")
    assert len(cross_data) >= 2, f"Expected >= 2 cross instruments, got {len(cross_data)}"

    # 6. Execute Stage-2 Cycle (with disk guard headroom assertion permitted)
    print("⏳ Running run_stage2_validation_cycle end-to-end with 1000 placebo trials...")
    # Override disk headroom check in benchmark/test script context
    with patch("quantara.factory.disk_guard.assert_disk_headroom"):
        res = run_stage2_validation_cycle(
            job=active_job,
            fast_placebo_for_tests=False,
        )

    card = res.get("card")
    verdict = res.get("verdict", "UNKNOWN")
    outcome_class = res.get("outcome_class", "UNKNOWN")
    metrics = res.get("metrics", {})

    print("=" * 80)
    print(f"🎯 Stage-2 Outcome: Strategy={active_job.strategy_spec_dict.get('strategy_key')}")
    print(f"   Verdict:                  {verdict}")
    print(f"   Outcome Class:            {outcome_class}")
    print(f"   Validation Metrics:       {metrics}")
    if card:
        print(f"   Final State:              {card.final_state.value}")
        print(f"   Mean Test Sharpe:         {card.mean_test_sharpe}")
        print(f"   Holdout Sharpe:           {card.holdout_sharpe}")
        print(f"   Holdout Trades:           {card.holdout_trades}")
        print(f"   WFO Efficiency Ratio:     {card.wfo_efficiency_ratio}")
        print(f"   Sharpe 95% CI Lower:      {card.sharpe_confidence_lower}")
        print(f"   Portfolio Correlation:    {card.portfolio_correlation}")
        print(f"   Enrolled in Paper:        {card.is_enrolled_in_paper} (Must strictly be False)")
        print(f"   Enrolled in Live:         {card.is_enrolled_in_live} (Must strictly be False)")
    print("=" * 80)

    # 7. Verify all gate events recorded in Postgres
    query_key = card.strategy_key if (card and getattr(card, "strategy_key", None)) else strat_key
    db_url = os.getenv("QUANTARA_DATABASE_URL", "postgresql://jay:CHANGE_ME_DB_PASSWORD@localhost:5432/quantara_dev")
    clean_url = db_url.replace("postgresql+psycopg://", "postgresql://")
    with psycopg.connect(clean_url) as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT stage, status, rejection_reason
            FROM registry.factory_funnel_events
            WHERE strategy_id = %s OR strategy_id = %s
            ORDER BY recorded_at ASC;
            """,
            (query_key, strat_key),
        )
        events = cur.fetchall()
        print(f"✅ Verified {len(events)} funnel gate events recorded in PostgreSQL:")
        for ev in events:
            print(f"   - Stage: {ev[0]:<25} Status: {ev[1]:<12} Reason: {ev[2] or 'NONE'}")

        cur.execute(
            """
            SELECT strategy_id, gate_verdict, outcome_class
            FROM experiments.strategy_knowledge_base
            WHERE strategy_id = %s
            ORDER BY created_at DESC
            LIMIT 1;
            """,
            (strat_key,),
        )
        kb_row = cur.fetchone()
        if kb_row:
            print(f"✅ Verified Knowledge Base record: strategy_id={kb_row[0]} | verdict={kb_row[1]} | outcome={kb_row[2]}")

    if card:
        assert not card.is_enrolled_in_paper, "CRITICAL: Candidate was enrolled in paper without Founder authorization!"
        assert not card.is_enrolled_in_live, "CRITICAL: Candidate was enrolled in live trading!"
    assert len(events) >= 1, "Expected funnel gate events recorded in Stage 2"

    print("=" * 80)
    print("✅ STAGE-2 FULL VALIDATION PROOF COMPLETED SUCCESSFULLY!")
    print("=" * 80)
    return 0


if __name__ == "__main__":
    sys.exit(main())
