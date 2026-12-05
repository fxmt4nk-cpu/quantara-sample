"""Live-state, cost, incident, and universe context builder for Hermes (Phase 4)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Engine, text

from quantara.factory.live_learning import LiveLesson, summarize_live_lessons
from quantara.market_data.currency import STANDARD_SPECS

__all__ = [
    "LIVE_SUPPORTED_UNIVERSE",
    "HARD_LIMITS",
    "HermesLiveStateSnapshot",
    "build_hermes_live_context",
    "format_hermes_prompt_context",
]

LIVE_SUPPORTED_UNIVERSE: tuple[str, ...] = tuple(
    sorted(sym for sym in STANDARD_SPECS if "SOL" not in sym.upper())
)

HARD_LIMITS: dict[str, Any] = {
    "option_b_min_trades": 30,
    "option_b_min_sharpe_ci_lower": 1.30,
    "option_b_min_kelly": 0.05,
    "option_b_min_sqn": 2.0,
    "option_b_max_dd_pct": 4.0,
    "sol_ban": True,
    "gates_relaxable": False,
}


@dataclass(frozen=True)
class HermesLiveStateSnapshot:
    """Read-only snapshot of live trading truth, system incidents, and hard limits."""

    generated_at: datetime
    supported_universe: tuple[str, ...]
    grade_a_trade_count: int
    grade_a_net_pnl: Decimal
    total_fees: Decimal
    total_slippage: Decimal
    unreconciled_accounts: int
    degraded_feed_events_24h: int
    rejected_orders_24h: int
    lessons: tuple[LiveLesson, ...]
    hard_limits: dict[str, Any]


def build_hermes_live_context(engine: Engine) -> HermesLiveStateSnapshot:
    """Query live Grade-A trades, cost drag, and system incidents for Hermes."""
    since_24h = datetime.now(UTC) - timedelta(hours=24)
    with engine.connect() as conn:
        rows = [
            dict(r._mapping)
            for r in conn.execute(
                text(
                    """
                    SELECT
                        o.strategy_id,
                        COALESCE(td.symbol, 'UNKNOWN') AS symbol,
                        COALESCE(
                            (SELECT eo.evidence_grade
                             FROM trading.execution_evidence_overrides eo
                             WHERE eo.fill_id = e.fill_id
                             ORDER BY eo.created_at DESC
                             LIMIT 1),
                            e.evidence_grade
                        ) AS evidence_grade,
                        e.data_mode,
                        e.net_pnl,
                        e.realized_pnl,
                        e.entry_fee,
                        e.exit_fee,
                        e.slippage,
                        (td.canonical_json->'expectations'->>'win_rate') AS expected_win_rate,
                        (td.canonical_json->'expectations'->>'expectancy') AS expected_expectancy
                    FROM trading.executions e
                    JOIN trading.active_orders o ON o.order_id = e.order_id
                    LEFT JOIN trading.trade_decisions td ON td.client_order_id = e.client_order_id
                    WHERE e.execution_kind <> 'ENTRY'
                    ORDER BY e.filled_at DESC
                    LIMIT 500
                    """
                )
            )
        ]

        unreconciled = conn.execute(
            text(
                """
                SELECT COUNT(*) FROM trading.paper_accounts
                WHERE ledger_flag = 'LEDGER_UNRECONCILED'
                """
            )
        ).scalar()

        degraded_24h = conn.execute(
            text(
                """
                SELECT COUNT(*) FROM trading.executions
                WHERE filled_at >= :since AND data_mode <> 'LIVE_FEED'
                """
            ),
            {"since": since_24h},
        ).scalar()

        rejected_24h = conn.execute(
            text(
                """
                SELECT COUNT(*) FROM trading.active_orders
                WHERE updated_at >= :since AND current_state = 'rejected'
                """
            ),
            {"since": since_24h},
        ).scalar()

    lessons = tuple(summarize_live_lessons(rows))
    grade_a_count = sum(ls.grade_a_trades for ls in lessons)
    grade_a_net = sum((ls.net_pnl for ls in lessons), Decimal("0"))
    total_fees = sum((ls.total_fees for ls in lessons), Decimal("0"))
    total_slip = sum((ls.total_slippage for ls in lessons), Decimal("0"))

    return HermesLiveStateSnapshot(
        generated_at=datetime.now(UTC),
        supported_universe=LIVE_SUPPORTED_UNIVERSE,
        grade_a_trade_count=grade_a_count,
        grade_a_net_pnl=grade_a_net,
        total_fees=total_fees,
        total_slippage=total_slip,
        unreconciled_accounts=int(unreconciled or 0),
        degraded_feed_events_24h=int(degraded_24h or 0),
        rejected_orders_24h=int(rejected_24h or 0),
        lessons=lessons,
        hard_limits=dict(HARD_LIMITS),
    )


def format_hermes_prompt_context(snapshot: HermesLiveStateSnapshot) -> str:
    """Format Hermes live-state awareness block for hypothesis generation prompts."""
    lines = [
        "=== LIVE SYSTEM STATE & LIMITS (READ-ONLY) ===",
        f"Supported Universe (SOL banned): {', '.join(snapshot.supported_universe)}",
        (
            f"Grade-A Live Trades: {snapshot.grade_a_trade_count} | "
            f"Net PnL: ${snapshot.grade_a_net_pnl:.2f} | "
            f"Fees: ${snapshot.total_fees:.2f} | Slippage: ${snapshot.total_slippage:.2f}"
        ),
        (
            f"System Health (24h): unreconciled_accounts={snapshot.unreconciled_accounts}, "
            f"degraded_feed_fills={snapshot.degraded_feed_events_24h}, "
            f"rejected_orders={snapshot.rejected_orders_24h}"
        ),
        (
            "Non-Relaxable Gates: Option B requires N>=30 Grade-A trades, Sharpe 95% CI lower>=1.30, "
            "Kelly>=0.05, SQN>=2.0, MaxDD<=4.0%."
        ),
    ]
    if snapshot.lessons:
        lines.append("Recent Grade-A Live Lessons:")
        for ls in snapshot.lessons[:5]:
            lines.append(
                f"- {ls.strategy_id} ({ls.symbol}, n={ls.grade_a_trades}, {ls.confidence_tier}): "
                f"win_rate={ls.win_rate:.1%}, net=${ls.net_pnl:.2f}, rec={ls.recommendation}"
            )
    else:
        lines.append("Recent Grade-A Live Lessons: none yet post-cutover.")
    return "\n".join(lines)
