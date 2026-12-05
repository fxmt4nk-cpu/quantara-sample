"""Formatting helpers for scheduled execution-journal reports."""

from __future__ import annotations

import contextlib
import json
import os
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from quantara.analytics.pnl_attribution import mask_account_identifier
from quantara.trading.accountability import normalize_exit_reason_code

HISTORICAL_ANALYSIS_DAYS = 90
MIN_PATTERN_SAMPLE = 5
MIN_RECOMMENDATION_SAMPLE = 20


def historical_pattern_insights(
    executions: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Summarize attributed cohorts; recommend review only with a meaningful sample."""
    groups: dict[tuple[str, str, str, str, str], list[Decimal]] = {}
    for entry in executions:
        strategy, symbol, side = (
            entry.get("strategy_id"),
            entry.get("symbol"),
            entry.get("side"),
        )
        if not strategy or not symbol or not side or entry.get("realized_pnl") is None:
            continue
        pnl = Decimal(str(entry["realized_pnl"]))
        if not pnl.is_finite():
            raise ValueError("Historical realized P&L must be finite")
        key = (
            str(entry.get("broker_account") or "UNKNOWN"),
            str(entry.get("fee_currency") or "UNKNOWN"),
            str(strategy),
            str(symbol),
            str(side),
        )
        groups.setdefault(key, []).append(pnl)

    patterns = []
    for (account, currency, strategy, symbol, side), outcomes in sorted(groups.items()):
        if len(outcomes) < MIN_PATTERN_SAMPLE:
            continue
        wins = sum(outcome > 0 for outcome in outcomes)
        losses = sum(outcome < 0 for outcome in outcomes)
        net = sum(outcomes, Decimal("0"))
        recommendation = None
        if len(outcomes) >= MIN_RECOMMENDATION_SAMPLE and net < 0 and losses > wins:
            recommendation = (
                f"Review this strategy/symbol/side cohort; {losses} of {len(outcomes)} "
                f"trades lost and net realized P&L was {net} {currency}."
            )
        patterns.append(
            {
                "strategy_id": strategy,
                "symbol": symbol,
                "side": side,
                "broker_account": account,
                "currency": currency,
                "sample_count": len(outcomes),
                "winning_trades": wins,
                "losing_trades": losses,
                "net_realized_pnl": str(net),
                "recommendation": recommendation,
            }
        )
    return patterns


_MT5_EXIT_REASONS = {
    0: "CLIENT",
    1: "MOBILE",
    2: "WEB",
    3: "EXPERT",
    4: "STOP_LOSS",
    5: "TAKE_PROFIT",
    6: "STOP_OUT",
    7: "ROLLOVER",
    8: "VARIATION_MARGIN",
    9: "SPLIT",
    10: "CORPORATE_ACTION",
}


def _mt5_exit_reason_label(entry: Mapping[str, Any]) -> str:
    reason = entry.get("broker_exit_reason")
    return _MT5_EXIT_REASONS.get(reason, "UNKNOWN") if isinstance(reason, int) else "UNKNOWN"


def classify_trade_outcome(entry: Mapping[str, Any]) -> dict[str, str]:
    """Evidence-only trade outcome summary (never guesses from strategy name or canned estimates)."""
    strategy = str(entry.get("strategy_id") or "UNKNOWN")
    symbol = str(entry.get("symbol") or "N/A").upper()
    side = str(entry.get("side") or "").upper()
    reason_label = str(
        entry.get("exit_reason_code")
        or entry.get("broker_exit_reason_label")
        or _mt5_exit_reason_label(entry)
    )
    exit_detail = entry.get("exit_reason_detail")
    decision_reason = entry.get("decision_reason")
    data_mode = str(entry.get("data_mode") or "UNKNOWN")
    evidence_grade = str(entry.get("evidence_grade") or "UNKNOWN")

    pnl_val = Decimal("0")
    raw_pnl = entry.get("net_pnl") if entry.get("net_pnl") is not None else entry.get("realized_pnl")
    if raw_pnl is not None:
        with contextlib.suppress(Exception):
            pnl_val = Decimal(str(raw_pnl))

    # 1. Why Executed (strictly from recorded decision_reason; never guessed from strategy name)
    why_executed = None
    if decision_reason:
        try:
            parsed = (
                json.loads(decision_reason) if isinstance(decision_reason, str) else decision_reason
            )
            if isinstance(parsed, dict):
                rule = parsed.get("rule") or parsed.get("trigger")
                regime = parsed.get("regime")
                indicators = parsed.get("indicators")
                parts = []
                if rule:
                    parts.append(f"Trigger: {rule}")
                if regime:
                    parts.append(f"Regime: {regime}")
                if indicators:
                    parts.append(f"Indicators: {indicators}")
                if parts:
                    why_executed = " | ".join(parts)
        except Exception:
            why_executed = str(decision_reason)

    if not why_executed:
        why_executed = f"unknown (no decision record for {strategy} {side} {symbol})"

    # 2. Why Closed & Trailed (strictly from recorded exit_reason_code / detail)
    norm_code = normalize_exit_reason_code(reason_label)
    if exit_detail:
        why_closed = f"{norm_code}: {exit_detail}"
    elif norm_code != "UNKNOWN":
        why_closed = f"{norm_code} (recorded exit code)"
    elif reason_label and reason_label != "UNKNOWN":
        why_closed = f"Broker/client exit ({reason_label})"
    else:
        why_closed = "unknown"

    trail_note = entry.get("trail_event")
    if trail_note:
        why_trailed = str(trail_note)
    elif norm_code == "STOP_LOSS" and exit_detail and "trail" in str(exit_detail).lower():
        why_trailed = str(exit_detail)
    else:
        why_trailed = "unknown (no trailing stop event recorded)"

    # 3. Technical Reason (evidence-only, no strategy-name keyword guessing)
    fill_ratio = entry.get("fill_ratio")
    evidence_parts = [f"mode={data_mode}", f"grade={evidence_grade}", f"exit={norm_code}"]
    if fill_ratio is not None and Decimal(str(fill_ratio)) < Decimal("1"):
        evidence_parts.append(f"partial_fill={fill_ratio}")
    if norm_code == "UNKNOWN":
        technical_reason = f"unknown ({', '.join(evidence_parts)}, net_pnl={pnl_val:.2f})"
    else:
        technical_reason = f"Measured execution outcome ({', '.join(evidence_parts)}, net_pnl={pnl_val:.2f})"

    # 4. Fundamental / Macro Context (UTC timestamp only unless macro event attached)
    filled_at_dt = None
    filled_at_str = entry.get("filled_at") or entry.get("recorded_at")
    if filled_at_str:
        with contextlib.suppress(Exception):
            filled_at_dt = datetime.fromisoformat(
                str(filled_at_str).replace("Z", "+00:00")
            ).astimezone(UTC)

    macro_event = entry.get("macro_event")
    if macro_event:
        fundamental_context = str(macro_event)
    elif filled_at_dt:
        fundamental_context = f"UTC hour {filled_at_dt.hour:02d}:00 (macro context unknown)"
    else:
        fundamental_context = "unknown"

    # 5. Actual Measured Costs (never canned spread estimates)
    entry_fee = Decimal(str(entry.get("entry_fee") or "0"))
    exit_fee = Decimal(str(entry.get("exit_fee") or "0"))
    slippage = Decimal(str(entry.get("slippage") or "0"))
    fee_val = Decimal(str(entry.get("fee") or "0"))
    total_fees = entry_fee + exit_fee if (entry_fee or exit_fee) else fee_val
    spread_drag = (
        f"measured fees=${total_fees:.4f} (entry=${entry_fee:.4f}, exit=${exit_fee:.4f}), "
        f"slippage=${slippage:.4f}"
    )

    return {
        "why_executed": why_executed,
        "why_trailed": why_trailed,
        "why_closed": why_closed,
        "technical_reason": technical_reason,
        "fundamental_context": fundamental_context,
        "spread_drag": spread_drag,
    }


def format_journal_telegram_message(
    executions: Sequence[Mapping[str, Any]],
    *,
    window_start: datetime,
    window_end: datetime,
    realized_totals: Sequence[Mapping[str, Any]],
) -> str:
    """Format rich Telegram message summary with logical trade attribution."""
    start_str = window_start.strftime("%Y-%m-%d %H:%M UTC")
    end_str = window_end.strftime("%Y-%m-%d %H:%M UTC")
    ist_end = (window_end + timedelta(hours=5, minutes=30)).strftime("%H:%M IST")

    closed_trades = [e for e in executions if e.get("realized_pnl") is not None]
    wins = sum(1 for e in closed_trades if Decimal(str(e["realized_pnl"])) > 0)
    losses = sum(1 for e in closed_trades if Decimal(str(e["realized_pnl"])) < 0)
    total_closed = len(closed_trades)
    win_rate = (wins / total_closed * 100) if total_closed else 0.0

    totals_str = "None"
    if realized_totals:
        totals_str = ", ".join(
            f"{mask_account_identifier(str(t.get('broker_account') or 'MT5'))}: "
            f"{t.get('net_realized_pnl', '0')} {t.get('currency', 'USD')}"
            for t in realized_totals
        )

    lines = [
        "📊 <b>QUANTARA 24H TRADE JOURNAL REPORT</b>",
        f"📅 <b>Window</b>: <code>{start_str} ➔ {end_str} ({ist_end})</code>",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━",
        f"• <b>Total Closed</b>: <code>{total_closed}</code> (Wins: <b>{wins}</b> | Losses: <b>{losses}</b> | Win Rate: <b>{win_rate:.1f}%</b>)",
        f"• <b>Net Realized PnL</b>: <b>{totals_str}</b>",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━",
    ]

    for idx, trade in enumerate(reversed(closed_trades[-8:]), 1):
        pnl = Decimal(str(trade.get("realized_pnl") or "0"))
        sign = "+" if pnl > 0 else ""
        icon = "🟢" if pnl > 0 else ("🔴" if pnl < 0 else "⚪")
        sym = trade.get("symbol") or "MT5"
        side = trade.get("side") or "DEAL"
        attrs = trade.get("logical_outcome") or classify_trade_outcome(trade)

        lines.extend(
            [
                f"\n{icon} <b>Trade #{idx}: {sym} {side}</b> (PnL: <b>{sign}${pnl:.2f}</b>)",
                f"• <b>Why Executed</b>: {attrs['why_executed']}",
                f"• <b>Why Trailed</b>: {attrs['why_trailed']}",
                f"• <b>Why Closed</b>: {attrs['why_closed']}",
                f"• <b>Technical Reason</b>: <i>{attrs['technical_reason']}</i>",
                f"• <b>Fundamental Context</b>: <i>{attrs['fundamental_context']}</i>",
                f"• <b>Spread Drag</b>: <code>{attrs['spread_drag']}</code>",
            ]
        )

    if total_closed > 8:
        lines.append(
            f"\n<i>... and {total_closed - 8} more trades included in attached JSON audit.</i>"
        )

    return "\n".join(lines)


def _utc_iso(value: datetime, field_name: str) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")
    return value.astimezone(UTC).isoformat()


def _read_report_state(
    state_file: Path,
) -> tuple[datetime | None, tuple[datetime, datetime] | None]:
    if not state_file.exists():
        return None, None
    state = json.loads(state_file.read_text(encoding="utf-8"))
    if not isinstance(state, dict):
        raise ValueError("Journal report state must be a JSON object")
    last_success = state.get("last_successful_window_end")
    pending = state.get("pending_window")
    last_success_dt = (
        datetime.fromisoformat(last_success) if isinstance(last_success, str) else None
    )
    if last_success is not None and last_success_dt is None:
        raise ValueError("Invalid last_successful_window_end in journal report state")
    if last_success_dt is not None:
        _utc_iso(last_success_dt, "last_successful_window_end")
    if pending is None:
        return last_success_dt, None
    if not isinstance(pending, dict):
        raise ValueError("Invalid pending_window in journal report state")
    start = pending.get("start")
    end = pending.get("end")
    if not isinstance(start, str) or not isinstance(end, str):
        raise ValueError("Invalid pending report timestamps in journal report state")
    start_dt = datetime.fromisoformat(start)
    end_dt = datetime.fromisoformat(end)
    _utc_iso(start_dt, "pending_window.start")
    _utc_iso(end_dt, "pending_window.end")
    if start_dt >= end_dt:
        raise ValueError("Pending journal report end must be after its start")
    return last_success_dt, (start_dt.astimezone(UTC), end_dt.astimezone(UTC))


def _write_report_state(
    state_file: Path,
    last_success: datetime | None,
    pending: tuple[datetime, datetime] | None,
) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "last_successful_window_end": _utc_iso(last_success, "last_success")
        if last_success is not None
        else None,
        "pending_window": (
            {
                "start": _utc_iso(pending[0], "pending_window.start"),
                "end": _utc_iso(pending[1], "pending_window.end"),
            }
            if pending is not None
            else None
        ),
    }
    temporary_path: Path | None = None
    try:
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=state_file.parent,
            prefix=".journal-report-",
            delete=False,
        ) as state:
            temporary_path = Path(state.name)
            json.dump(payload, state, indent=2)
            state.flush()
            os.fsync(state.fileno())
        if temporary_path is None:
            raise RuntimeError("Failed to prepare journal report state file")
        os.replace(temporary_path, state_file)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def prepare_report_window(state_file: Path, now: datetime) -> tuple[datetime, datetime]:
    """Return a pending interval, preserving it across failed report deliveries."""
    now_utc = datetime.fromisoformat(_utc_iso(now, "now"))
    last_success, pending = _read_report_state(state_file)
    if pending is not None:
        return pending
    window_start = last_success or now_utc - timedelta(hours=24)
    if window_start >= now_utc:
        raise ValueError("Report time must be after the last successful report window")
    window = (window_start.astimezone(UTC), now_utc)
    _write_report_state(state_file, last_success, window)
    return window


def mark_report_sent(
    state_file: Path,
    window_start: datetime,
    window_end: datetime,
) -> None:
    """Advance the durable report cursor only after Telegram confirms delivery."""
    last_success, pending = _read_report_state(state_file)
    expected_window = (
        datetime.fromisoformat(_utc_iso(window_start, "window_start")),
        datetime.fromisoformat(_utc_iso(window_end, "window_end")),
    )
    if pending != expected_window:
        raise ValueError("Cannot mark a journal report successful without its pending window")
    _write_report_state(state_file, expected_window[1], None)


def build_trade_journal_report(
    executions: Sequence[Mapping[str, Any]],
    *,
    order_events: Sequence[Mapping[str, Any]],
    reconciliation_events: Sequence[Mapping[str, Any]],
    window_start: datetime,
    window_end: datetime,
    generated_at: datetime,
    historical_executions: Sequence[Mapping[str, Any]] = (),
) -> tuple[bytes, str]:
    """Return a lossless JSON export and short Telegram caption."""
    start_iso = _utc_iso(window_start, "window_start")
    end_iso = _utc_iso(window_end, "window_end")
    generated_iso = _utc_iso(generated_at, "generated_at")
    if window_start >= window_end:
        raise ValueError("window_end must be after window_start")

    realized_totals: dict[tuple[str, str], Decimal] = {}
    realized_count = 0
    for entry in executions:
        if entry.get("realized_pnl") is None:
            continue
        key = (
            str(entry.get("broker_account") or "UNKNOWN"),
            str(entry.get("fee_currency") or "UNKNOWN"),
        )
        realized_totals[key] = realized_totals.get(key, Decimal("0")) + Decimal(
            str(entry["realized_pnl"])
        )
        realized_count += 1
    all_records = [*executions, *order_events, *reconciliation_events]
    unattributed_count = sum(1 for entry in all_records if entry.get("strategy_id") is None)
    reported_executions = []
    for entry in executions:
        is_exit = entry.get("execution_kind") == "MT5_EXIT"
        exit_label = _mt5_exit_reason_label(entry) if is_exit else None
        item = dict(entry)
        item["broker_exit_reason_label"] = exit_label
        item["logical_outcome"] = classify_trade_outcome(item)
        reported_executions.append(item)
    patterns = historical_pattern_insights(historical_executions)
    recommendations = sum(pattern["recommendation"] is not None for pattern in patterns)
    entries_json = json.dumps(
        [reported_executions, order_events, reconciliation_events, patterns],
        default=str,
        ensure_ascii=False,
        sort_keys=True,
    )
    report_id = sha256(f"{start_iso}|{end_iso}|{entries_json}".encode()).hexdigest()[:16]
    payload = {
        "report_type": "trade_execution_journal",
        "report_id": report_id,
        "generated_at": generated_iso,
        "window": {"start": start_iso, "end": end_iso},
        "record_count": len(all_records),
        "execution_count": len(executions),
        "order_event_count": len(order_events),
        "reconciliation_event_count": len(reconciliation_events),
        "unattributed_record_count": unattributed_count,
        "realized_pnl_record_count": realized_count,
        "realized_pnl_totals": [
            {
                "broker_account": account,
                "currency": currency,
                "net_realized_pnl": str(total),
            }
            for (account, currency), total in sorted(realized_totals.items())
        ],
        "historical_analysis_days": HISTORICAL_ANALYSIS_DAYS,
        "historical_patterns": patterns,
        "executions": reported_executions,
        "order_events": list(order_events),
        "reconciliation_events": list(reconciliation_events),
    }
    document = json.dumps(payload, default=str, ensure_ascii=False, indent=2).encode("utf-8")
    caption = (
        f"Trade journal: {len(all_records)} records "
        f"({len(executions)} fills, {len(order_events)} order events, "
        f"{len(reconciliation_events)} reconciliations), {start_iso} to {end_iso}."
    )
    caption = f"Report {report_id}. {caption}"
    if realized_totals:
        totals = ", ".join(
            f"{account}/{currency}: {total}"
            for (account, currency), total in sorted(realized_totals.items())
        )
        caption += f" Net realized P&L by account/currency: {totals}."
    if unattributed_count:
        caption += f" Unattributed records: {unattributed_count}."
    caption += f" {recommendations} historical cohort(s) flagged for review."
    return document, caption
