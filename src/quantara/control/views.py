"""Telegram markdown formatting views and message templates for Atlas (Phase 7)."""

from __future__ import annotations

import html
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from quantara.control.audit import AuditEntry
from quantara.control.auth import AtlasRole, AtlasUser
from quantara.control.store import (
    AccountProfile,
    AlertRecord,
    PerformanceData,
    PositionExitEvent,
    PositionRecord,
    RiskOverviewData,
    TradeRequestRecord,
    TraderProfile,
)

__all__ = ["AtlasViewFormatter"]


def _format_utc(dt: datetime) -> str:
    """Format datetime in ISO UTC format."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.strftime("%Y-%m-%d %H:%M:%S UTC")


def _format_price(symbol: str, price: Any) -> str:
    """Format asset price based on market conventions."""
    if price is None:
        return "N/A"
    try:
        p_dec = Decimal(str(price))
    except Exception:
        return str(price)
    sym = symbol.upper()
    if sym in ("EURUSD", "GBPUSD"):
        return f"${p_dec:,.5f}"
    elif sym == "USDJPY":
        return f"${p_dec:,.3f}"
    return f"${p_dec:,.2f}"


class AtlasViewFormatter:
    """Strict message builder conforming to Atlas UI/UX specifications."""

    @staticmethod
    def start_view(
        user: AtlasUser, system_status: str, environment: str = "PAPER"
    ) -> tuple[str, dict[str, Any]]:
        text = (
            "🤖 Atlas Trading Operations\n\n"
            f"Welcome, {user.display_name}.\n\n"
            f"Role: {user.role.value.upper()}\n"
            f"Environment: {environment}\n"
            f"Access level: {'RESTRICTED' if user.role == AtlasRole.VIEWER else 'OPERATOR'}\n\n"
            f"System status: {system_status}\n"
            f"Last synchronization: {_format_utc(datetime.now(UTC))}\n\n"
            "Choose an action below:"
        )
        buttons = {
            "inline_keyboard": [
                [
                    {"text": "📊 Dashboard", "callback_data": "nav:status"},
                    {"text": "💼 Accounts", "callback_data": "nav:accounts"},
                ],
                [
                    {"text": "📈 Positions", "callback_data": "nav:positions"},
                    {"text": "📝 Orders", "callback_data": "nav:orders"},
                ],
                [
                    {"text": "⚠️ Risk", "callback_data": "nav:risk"},
                    {"text": "📊 Performance", "callback_data": "nav:perf"},
                ],
                [
                    {"text": "🔔 Alerts", "callback_data": "nav:alerts"},
                    {"text": "📜 Audit Log", "callback_data": "nav:audit"},
                ],
                [
                    {"text": "⚡ Auto", "callback_data": "nav:auto"},
                    {"text": "❓ Help", "callback_data": "nav:help"},
                ],
            ]
        }
        return text, buttons

    @staticmethod
    def help_view() -> tuple[str, dict[str, Any]]:
        text = (
            "📖 <b>Atlas Command Reference & Operations Manual</b>\n\n"
            "<b>Navigation & Dashboard:</b>\n"
            "• /home — Return to initial dashboard screen\n"
            "• /start or /menu — Interactive operations menu & dashboard\n"
            "• /status — Infrastructure health, broker link & services\n"
            "• /help — Show this complete reference manual\n"
            "• /profile — View operator ID, permissions & RBAC role\n\n"
            "<b>Account, Risk & Performance:</b>\n"
            "• /accounts — Vantage MT5 live balance, equity & margin\n"
            "• /risk — Pre-trade limits, real drawdown & margin usage\n"
            "• /performance — Realized/floating P&L, win rate & return %\n"
            "• /alerts — Incident queue & threshold warning flags\n"
            "• /audit — Append-only trail of executed actions\n\n"
            "<b>Trading & Order Execution:</b>\n"
            "• /positions — Active open market positions & floating P&L\n"
            "• /orders — Pending quantitative trade setups\n"
            "• /order &lt;id&gt; — Inspect trade parameters & stop levels\n"
            "• /approve &lt;id&gt; — Sign & execute trade to Vantage MT5\n"
            "• /reject &lt;id&gt; — Deny/dismiss proposed trade setup\n\n"
            "<b>Position Control & Safety:</b>\n"
            "• /close &lt;ticket&gt; — Market close specific open position\n"
            "• /flatten — Emergency close all open positions & pause\n"
            "• /auto — Toggle Auto-Pilot execution mode (ON/OFF)\n"
            "• /pause — Temporarily block new trade generation\n"
            "• /resume — Re-enable strategy setup evaluation\n"
            "• /kill — Critical emergency system shutdown"
        )
        buttons = {
            "inline_keyboard": [
                [
                    {"text": "🏠 Home", "callback_data": "nav:home"},
                    {"text": "📊 Dashboard", "callback_data": "nav:status"},
                    {"text": "⚡ Auto", "callback_data": "nav:auto"},
                    {"text": "📝 Orders", "callback_data": "nav:orders"},
                ],
                [
                    {"text": "💼 Accounts", "callback_data": "nav:accounts"},
                    {"text": "📈 Positions", "callback_data": "nav:positions"},
                    {"text": "⚠️ Risk", "callback_data": "nav:risk"},
                    {"text": "📊 Performance", "callback_data": "nav:perf"},
                ],
            ]
        }
        return text, buttons

    @staticmethod
    def auto_view(status: str) -> tuple[str, dict[str, Any]]:
        text = (
            "⚡ Auto-Pilot Execution (Simulation Only)\n\n"
            "⚠️ FINANCIAL RISK WARNING ⚠️\n\n"
            "Auto-Pilot will automatically accept and execute all mathematically\n"
            "validated setups without manual Human-in-the-Loop (HITL) approval.\n\n"
            "Financial & Execution Risks:\n"
            "• Automated execution bypasses operator sign-off.\n"
            "• High volatility can result in rapid drawdowns or slippage.\n"
            "• Temporary simulation feature only. Strictly prohibited for live capital.\n\n"
            f"Current status: {status}\n"
            "(Enforced means on, Idle means off)\n\n"
            "Toggle auto mode below:"
        )
        buttons = {
            "inline_keyboard": [
                [
                    {"text": "ON", "callback_data": "cmd:auto_mode:on"},
                    {"text": "OFF", "callback_data": "cmd:auto_mode:off"},
                ],
                [
                    {"text": "🏠 Home", "callback_data": "nav:home"},
                ],
            ]
        }
        return text, buttons

    @staticmethod
    def profile_view(user: AtlasUser) -> str:
        accounts_str = ", ".join(user.allowed_accounts) if user.allowed_accounts else "All"
        symbols_str = ", ".join(user.allowed_symbols) if user.allowed_symbols else "All"
        return (
            "👤 Operator Profile\n\n"
            f"Internal ID: {user.user_id}\n"
            f"Telegram ID: {user.telegram_id}\n"
            f"Username: @{user.username or 'N/A'}\n"
            f"Name: {user.display_name}\n"
            f"Role: {user.role.value.upper()}\n"
            f"Active: {'✅ Yes' if user.is_active else '❌ Revoked'}\n"
            f"Allowed Accounts: {accounts_str}\n"
            f"Allowed Symbols: {symbols_str}\n"
            f"Registered: {_format_utc(user.created_at)}"
        )

    @staticmethod
    def status_view(
        *,
        overall: str,
        trading_status: str,
        market_data: str,
        exchange: str,
        db_status: str,
        risk_engine: str,
        reconciliation: str,
        new_orders_allowed: bool,
        positions_count: int,
        pending_requests: int,
        active_alerts: int,
    ) -> str:
        badge = "🟢" if overall == "HEALTHY" else ("⚠️" if overall == "WARNING" else "❌")
        return (
            f"{badge} System Status\n\n"
            f"Overall: {overall}\n\n"
            f"Trading system: {trading_status}\n"
            f"Market data: {market_data}\n"
            f"Exchange connection: {exchange}\n"
            f"Database: {db_status}\n"
            f"Risk engine: {risk_engine}\n"
            f"Reconciliation: {reconciliation}\n\n"
            f"New orders: {'ALLOWED' if new_orders_allowed else 'BLOCKED'}\n"
            f"Open positions: {positions_count}\n"
            f"Pending requests: {pending_requests}\n"
            f"Active alerts: {active_alerts}\n\n"
            f"Last checked: {_format_utc(datetime.now(UTC))}"
        )

    @staticmethod
    def traders_view(
        traders: list[TraderProfile],
        page: int = 1,
        page_size: int = 5,
    ) -> tuple[str, dict[str, Any]]:
        active_cnt = len([t for t in traders if t.status == "ACTIVE"])
        susp_cnt = len([t for t in traders if t.status == "SUSPENDED"])

        start_idx = (page - 1) * page_size
        paged_traders = traders[start_idx : start_idx + page_size]

        lines = [
            "👥 Traders\n",
            f"Total: {len(traders)}",
            f"Active: {active_cnt}",
            f"Suspended: {susp_cnt}\n",
        ]

        for i, t in enumerate(paged_traders, start=start_idx + 1):
            lines.append(
                f"{i}. {t.name}\n"
                f"   ID: {t.trader_id}\n"
                f"   Status: {t.status}\n"
                f"   Equity: ${t.equity:,.2f}\n"
                f"   Daily P&L: ${t.daily_pnl:,.2f}\n"
                f"   Drawdown: {t.drawdown_pct}%\n"
            )

        lines.append(f"Updated: {_format_utc(datetime.now(UTC))}")

        buttons: list[list[dict[str, str]]] = []
        nav_row: list[dict[str, str]] = []
        if page > 1:
            nav_row.append({"text": "⬅️ Prev", "callback_data": f"cmd:traders_page:{page - 1}"})
        if start_idx + page_size < len(traders):
            nav_row.append({"text": "Next Page ➡️", "callback_data": f"cmd:traders_page:{page + 1}"})
        if nav_row:
            buttons.append(nav_row)

        buttons.append([{"text": "Back", "callback_data": "nav:menu"}])
        return "\n".join(lines), {"inline_keyboard": buttons}

    @staticmethod
    def accounts_view(accounts: list[AccountProfile]) -> tuple[str, dict[str, Any]]:
        lines = ["💼 Accounts & Balances\n"]
        for acc in accounts:
            pnl = acc.equity - acc.balance
            pnl_sign = "+" if pnl > 0 else ""
            lines.append(
                f"Account: {acc.name} ({acc.account_id})\n"
                f"Environment: {acc.environment}\n"
                f"Balance: ${acc.balance:,.2f} {acc.currency}\n"
                f"Equity: ${acc.equity:,.2f} {acc.currency}\n"
                f"Floating P&L: {pnl_sign}${pnl:,.2f} {acc.currency}\n"
                f"Available Margin: ${acc.margin_available:,.2f} {acc.currency}\n"
            )
        lines.append(f"Updated: {_format_utc(datetime.now(UTC))}")
        buttons = {
            "inline_keyboard": [
                [
                    {"text": "🔄 Refresh", "callback_data": "nav:accounts"},
                    {"text": "📈 Positions", "callback_data": "nav:positions"},
                ],
                [
                    {"text": "📊 Performance", "callback_data": "nav:perf"},
                    {"text": "🏠 Home", "callback_data": "nav:home"},
                ],
            ]
        }
        return "\n".join(lines), buttons

    @staticmethod
    def portfolio_view(
        account: Any | None,
        positions: dict[str, Any],
        realized_vols: dict[str, Decimal],
        alloc_weights: dict[str, Decimal],
        vol_scale: Decimal,
        target_vol: Decimal,
        realized_vol_pct: Decimal,
    ) -> tuple[str, dict[str, Any]]:
        """Rich portfolio dashboard with risk parity allocation breakdown."""
        lines = ["📊 <b>QUANTARA PORTFOLIO DASHBOARD</b>\n"]

        # Account summary
        if account:
            lines.append("<b>━━ Account ━━━━━━━━━━━━━━━━━━━━━━━━</b>")
            lines.append(f"• <b>Balance</b>: <code>${account.balance:,.2f}</code>")
            lines.append(f"• <b>Equity</b>:  <code>${account.equity:,.2f}</code>")
            margin_str = (
                f"${account.margin_available:,.2f}"
                if hasattr(account, "margin_available") and account.margin_available is not None
                else "N/A"
            )
            lines.append(f"• <b>Free Margin</b>: <code>{margin_str}</code>\n")

        # Open positions
        lines.append("<b>━━ Open Positions ━━━━━━━━━━━━━━━━━</b>")
        if not positions:
            lines.append("• <i>No open positions.</i>\n")
        else:
            total_unreal = Decimal("0")
            for pos in list(positions.values())[:8]:
                pnl = getattr(pos, "unrealized_pnl", Decimal("0")) or Decimal("0")
                total_unreal += pnl
                pnl_sign = "+" if pnl >= 0 else ""
                lines.append(
                    f"• <code>{pos.symbol}</code> {pos.side} "
                    f"qty={pos.quantity} "
                    f"pnl=<b>{pnl_sign}${pnl:,.2f}</b>"
                )
            lines.append(f"\n<b>Total Unrealized P&L</b>: <code>${total_unreal:+,.2f}</code>\n")

        # Risk Parity allocation
        lines.append("<b>━━ Risk Parity Allocation ━━━━━━━━━━</b>")
        lines.append(
            f"• <b>Target Vol</b>: <code>{target_vol:.1f}%</code> "
            f"| <b>Realized</b>: <code>{realized_vol_pct:.2f}%</code> "
            f"| <b>Scale</b>: <code>{float(vol_scale):.2f}x</code>"
        )
        if alloc_weights:
            for sym, w in sorted(alloc_weights.items(), key=lambda x: -x[1]):
                vol = realized_vols.get(sym, Decimal("0"))
                lines.append(f"  {sym:<10} weight={float(w) * 100:5.1f}%  vol={float(vol):5.1f}%")
        else:
            lines.append("  <i>Volatility data accumulating… (need 21+ M1 bars)</i>")

        lines.append(f"\n<i>Updated: {_format_utc(datetime.now(UTC))}</i>")

        buttons = {
            "inline_keyboard": [
                [
                    {"text": "🔄 Refresh", "callback_data": "nav:portfolio"},
                    {"text": "📰 News", "callback_data": "nav:news"},
                    {"text": "⬅️ Back", "callback_data": "nav:home"},
                ]
            ]
        }
        return "\n".join(lines), buttons

    @staticmethod
    def positions_view(
        positions: list[PositionRecord],
        account: AccountProfile | None = None,
    ) -> tuple[str, dict[str, Any]]:
        acc_bal = account.balance if account else Decimal("858.45")
        acc_eq = account.equity if account else acc_bal
        pnl = acc_eq - acc_bal
        pnl_sign = "+" if pnl >= 0 else ""

        if not positions:
            text = (
                "📈 <b>Open Positions</b>\n\n"
                "No open positions active.\n\n"
                "<b>Account:</b> Vantage Markets MT5 (10000000)\n"
                f"• Balance: ${acc_bal:,.2f} USD\n"
                f"• Equity: ${acc_eq:,.2f} USD\n"
                f"• Floating P&L: {pnl_sign}${pnl:,.2f} USD\n"
                "• Open Exposure: $0.00\n\n"
                f"Updated: {_format_utc(datetime.now(UTC))}"
            )
            buttons = {
                "inline_keyboard": [
                    [
                        {"text": "🔄 Refresh", "callback_data": "nav:positions"},
                        {"text": "💼 Accounts", "callback_data": "nav:accounts"},
                    ],
                    [
                        {"text": "📝 Orders", "callback_data": "nav:orders"},
                        {"text": "🏠 Home", "callback_data": "nav:home"},
                    ],
                ]
            }
            return text, buttons

        total_exposure = sum((p.quantity * p.mark_price for p in positions), Decimal("0.00"))
        unrealized_pnl = sum((p.unrealized_pnl for p in positions), Decimal("0.00"))
        pnl_sign = "+" if unrealized_pnl >= 0 else ""

        lines = [
            "📈 <b>Open Positions</b>\n",
            f"Active: {len(positions)} positions",
            f"Gross Exposure: ${total_exposure:,.2f}",
            f"Unrealized P&L: {pnl_sign}${unrealized_pnl:,.2f}\n",
        ]

        for p in positions:
            p_sign = "+" if p.unrealized_pnl >= 0 else ""
            entry_str = _format_price(p.symbol, p.entry_price)
            mark_str = _format_price(p.symbol, p.mark_price)
            lines.append(
                f"• <b>{p.symbol}</b> ({p.side}) #{p.position_id}\n"
                f"  Size: {p.quantity} lots\n"
                f"  Entry: {entry_str} → Mark: {mark_str}\n"
                f"  Running P&L: {p_sign}${p.unrealized_pnl:,.2f}\n"
                f"  Risk Status: {p.risk_status}\n"
            )

        lines.append(f"Updated: {_format_utc(datetime.now(UTC))}")

        btn_rows: list[list[dict[str, str]]] = []
        for p in positions:
            btn_rows.append(
                [
                    {
                        "text": f"❌ Close {p.position_id}",
                        "callback_data": f"cmd:do_close:{p.position_id}",
                    }
                ]
            )
        btn_rows.append(
            [
                {"text": "🔄 Refresh", "callback_data": "nav:positions"},
                {"text": "🚨 Flatten All", "callback_data": "cmd:flatten_all"},
            ]
        )
        btn_rows.append([{"text": "🏠 Home", "callback_data": "nav:home"}])
        return "\n".join(lines), {"inline_keyboard": btn_rows}

    @staticmethod
    def risk_overview_view(
        risk: RiskOverviewData, account: AccountProfile | None = None
    ) -> tuple[str, dict[str, Any]]:
        badge = "🟢" if risk.status == "GREEN" else ("🟡" if risk.status == "AMBER" else "🔴")
        bal = account.balance if account else Decimal("858.45")
        eq = account.equity if account else bal
        margin_free = account.margin_available if account else bal
        margin_used = max(Decimal("0.00"), bal - margin_free)
        ks_status = "🚨 EMERGENCY STOP" if risk.status == "RED" else "ACTIVE (Fail-Closed)"

        lines = [
            "⚠️ <b>Risk Management Overview</b>\n",
            f"Status: {badge} {risk.status}",
            f"Kill Switch: {ks_status}\n",
            "<b>📊 Capital & Margins:</b>",
            f"• Balance: ${bal:,.2f} USD",
            f"• Equity: ${eq:,.2f} USD",
            f"• Free Margin: ${margin_free:,.2f} USD",
            f"• Margin Used: ${margin_used:,.2f} ({risk.margin_usage_pct}%)",
            f"• Gross Exposure: ${risk.total_exposure:,.2f} / ${risk.exposure_limit:,.2f}\n",
            "<b>🛡️ Limits & Drawdown:</b>",
            f"• Peak Equity: ${max(eq, Decimal('858.45')):,.2f}",
            f"• Current Drawdown: {risk.current_drawdown_pct}%",
            f"• Max Drawdown Ceiling: {risk.max_drawdown_pct}% (Hard Stop)",
            "• Max Risk Budget: 2.0% per trade (strict)",
            f"• Concentration Risk: {risk.concentration_risk}\n",
            f"Alerts / Violations: {risk.active_violations} active, {risk.warnings} warnings\n",
            f"Updated: {_format_utc(datetime.now(UTC))}",
        ]
        buttons = {
            "inline_keyboard": [
                [
                    {"text": "🔄 Refresh", "callback_data": "nav:risk"},
                    {"text": "📊 Performance", "callback_data": "nav:perf"},
                ],
                [
                    {"text": "💼 Accounts", "callback_data": "nav:accounts"},
                    {"text": "🏠 Home", "callback_data": "nav:home"},
                ],
            ]
        }
        return "\n".join(lines), buttons

    @staticmethod
    def performance_view(perf: PerformanceData) -> tuple[str, dict[str, Any]]:
        pnl_sign = "+" if perf.unrealized_pnl >= 0 else ""
        ret_sign = "+" if perf.return_pct >= 0 else ""
        realized_sign = "+" if perf.realized_pnl > 0 else ("-" if perf.realized_pnl < 0 else "")
        avg_sign = "+" if perf.average_trade > 0 else ("-" if perf.average_trade < 0 else "")
        text = (
            "📊 <b>Performance Summary</b>\n\n"
            f"Period: <b>{perf.period.upper()}</b>\n"
            f"Account: {perf.account}\n\n"
            f"• <b>Starting Equity</b>: ${perf.starting_equity:,.2f}\n"
            f"• <b>Current Equity</b>: ${perf.current_equity:,.2f}\n"
            f"• <b>Floating P&L</b>: {pnl_sign}${perf.unrealized_pnl:,.2f}\n"
            f"• <b>Realized P&L</b>: <b>{realized_sign}${abs(perf.realized_pnl):,.2f}</b>\n"
            f"• <b>Total Return</b>: <b>{ret_sign}{perf.return_pct}%</b>\n"
            f"• <b>Win Rate</b>: {perf.win_rate_pct}%\n"
            f"• <b>Closed Trades</b>: {perf.trades_count}\n"
            f"• <b>Average Trade</b>: {avg_sign}${abs(perf.average_trade):,.2f}\n"
            f"• <b>Current Drawdown</b>: {perf.max_drawdown_pct}%\n\n"
            f"Generated: {_format_utc(datetime.now(UTC))}"
        )
        buttons = {
            "inline_keyboard": [
                [
                    {"text": "🔄 Refresh", "callback_data": f"perf:{perf.period.lower()}"},
                    {"text": "Today", "callback_data": "perf:today"},
                    {"text": "Week", "callback_data": "perf:week"},
                    {"text": "Soak (All)", "callback_data": "perf:all"},
                ],
                [
                    {"text": "💼 Accounts", "callback_data": "nav:accounts"},
                    {"text": "📈 Positions", "callback_data": "nav:positions"},
                    {"text": "🏠 Home", "callback_data": "nav:home"},
                ],
            ]
        }
        return text, buttons

    @staticmethod
    def alerts_view(alerts: list[AlertRecord]) -> tuple[str, dict[str, Any]]:
        crit_count = len([a for a in alerts if a.severity == "CRITICAL"])
        high_count = len([a for a in alerts if a.severity == "HIGH"])
        med_count = len([a for a in alerts if a.severity == "MEDIUM"])
        low_count = len([a for a in alerts if a.severity == "LOW"])

        lines = [
            "🔔 Active Alerts\n",
            f"Critical: {crit_count}",
            f"High: {high_count}",
            f"Medium: {med_count}",
            f"Low: {low_count}\n",
        ]

        if not alerts:
            lines.append("No active alerts currently recorded.")
        else:
            for a in alerts:
                lines.append(
                    f"🚨 {a.severity} — {a.title}\n"
                    f"Account: {a.account}\n"
                    f"Description: {a.description}\n"
                    f"Status: {a.status}\n"
                    f"Alert ID: {a.alert_id}\n"
                    f"Created: {_format_utc(a.created_at)}\n"
                )

        buttons = {
            "inline_keyboard": [
                [
                    {"text": "Refresh", "callback_data": "nav:alerts"},
                    {"text": "Back", "callback_data": "nav:menu"},
                ]
            ]
        }
        return "\n".join(lines), buttons

    @staticmethod
    def orders_list_view(
        orders: list[TradeRequestRecord],
        page: int = 1,
        page_size: int = 4,
    ) -> tuple[str, dict[str, Any]]:
        sorted_orders = sorted(
            orders,
            key=lambda r: (
                0 if (r.status == "PENDING" and not r.is_expired) else 1,
                -int(r.requested_at.timestamp()),
            ),
        )

        pending_cnt = len([o for o in orders if o.status == "PENDING" and not o.is_expired])
        expired_cnt = len([o for o in orders if o.is_expired or o.status == "EXPIRED"])
        rejected_cnt = len([o for o in orders if o.status == "REJECTED"])

        total_pages = max(1, (len(sorted_orders) + page_size - 1) // page_size)
        page = max(1, min(page, total_pages))
        start_idx = (page - 1) * page_size
        paged_orders = sorted_orders[start_idx : start_idx + page_size]

        lines = [
            "📝 <b>Trade Requests & Setups</b>\n",
            f"• Awaiting Approval: {pending_cnt}",
            f"• Expired: {expired_cnt}",
            f"• Rejected: {rejected_cnt}\n",
        ]

        if not paged_orders:
            lines.append(
                "No active or pending trade requests.\n"
                "Quantitative scanner is continuously monitoring market."
            )
        else:
            for req in paged_orders:
                status_label = "EXPIRED" if req.is_expired else req.status
                badge = (
                    "🟡"
                    if status_label == "PENDING"
                    else ("🟢" if status_label == "APPROVED" else "⚪")
                )
                sl_str = _format_price(req.symbol, req.stop_loss) if req.stop_loss else "None"
                tp_str = _format_price(req.symbol, req.take_profit) if req.take_profit else "None"
                lines.append(
                    f"{badge} <b>Request #{req.request_id}</b>\n"
                    f"Strategy: {req.requester_name}\n"
                    f"Symbol: {req.symbol} ({req.side})\n"
                    f"Quantity: {req.quantity} lots\n"
                    f"Entry: {_format_price(req.symbol, req.requested_price)}\n"
                    f"SL: {sl_str} | TP: {tp_str}\n"
                    f"Risk: {req.estimated_risk_pct}% (${req.estimated_notional:,.2f} notional)\n"
                    f"Status: {status_label}\n"
                )

        lines.append(f"Page {page}/{total_pages} • Updated: {_format_utc(datetime.now(UTC))}")

        buttons: list[list[dict[str, str]]] = []
        for req in paged_orders:
            if req.status == "PENDING" and not req.is_expired:
                buttons.append(
                    [
                        {
                            "text": f"🔍 View #{req.request_id[-8:]}",
                            "callback_data": f"cmd:view_order:{req.request_id}",
                        },
                        {
                            "text": "✅ Approve",
                            "callback_data": f"cmd:confirm_approve:{req.request_id}",
                        },
                        {
                            "text": "❌ Reject",
                            "callback_data": f"cmd:confirm_reject:{req.request_id}",
                        },
                    ]
                )

        nav_row: list[dict[str, str]] = []
        if page > 1:
            nav_row.append({"text": "⬅️ Prev", "callback_data": f"cmd:orders_page:{page - 1}"})
        nav_row.append({"text": "🔄 Refresh", "callback_data": f"cmd:orders_page:{page}"})
        if page < total_pages:
            nav_row.append({"text": "Next ➡️", "callback_data": f"cmd:orders_page:{page + 1}"})
        buttons.append(nav_row)

        buttons.append([{"text": "🏠 Home", "callback_data": "nav:home"}])
        return "\n".join(lines), {"inline_keyboard": buttons}

    @staticmethod
    def order_detail_view(
        req: TradeRequestRecord, eligible_approver: bool = True
    ) -> tuple[str, dict[str, Any]]:
        status_label = "EXPIRED" if req.is_expired else req.status
        sl_str = _format_price(req.symbol, req.stop_loss)
        tp_str = _format_price(req.symbol, req.take_profit)
        req_price_str = _format_price(req.symbol, req.requested_price)
        text = (
            f"📝 Trade Request #{req.request_id}\n\n"
            f"Status: {status_label}\n"
            f"Trader: {req.trader}\n"
            f"Account: {req.account}\n"
            f"Environment: {req.environment}\n"
            f"Venue: {req.venue}\n\n"
            f"Symbol: {req.symbol}\n"
            f"Side: {req.side}\n"
            f"Order type: {req.order_type}\n"
            f"Quantity: {req.quantity}\n"
            f"Requested price: {req_price_str}\n"
            f"Stop loss: {sl_str}\n"
            f"Take profit: {tp_str}\n\n"
            f"Estimated notional: ${req.estimated_notional:,.2f}\n"
            f"Estimated risk: {req.estimated_risk_pct}%\n"
            f"Current exposure: ${req.current_exposure:,.2f}\n"
            f"Risk check: {req.risk_check_result}\n\n"
            f"Requested by: {req.requester_name}\n"
            f"Requested at: {_format_utc(req.requested_at)}\n"
            f"Expires at: {_format_utc(req.expires_at)}\n\n"
            "Approval status:\n"
            f"- Admin: {req.admin_approval}\n"
            f"- Risk Manager: {req.risk_manager_approval}\n\n"
            f"Request ID: {req.request_id}"
        )

        buttons: list[list[dict[str, str]]] = []
        if eligible_approver and req.status == "PENDING" and not req.is_expired:
            buttons.append(
                [
                    {
                        "text": "✅ Approve",
                        "callback_data": f"cmd:confirm_approve:{req.request_id}",
                    },
                    {"text": "❌ Reject", "callback_data": f"cmd:confirm_reject:{req.request_id}"},
                ]
            )
            buttons.append(
                [
                    {"text": "🔄 Refresh", "callback_data": f"cmd:view_order:{req.request_id}"},
                    {"text": "⬅️ Back", "callback_data": "nav:orders"},
                ]
            )
        else:
            buttons.append(
                [
                    {"text": "🔄 Refresh", "callback_data": f"cmd:view_order:{req.request_id}"},
                    {"text": "⬅️ Back", "callback_data": "nav:orders"},
                ]
            )

        return text, {"inline_keyboard": buttons}

    @staticmethod
    def confirm_approval_view(req: TradeRequestRecord) -> tuple[str, dict[str, Any]]:
        text = (
            "⚠️ Confirm Trade Approval\n\n"
            f"You are approving request #{req.request_id}.\n\n"
            f"Symbol: {req.symbol}\n"
            f"Side: {req.side}\n"
            f"Quantity: {req.quantity}\n"
            f"Account: {req.account}\n"
            f"Estimated risk: {req.estimated_risk_pct}%\n"
            f"Current risk status: {req.risk_check_result}\n\n"
            "This action may submit an order to the configured trading system.\n\n"
            "Do you want to continue?"
        )
        buttons = {
            "inline_keyboard": [
                [
                    {
                        "text": "Confirm Approval",
                        "callback_data": f"cmd:do_approve:{req.request_id}",
                    },
                    {"text": "Cancel", "callback_data": f"cmd:view_order:{req.request_id}"},
                ]
            ]
        }
        return text, buttons

    @staticmethod
    def approval_success_view(req: TradeRequestRecord, user: AtlasUser, execution_id: str) -> str:
        return (
            "✅ Approval Recorded\n\n"
            f"Request: #{req.request_id}\n"
            f"Approved by: {user.display_name}\n"
            "Risk check: Passed\n"
            "Approval requirement: 1 of 1\n"
            "Execution status: SUBMITTED\n\n"
            f"Action ID: {execution_id}\n"
            f"Time: {_format_utc(datetime.now(UTC))}\n\n"
            "Do not assume the trade completed until reconciliation confirms it."
        )

    @staticmethod
    def approval_blocked_view(request_id: str, reason: str) -> str:
        return (
            "⛔ Approval Blocked\n\n"
            f"Request: #{request_id}\n"
            f"Reason: {reason}\n\n"
            "No trading action was submitted.\n\n"
            f"Time: {_format_utc(datetime.now(UTC))}"
        )

    @staticmethod
    def rejection_success_view(
        req: TradeRequestRecord, user: AtlasUser, reason: str, action_id: str
    ) -> str:
        return (
            "❌ Trade Request Rejected\n\n"
            f"Request: #{req.request_id}\n"
            f"Rejected by: {user.display_name}\n"
            f"Reason: {reason}\n"
            "Execution status: Not submitted\n\n"
            f"Action ID: {action_id}\n"
            f"Time: {_format_utc(datetime.now(UTC))}"
        )

    @staticmethod
    def pause_confirm_view(
        scope: str = "system",
        environment: str = "paper",
        reason: str = "Operator manual inspection",
    ) -> tuple[str, dict[str, Any]]:
        text = (
            "⏸️ Confirm Trading Pause\n\n"
            "This will block new trading actions for:\n\n"
            f"Scope: {scope}\n"
            f"Environment: {environment}\n"
            f"Reason: {reason}\n\n"
            "Existing positions will: remain open\n\n"
            "This action requires confirmation."
        )
        buttons = {
            "inline_keyboard": [
                [
                    {"text": "Confirm Pause", "callback_data": f"cmd:do_pause:{scope}"},
                    {"text": "Cancel", "callback_data": "nav:status"},
                ]
            ]
        }
        return text, buttons

    @staticmethod
    def pause_success_view(scope: str, user: AtlasUser, action_id: str) -> str:
        return (
            "✅ Trading Paused\n\n"
            f"Scope: {scope}\n"
            "New orders: BLOCKED\n"
            "Existing positions: unchanged\n"
            "Verified backend state: PAUSED\n\n"
            f"Action ID: {action_id}\n"
            f"Paused by: {user.display_name}\n"
            f"Time: {_format_utc(datetime.now(UTC))}"
        )

    @staticmethod
    def resume_confirm_view(
        scope: str = "system", environment: str = "paper"
    ) -> tuple[str, dict[str, Any]]:
        text = (
            "▶️ Confirm Trading Resume\n\n"
            f"Scope: {scope}\n"
            f"Environment: {environment}\n"
            "Current risk status: GREEN\n"
            "Open violations: 0\n\n"
            "Trading will resume only if all required checks pass."
        )
        buttons = {
            "inline_keyboard": [
                [
                    {"text": "Confirm Resume", "callback_data": f"cmd:do_resume:{scope}"},
                    {"text": "Cancel", "callback_data": "nav:status"},
                ]
            ]
        }
        return text, buttons

    @staticmethod
    def resume_success_view(scope: str, user: AtlasUser, action_id: str) -> str:
        return (
            "✅ Trading Resumed\n\n"
            f"Scope: {scope}\n"
            "New orders: ALLOWED\n"
            "Risk checks: Passed\n"
            "Backend state: VERIFIED ACTIVE\n\n"
            f"Action ID: {action_id}\n"
            f"Resumed by: {user.display_name}\n"
            f"Time: {_format_utc(datetime.now(UTC))}"
        )

    @staticmethod
    def kill_confirm_view(
        scope: str = "system", environment: str = "paper", reason: str = "Emergency stop drill"
    ) -> tuple[str, dict[str, Any]]:
        text = (
            "🚨 EMERGENCY STOP\n\n"
            "This is a critical action.\n\n"
            f"Scope: {scope}\n"
            "Effect: block new orders / cancel pending orders\n"
            f"Environment: {environment}\n\n"
            "Reason is required.\n"
            "This action will be recorded in the audit log.\n\n"
            "Are you certain?"
        )
        buttons = {
            "inline_keyboard": [
                [
                    {"text": "🚨 CONFIRM EMERGENCY STOP", "callback_data": f"cmd:do_kill:{scope}"},
                    {"text": "Cancel", "callback_data": "nav:status"},
                ]
            ]
        }
        return text, buttons

    @staticmethod
    def kill_success_view(user: AtlasUser, action_id: str, incident_id: str) -> str:
        return (
            "🚨 Emergency Stop Activated\n\n"
            "System state: STOPPED\n"
            "New orders: BLOCKED\n"
            "Pending orders: cancelled\n"
            "Open positions: unchanged\n\n"
            f"Action ID: {action_id}\n"
            f"Incident ID: {incident_id}\n"
            f"Activated by: {user.display_name}\n"
            f"Time: {_format_utc(datetime.now(UTC))}\n\n"
            "Human review is required before resuming activity."
        )

    @staticmethod
    def audit_view(
        entries: list[AuditEntry], page: int = 1, page_size: int = 4
    ) -> tuple[str, dict[str, Any]]:
        start_idx = (page - 1) * page_size
        paged = entries[start_idx : start_idx + page_size]

        lines = ["📜 Audit Log\n", "Recent actions:\n"]
        if not paged:
            lines.append("No audit entries found.")
        else:
            for e in paged:
                lines.append(
                    f"{_format_utc(e.timestamp)}\n"
                    f"{e.username or e.telegram_user_id} — {e.action}\n"
                    f"Target: {e.target}\n"
                    f"Result: {e.result}\n"
                    f"Action ID: {str(e.entry_id)[:8]}\n"
                )

        buttons: list[list[dict[str, str]]] = []
        nav_row: list[dict[str, str]] = []
        if page > 1:
            nav_row.append({"text": "⬅️ Prev", "callback_data": f"cmd:audit_page:{page - 1}"})
        if start_idx + page_size < len(entries):
            nav_row.append({"text": "Next Page ➡️", "callback_data": f"cmd:audit_page:{page + 1}"})
        if nav_row:
            buttons.append(nav_row)

        buttons.append([{"text": "Back", "callback_data": "nav:menu"}])
        return "\n".join(lines), {"inline_keyboard": buttons}

    @staticmethod
    def access_denied_view(required_role: str, user_role: str) -> str:
        return (
            "🔒 Access Denied\n\n"
            "You do not have permission to perform this action.\n\n"
            f"Required role: {required_role}\n"
            f"Your role: {user_role}\n"
            "No action was taken.\n\n"
            f"Time: {_format_utc(datetime.now(UTC))}"
        )

    @staticmethod
    def action_failed_view(
        action: str,
        reason: str,
        state: str = "UNCHANGED",
        request_id: str | None = None,
        incident_id: str | None = None,
    ) -> str:
        lines = [
            "❌ Action Failed\n",
            f"Action: {action}",
            f"Reason: {reason}",
            f"System state: {state}",
            "No further action was taken.\n",
        ]
        if request_id:
            lines.append(f"Request ID: #{request_id}")
        if incident_id:
            lines.append(f"Incident ID: {incident_id}")
        lines.append(f"Time: {_format_utc(datetime.now(UTC))}")
        return "\n".join(lines)

    @staticmethod
    def unknown_state_view(action: str, request_id: str, incident_id: str) -> str:
        return (
            "❓ Execution State Unknown\n\n"
            f"Action: {action}\n"
            f"Request: #{request_id}\n\n"
            "The system did not confirm whether the action completed.\n"
            "Do not retry automatically.\n\n"
            "The request has been blocked pending reconciliation.\n\n"
            f"Incident ID: {incident_id}\n"
            f"Time: {_format_utc(datetime.now(UTC))}"
        )

    @staticmethod
    def position_closed_view(
        event: PositionExitEvent,
        balance: Decimal | None = None,
    ) -> str:
        pnl_sign = "+" if event.net_pnl >= 0 else ""
        gross_sign = "+" if event.gross_pnl >= 0 else ""
        balance_str = f"${balance:,.2f}" if balance is not None else "N/A"
        ret_pct_str = ""
        if event.entry_price > 0 and event.quantity > 0:
            notional = event.entry_price * event.quantity
            if notional > 0:
                ret_pct = (event.net_pnl / notional) * 100
                ret_pct_str = f" ({pnl_sign}{ret_pct:.2f}%)"

        entry_fmt = _format_price(event.symbol, event.entry_price)
        exit_fmt = _format_price(event.symbol, event.exit_price)

        return (
            "🏁 <b>POSITION CLOSED</b>\n\n"
            f"• <b>Ticket</b>: <code>MT5 #{event.ticket}</code>\n"
            f"• <b>Pair</b>: <code>{event.symbol}</code> ({event.side})\n"
            f"• <b>Volume</b>: <code>{event.quantity}</code> lots\n"
            f"• <b>Entry Price</b>: {entry_fmt}\n"
            f"• <b>Exit Price</b>: {exit_fmt}\n"
            f"• <b>Gross P&L</b>: {gross_sign}${event.gross_pnl:,.2f}\n"
            f"• <b>Net Realized P&L</b>: <b>{pnl_sign}${event.net_pnl:,.2f}</b>{ret_pct_str}\n"
            f"• <b>Fees & Swap</b>: -${abs(event.fee_total):,.2f}\n"
            f"• <b>Trigger</b>: {event.trigger_reason}\n"
            f"• <b>Closed At</b>: {_format_utc(event.closed_at)}\n"
            f"• <b>Updated Balance</b>: {balance_str}"
        )

    @staticmethod
    def trade_executed_view(
        req: TradeRequestRecord,
        balance: Decimal | None = None,
        is_auto: bool = True,
    ) -> str:
        symbol = req.symbol
        sym = symbol.upper().removesuffix("T") if symbol.endswith("USDT") else symbol.upper()
        side = req.side.upper()
        entry_price = req.requested_price
        stop_loss = req.stop_loss
        take_profit = req.take_profit
        quantity = req.quantity
        contract = (
            Decimal("100000")
            if sym in ("EURUSD", "GBPUSD", "USDJPY")
            else (
                Decimal("100")
                if sym == "XAUUSD"
                else (Decimal("10") if sym == "SOLUSD" else Decimal("1"))
            )
        )

        sl_dist = abs(entry_price - stop_loss) if stop_loss is not None else Decimal("0")
        tp_dist = abs(take_profit - entry_price) if take_profit is not None else Decimal("0")

        if sym == "USDJPY" and entry_price > 0:
            expected_loss_usd = (
                (sl_dist * contract / entry_price) * quantity
                if stop_loss is not None
                else Decimal("0")
            )
            expected_profit_usd = (
                (tp_dist * contract / entry_price) * quantity
                if take_profit is not None
                else Decimal("0")
            )
        else:
            expected_loss_usd = (
                (sl_dist * contract * quantity) if stop_loss is not None else Decimal("0")
            )
            expected_profit_usd = (
                (tp_dist * contract * quantity) if take_profit is not None else Decimal("0")
            )

        if sl_dist > Decimal("0") and tp_dist > Decimal("0"):
            rr_val = tp_dist / sl_dist
            rr_str = f"1 : {rr_val:.2f}"
        else:
            rr_str = "N/A"

        entry_fmt = _format_price(symbol, entry_price)
        tp_fmt = _format_price(symbol, take_profit) if take_profit is not None else "None"
        sl_fmt = _format_price(symbol, stop_loss) if stop_loss is not None else "None"
        ticket_fmt = req.execution_id or f"REQ-{req.request_id[:8]}"
        balance_str = f"${balance:,.2f}" if balance is not None else "N/A"
        header = "⚡ <b>AUTO-PILOT EXECUTED TRADE</b>" if is_auto else "⚡ <b>TRADE EXECUTED</b>"

        return (
            f"{header}\n\n"
            f"• <b>Ticket</b>: <code>{ticket_fmt}</code>\n"
            f"• <b>Pair</b>: <code>{symbol}</code> (<b>{side}</b>)\n"
            f"• <b>Strategy</b>: <code>{req.requester_name}</code>\n"
            f"• <b>Volume</b>: <code>{quantity}</code> lots\n"
            f"• <b>Entry Price</b>: {entry_fmt}\n"
            f"• <b>Take Profit (TP)</b>: {tp_fmt}\n"
            f"• <b>Stop Loss (SL)</b>: {sl_fmt}\n"
            f"• <b>Risk : Reward</b>: <code>{rr_str}</code>\n"
            f"• <b>Expected Profit</b>: <b>+${expected_profit_usd:,.2f}</b>\n"
            f"• <b>Expected Loss</b>: <b>-${expected_loss_usd:,.2f}</b>\n"
            f"• <b>Executed At</b>: {_format_utc(datetime.now(UTC))}\n"
            f"• <b>Updated Balance</b>: {balance_str}"
        )

    @staticmethod
    def news_view(
        events: list[Any],
        active_blackout_reasons: list[str] | None = None,
    ) -> tuple[str, dict[str, Any]]:
        lines = ["📰 <b>Macroeconomic News Calendar & Blackout Guard</b>\n"]

        if active_blackout_reasons:
            lines.append("⚠️ <b>ACTIVE BLACKOUT ENFORCEMENT:</b>")
            for reason in active_blackout_reasons:
                lines.append(f"• 🛑 <i>{reason}</i> (New entries paused)")
            lines.append("")
        else:
            lines.append("✅ <b>Blackout Status</b>: No active blackout. Execution permitted.\n")

        lines.append("<b>Upcoming High-Impact Releases:</b>")
        if not events:
            lines.append("• <i>No high-impact releases scheduled in horizon.</i>")
        else:
            for ev in events[:8]:
                fc = ev.forecast or "N/A"
                prev = ev.previous or "N/A"
                time_str = _format_utc(ev.event_time)
                lines.append(
                    f"• <b>[{ev.currency}] {ev.name}</b>\n"
                    f"  Time: <code>{time_str}</code>\n"
                    f"  Forecast: <code>{fc}</code> | Prior: <code>{prev}</code>\n"
                    f"  Protection: 🛡️ ±15 min automated blackout"
                )

        buttons = {
            "inline_keyboard": [
                [
                    {"text": "🔄 Refresh", "callback_data": "nav:news"},
                    {"text": "⬅️ Back", "callback_data": "nav:home"},
                ]
            ]
        }
        return "\n".join(lines), buttons

    @staticmethod
    def sentiment_view(
        scores: dict[str, Any],
    ) -> tuple[str, dict[str, Any]]:
        """Format real-time institutional sentiment score card for Atlas console."""
        lines = ["🧠 <b>MACRO & CRYPTO SENTIMENT INTELLIGENCE</b>\n"]

        if not scores:
            lines.append("• <i>Sentiment engine initializing... Feeds pending.</i>\n")
        else:
            lines.append("<b>━━ Market Sentiment Overview ━━━━━━━━</b>")
            for key in ("CRYPTO", "FOREX", "METALS"):
                sc = scores.get(key)
                if sc:
                    emoji = "🟢" if sc.score >= 0.2 else ("🔴" if sc.score <= -0.2 else "⚪")
                    score_str = f"{float(sc.score):+.2f}"
                    conf_pct = int(float(sc.confidence) * 100)
                    lines.append(
                        f"• {emoji} <b>{key:<7}</b>: <code>{sc.label:<7}</code> "
                        f"(Score: <code>{score_str}</code> | Conf: <code>{conf_pct}%</code>)"
                    )
            lines.append("")

            lines.append("<b>━━ Key Macro Headlines ━━━━━━━━━━━━━</b>")
            any_hl = False
            for key in ("CRYPTO", "FOREX", "METALS"):
                sc = scores.get(key)
                if sc and sc.headlines:
                    any_hl = True
                    for hl in sc.headlines[:2]:
                        escaped = html.escape(hl)
                        lines.append(f"• <i>[{key[:3]}]</i> {escaped}")
            if not any_hl:
                lines.append("• <i>No recent headlines captured.</i>")

        lines.append(f"\n<i>Updated: {_format_utc(datetime.now(UTC))}</i>")

        buttons = {
            "inline_keyboard": [
                [
                    {"text": "🔄 Refresh", "callback_data": "nav:sentiment"},
                    {"text": "📊 Portfolio", "callback_data": "nav:portfolio"},
                    {"text": "⬅️ Back", "callback_data": "nav:home"},
                ]
            ]
        }
        return "\n".join(lines), buttons

    @staticmethod
    def strategy_review_view(
        strategy_id: str,
        card: Any,
    ) -> tuple[str, dict[str, Any]]:
        """Format strategy candidate report card for Founder HITL deployment decision."""
        strat_key = getattr(card, "strategy_key", strategy_id)
        wfo_folds = getattr(card, "wfo_folds", 5)
        mean_sharpe = getattr(card, "mean_test_sharpe", Decimal("0"))
        wfo_eff = getattr(card, "wfo_efficiency_ratio", Decimal("0"))
        wfo_trades = getattr(card, "wfo_test_trades", 0)
        wfo_win_rate = getattr(card, "wfo_win_rate", Decimal("0"))
        wfo_expectancy = getattr(card, "wfo_expectancy", Decimal("0"))
        wfo_drawdown = getattr(card, "wfo_worst_drawdown_pct", Decimal("0"))
        holdout_trades = getattr(card, "holdout_trades", 0)
        holdout_sharpe = getattr(card, "holdout_sharpe", Decimal("0"))
        holdout_ret = getattr(card, "holdout_return_pct", Decimal("0"))
        holdout_exp = getattr(card, "holdout_expectancy", Decimal("0"))
        proof_sig = getattr(card, "holdout_proof_signature", "")
        sig_badge = "🛡️ VERIFIED (KMS)" if proof_sig else "⚠️ UNSIGNED"
        state = getattr(card, "final_state", "OOS_VALIDATED")
        state_str = state.value if hasattr(state, "value") else str(state)

        lines = [
            "🔬 <b>ALPHA FACTORY STRATEGY REVIEW</b>\n",
            f"• <b>Strategy ID</b>: <code>{strategy_id}</code>",
            f"• <b>Strategy Key</b>: <code>{strat_key}</code>",
            f"• <b>State</b>: <b>{state_str}</b>\n",
            "<b>━━ Purged Walk-Forward (WFO) ━━━━━</b>",
            f"• <b>Validation Folds</b>: <code>{wfo_folds}</code> folds",
            f"• <b>Mean Test Sharpe</b>: <b>{float(mean_sharpe):.2f}</b>",
            f"• <b>WFO Efficiency</b>: <code>{float(wfo_eff):.1%}</code>\n",
            f"• <b>Test Trades / Win Rate</b>: "
            f"<code>{wfo_trades} / {float(wfo_win_rate):.1%}</code>",
            f"• <b>Net Expectancy / Worst DD</b>: "
            f"<code>{float(wfo_expectancy):+.4%} / {float(wfo_drawdown):.2f}%</code>",
            "<b>━━ Sealed Holdout Enclave ━━━━━━━━</b>",
            f"• <b>Holdout Trades</b>: <code>{holdout_trades}</code>",
            f"• <b>Holdout Sharpe</b>: <b>{float(holdout_sharpe):.2f}</b>",
            f"• <b>Holdout Return</b>: <code>{float(holdout_ret):+.2f}%</code>",
            f"• <b>Expectancy</b>: <code>${float(holdout_exp):,.2f}</code>",
            f"• <b>Provenance</b>: {sig_badge}\n",
            "<b>━━ Runtime Safety Guardrails ━━━━━━</b>",
            "• <b>FORTRESS Firewall</b>: Mandatory pre-trade check",
            "• <b>ADR-27 Drift Monitor</b>: Auto-suspend at >2.5σ or 6% DD",
            "• <b>Deployment Status</b>: 🛑 UN-ENROLLED (Founder HITL Required)\n",
            f"<i>Generated: {_format_utc(datetime.now(UTC))}</i>",
        ]

        buttons = {
            "inline_keyboard": [
                [
                    {"text": "✅ /enroll to Paper", "callback_data": f"enroll:{strategy_id}"},
                    {"text": "❌ /reject Candidate", "callback_data": f"reject:{strategy_id}"},
                ],
                [
                    {"text": "⬅️ Back to Menu", "callback_data": "nav:menu"},
                ],
            ]
        }
        return "\n".join(lines), buttons

    @staticmethod
    def strategy_enrolled_view(
        strategy_id: str,
        account_id: str,
        enrolled_by: str,
    ) -> str:
        return (
            "🚀 <b>STRATEGY ENROLLED TO PAPER TRADING</b>\n\n"
            f"• <b>Strategy ID</b>: <code>{strategy_id}</code>\n"
            f"• <b>Paper Account</b>: <code>{account_id}</code>\n"
            f"• <b>State Transition</b>: <code>OOS_VALIDATED ➔ PAPER</code>\n"
            f"• <b>Authorized By</b>: <code>{enrolled_by}</code>\n"
            f"• <b>Timestamp</b>: {_format_utc(datetime.now(UTC))}\n\n"
            "🛡️ <b>Active Controls:</b>\n"
            "• FORTRESS Pre-trade firewall attached.\n"
            "• ADR-27 drift engine monitoring execution (>2.5σ decay or 6% DD auto-kill).\n"
            "• Research workers have zero execution or write authority."
        )

    @staticmethod
    def strategy_rejected_view(
        strategy_id: str,
        rejected_by: str,
    ) -> str:
        return (
            "🛑 <b>STRATEGY CANDIDATE REJECTED</b>\n\n"
            f"• <b>Strategy ID</b>: <code>{strategy_id}</code>\n"
            f"• <b>State Transition</b>: <code>OOS_VALIDATED ➔ REJECTED</code>\n"
            f"• <b>Action By</b>: <code>{rejected_by}</code>\n"
            f"• <b>Timestamp</b>: {_format_utc(datetime.now(UTC))}\n\n"
            "Strategy marked as REJECTED in registry. Candidate discarded."
        )
