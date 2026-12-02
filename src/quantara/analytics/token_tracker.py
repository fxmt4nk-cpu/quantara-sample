"""Token Ledger & Multi-Period Quota Runway Analytics for Quantara Labs.

Tracks prompt, completion, and total tokens burned across all autonomous engines
and provides real-time runway calculations for Today, This Week, and This Month.
"""
from __future__ import annotations

import logging
import os
from datetime import UTC, datetime
from typing import Any

from dotenv import load_dotenv
import psycopg

load_dotenv("/opt/quantara/.env")

logger = logging.getLogger("quantara.analytics.token_tracker")

DB_URL = os.getenv(
    "QUANTARA_DATABASE_URL",
    "postgresql://jay:CHANGE_ME_DB_PASSWORD@localhost:5432/quantara_dev"
).replace("+psycopg", "")


def record_token_usage(
    component: str,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    latency_ms: int = 0,
    metadata: dict[str, Any] | None = None,
) -> None:
    """Record an LLM token transaction into PostgreSQL."""
    total_tokens = prompt_tokens + completion_tokens
    try:
        with psycopg.connect(DB_URL) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO analytics.llm_token_ledger 
                    (component, model, prompt_tokens, completion_tokens, total_tokens, latency_ms, metadata)
                    VALUES (%s, %s, %s, %s, %s, %s, %s);
                    """,
                    (
                        component,
                        model,
                        prompt_tokens,
                        completion_tokens,
                        total_tokens,
                        latency_ms,
                        psycopg.types.json.Jsonb(metadata or {}),
                    ),
                )
            conn.commit()
    except Exception as exc:
        logger.warning("Failed to record token usage to ledger: %s", exc)


def get_token_runway_stats() -> dict[str, Any]:
    """Retrieve multi-period burn metrics and quota runways from PostgreSQL."""
    default_stats: dict[str, Any] = {
        "today": {
            "burned": 0,
            "prompt": 0,
            "completion": 0,
            "budget": 10_000_000,
            "left": 10_000_000,
            "pct_remaining": 100.0,
            "reset_countdown": "N/A",
        },
        "week": {
            "burned": 0,
            "budget": 70_000_000,
            "left": 70_000_000,
            "pct_remaining": 100.0,
        },
        "month": {
            "burned": 0,
            "budget": 300_000_000,
            "left": 300_000_000,
            "pct_remaining": 100.0,
        },
        "burn_velocity_hr": 0,
        "components": {},
        "models": {},
        "total_all_time": 0,
    }

    try:
        with psycopg.connect(DB_URL) as conn:
            with conn.cursor() as cur:
                # 1. Fetch budgets
                cur.execute("SELECT period, budget_tokens FROM analytics.token_quotas;")
                budgets = {row[0]: int(row[1]) for row in cur.fetchall()}
                today_budget = budgets.get("daily", 10_000_000)
                week_budget = budgets.get("weekly", 70_000_000)
                month_budget = budgets.get("monthly", 300_000_000)

                # 2. Today's metrics (UTC)
                cur.execute(
                    """
                    SELECT 
                        COALESCE(SUM(total_tokens), 0),
                        COALESCE(SUM(prompt_tokens), 0),
                        COALESCE(SUM(completion_tokens), 0)
                    FROM analytics.llm_token_ledger
                    WHERE created_at >= date_trunc('day', NOW() AT TIME ZONE 'UTC');
                    """
                )
                t_total, t_prompt, t_comp = cur.fetchone()

                # 3. This Week's metrics (UTC)
                cur.execute(
                    """
                    SELECT COALESCE(SUM(total_tokens), 0)
                    FROM analytics.llm_token_ledger
                    WHERE created_at >= date_trunc('week', NOW() AT TIME ZONE 'UTC');
                    """
                )
                w_total = cur.fetchone()[0]

                # 4. This Month's metrics (UTC)
                cur.execute(
                    """
                    SELECT COALESCE(SUM(total_tokens), 0)
                    FROM analytics.llm_token_ledger
                    WHERE created_at >= date_trunc('month', NOW() AT TIME ZONE 'UTC');
                    """
                )
                m_total = cur.fetchone()[0]

                # 5. Component breakdown for today
                cur.execute(
                    """
                    SELECT component, COALESCE(SUM(total_tokens), 0)
                    FROM analytics.llm_token_ledger
                    WHERE created_at >= date_trunc('day', NOW() AT TIME ZONE 'UTC')
                    GROUP BY component
                    ORDER BY SUM(total_tokens) DESC;
                    """
                )
                comp_breakdown = {row[0]: int(row[1]) for row in cur.fetchall()}

                # 6. Model breakdown for today
                cur.execute(
                    """
                    SELECT model, COALESCE(SUM(total_tokens), 0)
                    FROM analytics.llm_token_ledger
                    WHERE created_at >= date_trunc('day', NOW() AT TIME ZONE 'UTC')
                    GROUP BY model
                    ORDER BY SUM(total_tokens) DESC;
                    """
                )
                model_breakdown = {row[0]: int(row[1]) for row in cur.fetchall()}

                # 7. Velocity (last 1 hour)
                cur.execute(
                    """
                    SELECT COALESCE(SUM(total_tokens), 0)
                    FROM analytics.llm_token_ledger
                    WHERE created_at >= NOW() - INTERVAL '1 hour';
                    """
                )
                velocity_hr = cur.fetchone()[0]

                # 8. All-time total
                cur.execute("SELECT COALESCE(SUM(total_tokens), 0) FROM analytics.llm_token_ledger;")
                all_time = cur.fetchone()[0]

        now = datetime.now(UTC)
        secs_until_midnight = (24 * 3600) - (now.hour * 3600 + now.minute * 60 + now.second)
        countdown_str = f"{secs_until_midnight // 3600}h {(secs_until_midnight % 3600) // 60}m"

        today_left = max(0, today_budget - t_total)
        today_pct = (today_left / today_budget) * 100.0 if today_budget > 0 else 0.0

        week_left = max(0, week_budget - w_total)
        week_pct = (week_left / week_budget) * 100.0 if week_budget > 0 else 0.0

        month_left = max(0, month_budget - m_total)
        month_pct = (month_left / month_budget) * 100.0 if month_budget > 0 else 0.0

        return {
            "today": {
                "burned": int(t_total),
                "prompt": int(t_prompt),
                "completion": int(t_comp),
                "budget": today_budget,
                "left": today_left,
                "pct_remaining": today_pct,
                "reset_countdown": countdown_str,
            },
            "week": {
                "burned": int(w_total),
                "budget": week_budget,
                "left": week_left,
                "pct_remaining": week_pct,
            },
            "month": {
                "burned": int(m_total),
                "budget": month_budget,
                "left": month_left,
                "pct_remaining": month_pct,
            },
            "burn_velocity_hr": int(velocity_hr),
            "components": comp_breakdown,
            "models": model_breakdown,
            "total_all_time": int(all_time),
        }
    except Exception as exc:
        logger.warning("Error calculating token runway stats: %s", exc)
        return default_stats
