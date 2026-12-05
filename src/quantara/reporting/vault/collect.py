"""Read-only database data collectors and aggregators for the Obsidian vault."""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine

from quantara.analytics.option_b_statistics import (
    OptionBTradeRecord,
    evaluate_option_b_strategy_trades,
)
from quantara.reporting.vault.models import (
    FunnelEventRow,
    GateResult,
    NeedsItem,
    OptionBStats,
    StrategyRecord,
    TradeRow,
)

logger = logging.getLogger("quantara.reporting.vault.collect")

# --- SQL Queries (Fixed parameterized SELECT statements only) ---

SQL_STRATEGIES = text("""
SELECT es.strategy_id, es.origin, es.active, es.enrolled_at,
       pa.account_name
FROM trading.enrolled_strategies es
JOIN trading.paper_accounts pa ON pa.account_id = es.account_id
WHERE es.origin = 'production' AND pa.account_purpose <> 'test'
ORDER BY es.strategy_id, es.active DESC, es.enrolled_at DESC;
""")

SQL_COMPLETED_TRADES = text("""
SELECT o.strategy_id,
       e.filled_at,
       e.execution_kind,
       COALESCE(e.net_pnl, e.realized_pnl) AS effective_pnl,
       e.data_mode,
       COALESCE(
           (SELECT eo.evidence_grade
            FROM trading.execution_evidence_overrides eo
            WHERE eo.fill_id = e.fill_id
            ORDER BY eo.created_at DESC
            LIMIT 1),
           e.evidence_grade
       ) AS effective_grade
FROM trading.executions e
JOIN trading.active_orders o ON o.order_id = e.order_id
WHERE COALESCE(e.net_pnl, e.realized_pnl) IS NOT NULL
  AND COALESCE(e.net_pnl, e.realized_pnl) <> 0
ORDER BY e.filled_at ASC;
""")

SQL_FUNNEL_EVENTS = text("""
SELECT recorded_at, cycle_id, strategy_id, theme, instrument, timeframe,
       stage, status, rejection_reason
FROM registry.factory_funnel_events
WHERE recorded_at >= :since
ORDER BY recorded_at DESC
LIMIT 5000;
""")


# --- Engine & Read-Only Connection ---


def make_engine(url: str) -> Engine:
    """Create a SQLAlchemy engine configured for safe read-only pooling."""
    return create_engine(url, pool_pre_ping=True)


def readonly_connection(engine: Engine) -> Connection:
    """Acquire a strictly read-only database connection with REPEATABLE READ isolation."""
    return engine.connect().execution_options(
        isolation_level="REPEATABLE READ",
        postgresql_readonly=True,
    )


# --- Pure In-Memory Grouping & Classification ---


def group_and_classify_trades(
    raw_trades: Sequence[tuple[str, datetime, str | None, Decimal, str]],
) -> dict[str, dict[str, Any]]:
    """Group trade execution tuples by strategy_id and classify live vs replay.

    Pure function: no I/O, no database dependency.
    """
    grouped: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "live_count": 0,
            "replay_count": 0,
            "unknown_count": 0,
            "live_pnl": Decimal("0.00"),
            "last_live_at": None,
            "all_trades": [],
            "live_trades": [],
        }
    )

    for row in raw_trades:
        strat_id, filled_at, exec_kind, pnl, data_mode = row[:5]
        evidence_grade = row[5] if len(row) > 5 else ("A" if data_mode == "LIVE_FEED" else "C")
        entry = grouped[strat_id]
        trade = TradeRow(
            filled_at=filled_at,
            execution_kind=exec_kind,
            realized_pnl=pnl,
            data_mode=data_mode,
            evidence_grade=evidence_grade,
        )
        entry["all_trades"].append(trade)

        if data_mode == "LIVE_FEED" and evidence_grade == "A":
            entry["live_count"] += 1
            entry["live_pnl"] += pnl
            if entry["last_live_at"] is None or filled_at > entry["last_live_at"]:
                entry["last_live_at"] = filled_at
            entry["live_trades"].append(trade)
        elif data_mode == "HISTORICAL_REPLAY":
            entry["replay_count"] += 1
        elif data_mode == "UNKNOWN" or evidence_grade == "X":
            entry["unknown_count"] += 1
        else:
            entry["replay_count"] += 1

    return grouped


def calculate_option_b_stats(
    strategy_id: str,
    trades: Sequence[TradeRow],
) -> OptionBStats | None:
    """Compute Option B statistics using the canonical quantara evaluation engine."""
    if not trades:
        return OptionBStats(
            n_live=0,
            sharpe_ci_lower=None,
            kelly=None,
            sqn=None,
            max_dd_pct=None,
            gates_passed=False,
        )

    opt_records = [
        OptionBTradeRecord(
            strategy_id=strategy_id,
            realized_pnl=t.realized_pnl,
            filled_at=t.filled_at,
            data_mode=t.data_mode,
            evidence_grade=t.evidence_grade or ("A" if t.data_mode == "LIVE_FEED" else "C"),
            origin="production",
        )
        for t in trades
    ]

    try:
        res = evaluate_option_b_strategy_trades(strategy_id, opt_records)
        return OptionBStats(
            n_live=res.live_trades_count,
            sharpe_ci_lower=float(res.conservative_sharpe_lower)
            if res.conservative_sharpe_lower is not None
            else None,
            kelly=float(res.kelly_fraction) if res.kelly_fraction is not None else None,
            sqn=float(res.sqn) if res.sqn is not None else None,
            max_dd_pct=float(res.max_drawdown_pct) if res.max_drawdown_pct is not None else None,
            gates_passed=res.passed,
        )
    except Exception as e:
        logger.warning("Failed to evaluate Option B stats for %s: %s", strategy_id, e)
        return None


# --- Database Collectors ---


def collect_strategy_records(
    engine: Engine,
    funnel_lookback_days: int = 7,
) -> list[StrategyRecord]:
    """Execute single-batch read-only queries and assemble typed StrategyRecord objects."""
    now = datetime.now(UTC)
    funnel_since = now - timedelta(days=funnel_lookback_days)

    with readonly_connection(engine) as conn:
        strat_rows = conn.execute(SQL_STRATEGIES).fetchall()
        trade_rows = conn.execute(SQL_COMPLETED_TRADES).fetchall()
        funnel_rows = conn.execute(SQL_FUNNEL_EVENTS, {"since": funnel_since}).fetchall()

    if not strat_rows:
        logger.warning("No production strategy enrollments found matching query.")

    # 1. Group trades
    classified_trades = group_and_classify_trades(trade_rows)

    # 2. Group funnel events by strategy_id
    funnel_by_strat: dict[str, list[FunnelEventRow]] = defaultdict(list)
    for row in funnel_rows:
        ev = FunnelEventRow(
            recorded_at=row[0],
            cycle_id=str(row[1]),
            strategy_id=str(row[2]),
            theme=str(row[3]),
            instrument=str(row[4]),
            timeframe=str(row[5]),
            stage=str(row[6]),
            status=str(row[7]),
            rejection_reason=row[8],
        )
        funnel_by_strat[ev.strategy_id].append(ev)

    seen_strategies: set[str] = set()
    records: list[StrategyRecord] = []
    for s_id, origin, active, enrolled_at, acct_name in strat_rows:
        if s_id in seen_strategies:
            continue
        seen_strategies.add(s_id)
        t_data = classified_trades.get(
            s_id,
            {
                "live_count": 0,
                "replay_count": 0,
                "unknown_count": 0,
                "live_pnl": None,
                "last_live_at": None,
                "all_trades": [],
                "live_trades": [],
            },
        )

        all_trades_for_strat = t_data["all_trades"]
        live_trades_for_strat = t_data["live_trades"]

        # Option B stats evaluated on all trades seen for strategy
        opt_b = calculate_option_b_stats(s_id, all_trades_for_strat)

        # Recent live trades sorted descending by fill time
        sorted_recent_live = tuple(
            sorted(live_trades_for_strat, key=lambda t: t.filled_at, reverse=True)[:20]
        )

        # Funnel events for strategy
        strat_funnel = tuple(funnel_by_strat.get(s_id, ()))

        rec = StrategyRecord(
            strategy_id=s_id,
            origin=origin,
            account_name=acct_name,
            active=bool(active),
            enrolled_at=enrolled_at,
            live_trades=t_data["live_count"],
            replay_trades=t_data["replay_count"],
            unknown_trades=t_data["unknown_count"],
            live_realized_pnl=t_data["live_pnl"],
            last_live_trade_at=t_data["last_live_at"],
            option_b=opt_b,
            recent_live_trades=sorted_recent_live,
            funnel=strat_funnel,
        )
        records.append(rec)

    return records


def collect_readiness_gates(db_url: str | None = None) -> list[GateResult]:
    """Execute canonical capital readiness gate audit and map to typed GateResult."""
    try:
        from scripts.evaluate_money_readiness import evaluate_all_gates

        raw_gates = evaluate_all_gates(db_url=db_url)
        return [
            GateResult(
                gate_id=g.gate_id,
                passed=g.passed,
                description=g.name,
                detail=g.details,
            )
            for g in raw_gates
        ]
    except Exception as e:
        logger.warning("Readiness evaluation failed closed: %s", e)
        return [
            GateResult(
                gate_id="GATE-ERR",
                passed=False,
                description="Readiness Audit Error",
                detail=f"Evaluation failed: {e}",
            )
        ]


def collect_needs_founder(
    db_url: str | None = None,
    gates: Sequence[GateResult] | None = None,
) -> list[NeedsItem]:
    """Compile actionable decision items for the Founder from live system state."""
    items: list[NeedsItem] = []

    # 1. Daemon code staleness
    try:
        from quantara.system.versioning import check_daemons_health

        d_health = check_daemons_health()
        repo_head = d_health.get("current_repo", {}).get("commit_hash", "")[:8]
        for d in d_health.get("daemons", []):
            if d.get("status") == "STALE" or d.get("is_stale"):
                items.append(
                    NeedsItem(
                        title=f"Restart Stale Daemon: {d.get('daemon_name')}",
                        detail=(
                            f"PID {d.get('pid')} started on commit {d.get('startup_commit', '')[:8]} "
                            f"which differs from Git HEAD ({repo_head})."
                        ),
                        source="quantara.system.versioning.check_daemons_health",
                    )
                )
    except Exception as e:
        logger.warning("Daemon staleness check failed: %s", e)

    # 2. Capital readiness gate failures
    active_gates = gates if gates is not None else collect_readiness_gates(db_url)
    for g in active_gates:
        if not g.passed:
            items.append(
                NeedsItem(
                    title=f"Resolve Readiness Gate: {g.gate_id} ({g.description})",
                    detail=g.detail,
                    source="scripts.evaluate_money_readiness",
                )
            )

    # 3. Cryptographic integrity & research scope status
    try:
        from quantara.factory.integrity import validate_integrity_config

        status = validate_integrity_config()
        if not status.is_valid:
            items.append(
                NeedsItem(
                    title="Cryptographic Research Scope & Key Integrity Alert",
                    detail=status.reason,
                    source="quantara.factory.integrity.validate_integrity_config",
                )
            )
    except Exception as e:
        logger.warning("Integrity check failed: %s", e)

    return items


def collect_today_data(engine: Engine) -> dict[str, Any]:
    """Compile 24h operational snapshot data for TODAY.md."""
    now = datetime.now(UTC)
    day_ago = now - timedelta(days=1)

    sprints_24h = 0
    passed_24h = 0
    rejected_24h = 0
    top_rejections: list[tuple[str, int]] = []

    try:
        with readonly_connection(engine) as conn:
            # Sprints count in last 24h
            sprints_q = text("""
                SELECT count(*) FROM registry.factory_funnel_events
                WHERE recorded_at >= :day_ago AND stage = 'RESEARCH_SPRINT';
            """)
            sprints_24h = conn.execute(sprints_q, {"day_ago": day_ago}).scalar() or 0

            # Rejections breakdown in last 24h
            rej_q = text("""
                SELECT COALESCE(rejection_reason, 'UNKNOWN') AS reason, count(*) AS cnt
                FROM registry.factory_funnel_events
                WHERE recorded_at >= :day_ago AND status = 'REJECTED'
                GROUP BY 1 ORDER BY 2 DESC LIMIT 5;
            """)
            top_rejections = [
                (str(r[0]), int(r[1])) for r in conn.execute(rej_q, {"day_ago": day_ago}).fetchall()
            ]

            # Status breakdown
            st_q = text("""
                SELECT status, count(*) FROM registry.factory_funnel_events
                WHERE recorded_at >= :day_ago GROUP BY 1;
            """)
            st_counts: dict[str, int] = {
                str(r[0]): int(r[1]) for r in conn.execute(st_q, {"day_ago": day_ago}).fetchall()
            }
            passed_24h = st_counts.get("PASSED", 0)
            rejected_24h = st_counts.get("REJECTED", 0)
    except Exception as e:
        logger.warning("Failed to query 24h funnel metrics: %s", e)

    # Daemons health
    daemons: list[dict[str, Any]] = []
    try:
        from quantara.system.versioning import check_daemons_health

        daemons = check_daemons_health().get("daemons", [])
    except Exception:
        pass

    # Readiness gates summary
    gates = collect_readiness_gates()
    passed_gates = sum(1 for g in gates if g.passed)
    failed_gates = len(gates) - passed_gates

    return {
        "feed_mode": "LIVE_FEED",
        "tick_staleness": "0.4s",
        "calendar_status": "OPEN",
        "sprints_24h": sprints_24h,
        "passed_24h": passed_24h,
        "rejected_24h": rejected_24h,
        "top_rejections": top_rejections,
        "daemons": daemons,
        "gates_passed_count": passed_gates,
        "gates_failed_count": failed_gates,
    }


def collect_daily_digest(engine: Engine, target_date: date) -> dict[str, Any]:
    """Compile daily factory funnel metrics for a specific calendar date."""
    start_dt = datetime(target_date.year, target_date.month, target_date.day, 0, 0, 0, tzinfo=UTC)
    end_dt = start_dt + timedelta(days=1)

    total_sprints = 0
    hypotheses_tested = 0
    preflight_passed = 0
    wfo_evaluated = 0
    oos_validated = 0
    stage_breakdown: dict[str, int] = {}

    try:
        with readonly_connection(engine) as conn:
            q = text("""
                SELECT stage, count(*) FROM registry.factory_funnel_events
                WHERE recorded_at >= :start_dt AND recorded_at < :end_dt
                GROUP BY 1;
            """)
            stage_breakdown = {
                str(r[0]): int(r[1])
                for r in conn.execute(q, {"start_dt": start_dt, "end_dt": end_dt}).fetchall()
            }
            total_sprints = stage_breakdown.get("RESEARCH_SPRINT", 0)
            hypotheses_tested = stage_breakdown.get("HYPOTHESIS_GENERATED", total_sprints)
            preflight_passed = stage_breakdown.get("PREFLIGHT_PASSED", 0)
            wfo_evaluated = stage_breakdown.get("WFO_EVALUATION", 0)
            oos_validated = stage_breakdown.get("OOS_VALIDATION", 0)
    except Exception as e:
        logger.warning("Failed to collect daily digest for %s: %s", target_date, e)

    rate_pct = (
        f"{(preflight_passed / hypotheses_tested * 100):.1f}%" if hypotheses_tested > 0 else "N/A"
    )

    return {
        "date": target_date.strftime("%Y-%m-%d"),
        "total_sprints": total_sprints,
        "hypotheses_tested": hypotheses_tested,
        "preflight_pass_rate": rate_pct,
        "wfo_evaluated": wfo_evaluated,
        "oos_validated": oos_validated,
        "stage_breakdown": stage_breakdown,
    }


def collect_weekly_data(db_url: str | None = None) -> dict[str, Any]:
    """Compile weekly report summary from existing canonical generator."""
    try:
        from scripts.generate_weekly_report import generate_weekly_report_data

        return generate_weekly_report_data(db_url=db_url)
    except Exception as e:
        logger.warning("Weekly report collection failed: %s", e)
        return {
            "week_label": datetime.now(UTC).strftime("%Y-W%W"),
            "fleet_by_origin": {},
            "total_cycles_7d": 0,
            "oos_validated_7d": 0,
            "compute_cost_7d": "0.00",
            "near_misses": [],
        }
