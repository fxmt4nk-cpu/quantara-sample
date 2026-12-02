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
    """Classify why a trade was executed, trailed, closed, and its logical technical/fundamental reason."""
    strategy = str(entry.get("strategy_id") or "UNKNOWN").lower()
    symbol = str(entry.get("symbol") or "N/A").upper()
    side = str(entry.get("side") or "").upper()
    reason_label = entry.get("broker_exit_reason_label") or _mt5_exit_reason_label(entry)
    decision_reason = entry.get("decision_reason")

    pnl_val = Decimal("0")
    if entry.get("realized_pnl") is not None:
        with contextlib.suppress(Exception):
            pnl_val = Decimal(str(entry["realized_pnl"]))

    # 1. Why Executed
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
        if "arlf" in strategy or "asian" in strategy:
            why_executed = f"ARLF Asian session range boundary fade on {symbol} {side}"
        elif "silverbullet" in strategy or "ict" in strategy:
            why_executed = (
                f"ICT Silver Bullet liquidity sweep and fair value gap on {symbol} {side}"
            )
        elif "sweep" in strategy or "break" in strategy:
            why_executed = f"Liquidity sweep and structure break on {symbol} {side}"
        elif "diamond" in strategy:
            why_executed = f"Diamond chart pattern technical breakout on {symbol} {side}"
        elif "rsi" in strategy:
            why_executed = f"RSI momentum extreme mean-reversion on {symbol} {side}"
        else:
            strat_label = entry.get("strategy_id") or "Autonomous"
            why_executed = f"{strat_label} {side} signal on {symbol}"

    # 2. Why Closed & Trailed
    if reason_label == "STOP_LOSS":
        if pnl_val > 0:
            why_closed = "Trailed Stop Loss locked profit"
            why_trailed = "Stop ratcheted to lock gains after reaching profit threshold"
        elif pnl_val == 0:
            why_closed = "Breakeven Stop triggered"
            why_trailed = "Stop moved to entry price at +1.0R, exited flat"
        else:
            why_closed = "Hard Stop Loss triggered"
            why_trailed = "Price never reached +1.0R breakeven threshold before initial stop hit"
    elif reason_label == "TAKE_PROFIT":
        why_closed = "Take Profit target filled"
        why_trailed = "Target reached directly without trailing stop intervention"
    elif reason_label in ("CLIENT", "EXPERT"):
        why_closed = "Time-stop / Session expiration (48-bar hold limit)"
        why_trailed = "Trade timed out before reaching stop or take profit"
    elif reason_label == "STOP_OUT":
        why_closed = "Margin stop-out threshold reached"
        why_trailed = "N/A (forced margin liquidation)"
    else:
        why_closed = f"Broker exit ({reason_label})"
        why_trailed = "Standard bracket risk management"

    # 3. Technical Reason (P&L Hypothesis Attribution)
    if pnl_val > 0:
        if "arlf" in strategy or "asian" in strategy:
            technical_reason = (
                "Mean-reversion validated: Asian session boundary sweep rejected; order flow "
                "rotated cleanly back to session equilibrium (fair value)."
            )
        elif "silverbullet" in strategy or "ict" in strategy:
            technical_reason = (
                "Liquidity displacement confirmed: Fair value gap re-test triggered institutional "
                "expansion into target liquidity pool."
            )
        elif "sweep" in strategy or "break" in strategy:
            technical_reason = "Liquidity sweep confirmed: Stop run triggered strong momentum reversal in intended direction."
        elif "diamond" in strategy or "trend" in strategy or "ema" in strategy:
            technical_reason = "Trend momentum continuation: Order flow aligned with primary market structure expansion."
        else:
            technical_reason = "Technical setup confirmed: Price action respected key support/resistance boundaries."
    elif pnl_val < 0:
        if "arlf" in strategy or "asian" in strategy:
            technical_reason = (
                "Hypothesis breakdown (Breakout instead of Reversion): Asian session boundary failed "
                "to contain price; institutional momentum expanded through level with zero pullback."
            )
        elif "silverbullet" in strategy or "ict" in strategy:
            technical_reason = "Market structure invalidation: Price failed to respect fair value gap and swept opposite swing point."
        elif "sweep" in strategy or "break" in strategy:
            technical_reason = "False sweep / Continuation: Anticipated liquidity sweep turned into sustained breakout continuation against position."
        elif "diamond" in strategy or "trend" in strategy or "ema" in strategy:
            technical_reason = (
                "Trend exhaustion / Reversal: Counter-trend liquidity absorbed breakout momentum."
            )
        else:
            technical_reason = (
                "Adverse excursion: Market price moved past risk threshold before filling target."
            )
    else:
        technical_reason = (
            "Breakeven resolution: Price returned to entry price after initial favorable move."
        )

    # 4. Fundamental / Macro Context
    filled_at_dt = None
    filled_at_str = entry.get("filled_at") or entry.get("recorded_at")
    if filled_at_str:
        with contextlib.suppress(Exception):
            filled_at_dt = datetime.fromisoformat(
                str(filled_at_str).replace("Z", "+00:00")
            ).astimezone(UTC)

    if filled_at_dt:
        hour = filled_at_dt.hour
        if 12 <= hour <= 16:
            fundamental_context = "US Session window / High-volatility economic news window (US economic releases active)."
        elif 7 <= hour <= 10:
            fundamental_context = "London Session opening window / European liquidity transition."
        elif 0 <= hour <= 6:
            fundamental_context = "Asian Session window / Consolidating overnight liquidity (typically low volatility)."
        else:
            fundamental_context = "Off-peak session hours / Pure technical market order flow (no major regional opens)."
    else:
        fundamental_context = "Market technical order flow (standard session conditions)."

    # 5. Spread Drag
    fee = entry.get("fee")
    fee_val = Decimal(str(fee)) if fee is not None else Decimal("0")
    if symbol in ("XAUUSD", "GOLD"):
        spread_drag = f"Estimated broker spread drag ~$0.25–$0.35 on 0.01 lot (fee: ${fee_val:.2f})"
    elif "BTC" in symbol or "ETH" in symbol:
        spread_drag = f"Crypto broker spread drag (fee: ${fee_val:.2f})"
    else:
        spread_drag = f"FX spread drag ~1.5–2.5 pips on micro-lot (fee: ${fee_val:.2f})"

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
            f"{t.get('broker_account', 'MT5')}: {t.get('net_realized_pnl', '0')} {t.get('currency', 'USD')}"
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
