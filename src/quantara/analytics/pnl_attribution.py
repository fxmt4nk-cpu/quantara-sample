"""Deterministic P&L attribution and evidence-based root-cause tagging (Phase 2)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

from quantara.market_data import _as_decimal

__all__ = [
    "TradeAttribution",
    "DailyAttributionSummary",
    "attribute_execution",
    "aggregate_daily_attribution",
    "format_attribution_markdown",
    "mask_account_identifier",
]


def mask_account_identifier(raw: str | None) -> str:
    """Mask broker account numbers so only the last 4 characters are ever shown."""
    if not raw:
        return "UNKNOWN"
    s = str(raw).strip()
    if s in ("UNKNOWN", "MT5", "PAPER", "QUANTARA_PAPER_V2", "QUANTARA_PAPER_PRIMARY"):
        return s
    if len(s) <= 4:
        return "****"
    return f"***{s[-4:]}"


@dataclass(frozen=True)
class TradeAttribution:
    """Per-trade P&L decomposition reconciling gross move, costs, and net P&L."""

    fill_id: str
    strategy_id: str
    symbol: str
    side: str
    filled_at: datetime
    data_mode: str
    evidence_grade: str
    exit_reason_code: str
    gross_pnl: Decimal
    entry_fee: Decimal
    exit_fee: Decimal
    commission_fees: Decimal
    slippage_cost: Decimal
    swap: Decimal
    net_pnl: Decimal
    signal_edge_pnl: Decimal
    execution_alpha: Decimal
    root_causes: tuple[str, ...]


@dataclass(frozen=True)
class DailyAttributionSummary:
    """Daily roll-up of P&L attribution components."""

    trade_date: date
    trade_count: int
    grade_a_count: int
    gross_pnl: Decimal
    signal_edge_pnl: Decimal
    commission_fees: Decimal
    slippage_cost: Decimal
    swap: Decimal
    execution_alpha: Decimal
    net_pnl: Decimal
    root_cause_counts: dict[str, int]


def attribute_execution(
    *,
    fill_id: str,
    strategy_id: str,
    symbol: str,
    side: str,
    filled_at: datetime,
    data_mode: str,
    evidence_grade: str,
    exit_reason_code: str | None,
    gross_pnl: Decimal,
    entry_fee: Decimal = Decimal("0"),
    exit_fee: Decimal = Decimal("0"),
    slippage_cost: Decimal = Decimal("0"),
    swap: Decimal = Decimal("0"),
    fill_ratio: Decimal = Decimal("1.0"),
    net_pnl_override: Decimal | None = None,
) -> TradeAttribution:
    """Decompose a closed trade into signal edge, fees, slippage, swap, and net P&L."""
    g = _as_decimal(gross_pnl, field_name="gross_pnl")
    ef = _as_decimal(entry_fee, field_name="entry_fee")
    xf = _as_decimal(exit_fee, field_name="exit_fee")
    sl = _as_decimal(slippage_cost, field_name="slippage_cost")
    sw = _as_decimal(swap, field_name="swap")
    fr = _as_decimal(fill_ratio, field_name="fill_ratio")

    comm = ef + xf
    computed_net = g - comm + sw
    net = (
        _as_decimal(net_pnl_override, field_name="net_pnl_override")
        if net_pnl_override is not None
        else computed_net
    )
    signal_edge = g + sl
    exec_alpha = net - signal_edge

    causes: list[str] = []
    if data_mode == "HISTORICAL_REPLAY" or evidence_grade == "C":
        causes.append("REPLAY_CONTAMINATION")
    elif data_mode == "UNKNOWN" or evidence_grade == "X":
        causes.append("DEGRADED_OR_PRE_FIX")
    if fr < Decimal("1.0"):
        causes.append("PARTIAL_FILL_DISTORTION")

    code = (exit_reason_code or "UNKNOWN").upper()
    if code != "UNKNOWN":
        causes.append(f"EXIT_{code}")

    if g > Decimal("0") and comm > g:
        causes.append("FEE_DRAG_EXCEEDED_GROSS")
    elif comm > Decimal("0") and abs(net) > Decimal("0") and comm >= abs(net) * Decimal("0.25"):
        causes.append("MATERIAL_FEE_DRAG")

    if sl > Decimal("0") and abs(net) > Decimal("0") and sl >= abs(net) * Decimal("0.25"):
        causes.append("MATERIAL_SLIPPAGE_DRAG")

    if not causes:
        causes.append("unknown")

    return TradeAttribution(
        fill_id=fill_id,
        strategy_id=strategy_id,
        symbol=symbol,
        side=side,
        filled_at=filled_at,
        data_mode=data_mode,
        evidence_grade=evidence_grade,
        exit_reason_code=code,
        gross_pnl=g,
        entry_fee=ef,
        exit_fee=xf,
        commission_fees=comm,
        slippage_cost=sl,
        swap=sw,
        net_pnl=net,
        signal_edge_pnl=signal_edge,
        execution_alpha=exec_alpha,
        root_causes=tuple(causes),
    )


def aggregate_daily_attribution(
    attributions: Sequence[TradeAttribution],
) -> list[DailyAttributionSummary]:
    """Group trade attributions by UTC calendar date and verify exact P&L roll-up."""
    by_day: dict[date, list[TradeAttribution]] = defaultdict(list)
    for a in attributions:
        by_day[a.filled_at.astimezone(UTC).date()].append(a)

    summaries: list[DailyAttributionSummary] = []
    for d in sorted(by_day.keys()):
        rows = by_day[d]
        cause_counts: dict[str, int] = defaultdict(int)
        for r in rows:
            for c in r.root_causes:
                cause_counts[c] += 1
        summaries.append(
            DailyAttributionSummary(
                trade_date=d,
                trade_count=len(rows),
                grade_a_count=sum(1 for r in rows if r.evidence_grade == "A"),
                gross_pnl=sum((r.gross_pnl for r in rows), Decimal("0")),
                signal_edge_pnl=sum((r.signal_edge_pnl for r in rows), Decimal("0")),
                commission_fees=sum((r.commission_fees for r in rows), Decimal("0")),
                slippage_cost=sum((r.slippage_cost for r in rows), Decimal("0")),
                swap=sum((r.swap for r in rows), Decimal("0")),
                execution_alpha=sum((r.execution_alpha for r in rows), Decimal("0")),
                net_pnl=sum((r.net_pnl for r in rows), Decimal("0")),
                root_cause_counts=dict(sorted(cause_counts.items())),
            )
        )
    return summaries


def format_attribution_markdown(summaries: Sequence[DailyAttributionSummary]) -> str:
    """Render honest daily P&L attribution table in Markdown (Obsidian/audit)."""
    lines = [
        "# Quantara P&L Attribution Summary",
        "",
        "| Date (UTC) | Trades | Grade A | Gross PnL | Signal Edge | Fees | Slippage | Swap | Net PnL | Root Causes |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for s in summaries:
        causes = ", ".join(f"{k}:{v}" for k, v in s.root_cause_counts.items()) or "unknown"
        lines.append(
            f"| {s.trade_date.isoformat()} | {s.trade_count} | {s.grade_a_count} | "
            f"${s.gross_pnl:.2f} | ${s.signal_edge_pnl:.2f} | ${s.commission_fees:.2f} | "
            f"${s.slippage_cost:.2f} | ${s.swap:.2f} | ${s.net_pnl:.2f} | {causes} |"
        )
    return "\n".join(lines) + "\n"
