"""Closed-loop safe learning from Grade-A live trades (Phase 3)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sqlalchemy import Engine, text

from quantara.factory.knowledge_base import StrategyKnowledgeBase

__all__ = [
    "LiveLesson",
    "summarize_live_lessons",
    "sync_live_lessons_to_kb",
]


@dataclass(frozen=True)
class LiveLesson:
    """Confidence-graded empirical lesson derived strictly from Grade-A live trades."""

    strategy_id: str
    symbol: str
    grade_a_trades: int
    wins: int
    win_rate: Decimal
    expected_win_rate: Decimal | None
    net_pnl: Decimal
    mean_net_pnl: Decimal
    expected_expectancy: Decimal | None
    total_fees: Decimal
    total_slippage: Decimal
    confidence_tier: str  # PROVISIONAL (<10), MODERATE (10..19), HIGH (>=20)
    is_trusted: bool
    recommendation: str  # MONITOR, REVIEW_STRATEGY, INVESTIGATE_COST_DRAG (never auto-disable)
    rules: tuple[str, ...]


def summarize_live_lessons(rows: Sequence[Mapping[str, Any]]) -> list[LiveLesson]:
    """Aggregate Grade-A live trades per (strategy_id, symbol) into structured lessons.

    Grade B/C/X trades are strictly excluded so degraded/replay/pre-fix data cannot
    pollute learned lessons. Never relaxes any gate or auto-disables any strategy.
    """
    grouped: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for r in rows:
        if str(r.get("evidence_grade") or "") != "A":
            continue
        if str(r.get("data_mode") or "") != "LIVE_FEED":
            continue
        strat = str(r.get("strategy_id") or "unknown")
        sym = str(r.get("symbol") or "UNKNOWN")
        grouped[(strat, sym)].append(r)

    lessons: list[LiveLesson] = []
    for (strat, sym), items in sorted(grouped.items()):
        n = len(items)
        pnls = [
            Decimal(str(it["net_pnl"] if it.get("net_pnl") is not None else it.get("realized_pnl", 0)))
            for it in items
        ]
        fees = [
            Decimal(str(it.get("entry_fee") or 0)) + Decimal(str(it.get("exit_fee") or 0))
            for it in items
        ]
        slips = [Decimal(str(it.get("slippage") or 0)) for it in items]

        wins = sum(1 for p in pnls if p > Decimal("0"))
        total_net = sum(pnls, Decimal("0"))
        total_fees = sum(fees, Decimal("0"))
        total_slip = sum(slips, Decimal("0"))
        win_rate = Decimal(wins) / Decimal(n)
        mean_net = total_net / Decimal(n)

        exp_wrs = [
            Decimal(str(it["expected_win_rate"]))
            for it in items
            if it.get("expected_win_rate") is not None
        ]
        exp_exps = [
            Decimal(str(it["expected_expectancy"]))
            for it in items
            if it.get("expected_expectancy") is not None
        ]
        exp_wr = (sum(exp_wrs, Decimal("0")) / Decimal(len(exp_wrs))) if exp_wrs else None
        exp_exp = (sum(exp_exps, Decimal("0")) / Decimal(len(exp_exps))) if exp_exps else None

        if n >= 20:
            tier = "HIGH"
        elif n >= 10:
            tier = "MODERATE"
        else:
            tier = "PROVISIONAL"

        is_trusted = n >= 10
        recommendation = "MONITOR"
        rules: list[str] = [
            f"Observed {n} Grade-A live trades on {sym}: win_rate={win_rate:.2%}, net_pnl=${total_net:.2f}."
        ]

        if (
            total_fees + total_slip > Decimal("0")
            and total_net < Decimal("0")
            and (total_fees + total_slip) >= abs(total_net) * Decimal("0.30")
        ):
            recommendation = "INVESTIGATE_COST_DRAG"
            rules.append(
                f"Execution cost drag (${total_fees + total_slip:.2f}) accounts for >=30% of net loss."
            )

        if n >= 10 and exp_wr is not None and (exp_wr - win_rate) >= Decimal("0.15"):
            recommendation = "REVIEW_STRATEGY"
            rules.append(
                f"Live win rate ({win_rate:.2%}) diverges >=15pp below expected ({exp_wr:.2%}); recommend founder review."
            )
        elif n >= 10 and total_net < Decimal("0") and recommendation == "MONITOR":
            recommendation = "REVIEW_STRATEGY"
            rules.append("Negative Grade-A net P&L across >=10 trades; recommend founder review.")

        lessons.append(
            LiveLesson(
                strategy_id=strat,
                symbol=sym,
                grade_a_trades=n,
                wins=wins,
                win_rate=win_rate,
                expected_win_rate=exp_wr,
                net_pnl=total_net,
                mean_net_pnl=mean_net,
                expected_expectancy=exp_exp,
                total_fees=total_fees,
                total_slippage=total_slip,
                confidence_tier=tier,
                is_trusted=is_trusted,
                recommendation=recommendation,
                rules=tuple(rules),
            )
        )
    return lessons


def sync_live_lessons_to_kb(engine: Engine, kb: StrategyKnowledgeBase) -> list[LiveLesson]:
    """Query Grade-A live trades and persist structured lessons into StrategyKnowledgeBase."""
    sql = text(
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
          AND e.data_mode = 'LIVE_FEED'
        ORDER BY e.filled_at ASC
        """
    )
    with engine.connect() as conn:
        rows = [dict(r._mapping) for r in conn.execute(sql)]

    lessons = summarize_live_lessons(rows)
    for lesson in lessons:
        kb.record_trial(
            strategy_id=lesson.strategy_id,
            symbol=lesson.symbol,
            timeframe="LIVE",
            regime_type="LIVE_OUTCOME_LESSON",
            conditions={"confidence_tier": lesson.confidence_tier, "grade_a_only": True},
            parameters={"grade_a_trades": lesson.grade_a_trades},
            validation_metrics={
                "live_win_rate": float(lesson.win_rate),
                "live_net_pnl": float(lesson.net_pnl),
                "live_mean_net_pnl": float(lesson.mean_net_pnl),
                "total_fees": float(lesson.total_fees),
                "total_slippage": float(lesson.total_slippage),
            },
            gate_verdict="LIVE_OBSERVED",
            reason_codes=[lesson.recommendation],
            ai_failure_analysis="; ".join(lesson.rules),
            ai_learned_rules=list(lesson.rules),
            kb_version="v2",
            is_trusted=lesson.is_trusted,
            outcome_class=lesson.recommendation,
        )
    return lessons
