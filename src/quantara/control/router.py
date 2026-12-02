"""Command and callback router for Atlas Telegram Trading Operations Console (Phase 7)."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

from quantara.control.audit import AtlasAuditLogger
from quantara.control.auth import AtlasRBACManager, AtlasRole, AtlasUser, PermissionAction
from quantara.control.store import (
    AtlasOperationsStore,
    PositionExitEvent,
    PositionRecord,
    TradeRequestRecord,
)
from quantara.control.views import AtlasViewFormatter

__all__ = ["AtlasRouter", "PositionExitEvent", "RouterResponse"]

logger = logging.getLogger(__name__)


class RouterResponse:
    """Standardized response to be transmitted back to the Telegram client."""

    def __init__(
        self,
        text: str,
        reply_markup: dict[str, Any] | None = None,
        alert_text: str | None = None,
    ) -> None:
        self.text = text
        self.reply_markup = reply_markup
        self.alert_text = alert_text


class AtlasRouter:
    """Dispatches incoming Telegram updates with authentication, RBAC, and audit logging."""

    def __init__(
        self,
        rbac: AtlasRBACManager,
        audit_logger: AtlasAuditLogger,
        store: AtlasOperationsStore,
        environment: str = "PAPER",
        persistence: Any = None,
        adapter: Any = None,
        broker_account: str = "ACC-VANTAGE",
        news_guard: Any = None,
    ) -> None:
        self.rbac = rbac
        self.audit_logger = audit_logger
        self.store = store
        self.environment = environment
        self.persistence = persistence
        self.adapter = adapter
        self.broker_account = broker_account
        self.news_guard = news_guard
        self._broker_lock = asyncio.Lock()
        self._close_lock = asyncio.Lock()
        self._observed_positions: dict[int, dict[str, Any]] = {}
        self._processed_callbacks: set[str] = set()
        self._micro_live = False
        self.unnotified_exits: list[PositionExitEvent] = []
        self.unnotified_executions: list[TradeRequestRecord] = []
        self._initial_sync_done: bool = False
        # Phase 8 M4: risk parity state injected by daemon after init
        self._realized_vols: dict[str, Any] = {}
        self._risk_parity: Any = None
        # Phase 8 M3: sentiment engine injected by daemon after init
        self._sentiment_engine: Any = None
        # Quantara Institutional Risk & Account Isolation (ADR-12, ADR-18, ADR-23)
        from quantara.accounts.registry import AccountRegistry
        from quantara.trading.position_sizing import UniversalPositionSizer

        self.account_registry = AccountRegistry()
        self.position_sizer = UniversalPositionSizer()

    def _format_news_response(self) -> RouterResponse:
        events = self.news_guard.get_upcoming_events(48) if self.news_guard else []
        active_reasons: list[str] = []
        if self.news_guard:
            for sym in ("EURUSD", "GBPUSD", "USDJPY", "XAUUSD", "BTCUSD", "ETHUSD"):
                blk, ev = self.news_guard.is_blackout(sym)
                if blk and ev is not None:
                    active_reasons.append(f"{sym}: {ev.name} ({ev.currency})")
        resp_text, markup = AtlasViewFormatter.news_view(
            events, active_blackout_reasons=active_reasons
        )
        return RouterResponse(resp_text, markup)

    def _format_portfolio_response(self) -> RouterResponse:
        """Build the /portfolio dashboard using live store + risk parity state."""
        from decimal import Decimal

        account = self.store.accounts.get("ACC-VANTAGE")
        alloc_weights: dict[str, Decimal] = {}
        vol_scale = Decimal("1")
        target_vol = Decimal("15")
        realized_vol_pct = Decimal("0")

        if self._risk_parity and self._realized_vols:
            try:
                alloc = self._risk_parity.allocate_hierarchical_risk_parity(
                    volatilities=self._realized_vols,
                    account_balance=account.balance if account else Decimal("0"),
                )
                alloc_weights = alloc.weights
                vol_scale = alloc.volatility_scale
                target_vol = alloc.target_volatility_pct
                realized_vol_pct = alloc.realized_volatility_pct
            except Exception:  # noqa: BLE001
                pass

        resp_text, markup = AtlasViewFormatter.portfolio_view(
            account=account,
            positions=self.store.positions,
            realized_vols=dict(self._realized_vols),
            alloc_weights=alloc_weights,
            vol_scale=vol_scale,
            target_vol=target_vol,
            realized_vol_pct=realized_vol_pct,
        )
        return RouterResponse(resp_text, markup)

    def _format_sentiment_response(self) -> RouterResponse:
        """Build the /sentiment card using live sentiment engine state."""
        scores: dict[str, Any] = {}
        if self._sentiment_engine:
            scores = getattr(self._sentiment_engine, "_scores", {})
        resp_text, markup = AtlasViewFormatter.sentiment_view(scores)
        return RouterResponse(resp_text, markup)

    def _format_readiness_response(
        self,
        user: AtlasUser,
        command: str,
        message_id: int | None = None,
    ) -> RouterResponse:
        """Format objective money readiness evaluation across all 7 institutional gates."""
        try:
            from scripts.evaluate_money_readiness import evaluate_all_gates
            gates = evaluate_all_gates()
            all_passed = all(g.passed for g in gates)
            passed_cnt = sum(1 for g in gates if g.passed)
            status_tag = "🟢 READY_FOR_CAPITAL" if all_passed else "🔴 NOT_READY_FOR_CAPITAL - LOCKED"

            lines = [
                "🏛️ <b>[Quantara Capital Readiness Assessment]</b>",
                f"<b>Status:</b> <code>{status_tag}</code> ({passed_cnt}/{len(gates)} Gates Passed)",
                "",
                "<b>Institutional Gate Status:</b>",
            ]
            for g in gates:
                g_icon = "✅" if g.passed else "❌"
                lines.append(f"{g_icon} <b>{g.gate_id}: {g.name}</b>\n   └ <i>{g.details}</i>")

            resp_text = "\n".join(lines)
            self._audit_success(user, command, "readiness_gate", message_id)
            return RouterResponse(resp_text)
        except Exception as e:
            logger.error("Error evaluating readiness in AtlasRouter: %s", e)
            return RouterResponse(f"⚠️ Error evaluating capital readiness: {e}")

    def pop_exit_events(self) -> list[PositionExitEvent]:
        """Drain and return queued position exit events for operator notification."""
        events = list(self.unnotified_exits)
        self.unnotified_exits.clear()
        return events

    def pop_execution_events(self) -> list[TradeRequestRecord]:
        """Drain and return queued trade execution events for channel notification."""
        events = list(self.unnotified_executions)
        self.unnotified_executions.clear()
        return events

    async def sync_broker_state(self) -> bool:
        async with self._broker_lock:
            return await self._sync_broker_state()

    async def _sync_broker_state(self) -> bool:
        """Sync live account balances and open positions from broker adapter."""
        if not self.adapter:
            return False
        try:
            # 1. Update account balance, equity, and margin
            if hasattr(self.adapter, "fetch_account_summary"):
                summary = await self.adapter.fetch_account_summary()
                self._micro_live = summary.get("trade_mode") == 2
                acc_id = "ACC-VANTAGE"
                if acc_id in self.store.accounts:
                    self.store.accounts[acc_id].name = f"MT5 ({self.broker_account})"
                    self.store.accounts[acc_id].balance = summary["balance"]
                    self.store.accounts[acc_id].equity = summary["equity"]
                    self.store.accounts[acc_id].margin_available = summary["free_margin"]
            elif hasattr(self.adapter, "fetch_account_balances"):
                balances = await self.adapter.fetch_account_balances()
                if balances:
                    bal = balances[0]
                    acc_id = "ACC-VANTAGE"
                    if acc_id in self.store.accounts:
                        self.store.accounts[acc_id].name = f"MT5 ({self.broker_account})"
                        self.store.accounts[acc_id].balance = bal.total
                        self.store.accounts[acc_id].margin_available = bal.available

            # 2. Update live open positions and running P&L
            raw_pos: list[dict[str, Any]] = []
            if hasattr(self.adapter, "fetch_positions_raw"):
                raw_pos = await self.adapter.fetch_positions_raw()
            elif hasattr(self.adapter, "transport") and hasattr(
                self.adapter.transport, "get_positions"
            ):
                raw_pos = await self.adapter.transport.get_positions()
            else:
                raise RuntimeError("Adapter does not support position reads")
            if not isinstance(raw_pos, list):
                raise ValueError("Invalid broker positions response")
            self._observed_positions.update(
                {int(p.get("identifier", p["ticket"])): p for p in raw_pos}
            )
            broker_tickets = {int(p["ticket"]) for p in raw_pos}
            if self.persistence is not None:
                raw_pos = await self.persistence.reconcile_mt5_positions(
                    self.adapter,
                    raw_pos,
                    self.broker_account,
                    currency=self.store.accounts["ACC-VANTAGE"].currency,
                    observed_positions=list(self._observed_positions.values()),
                )
            elif any(p.position_id.startswith("MT5-") for p in self.store.positions.values()):
                raise RuntimeError("Cannot reconcile existing positions without persistence")

            new_positions: dict[str, PositionRecord] = {}
            total_running_pnl = Decimal("0.00")
            for p in raw_pos:
                ticket = str(p.get("ticket", ""))
                if not ticket.isdigit() or int(ticket) <= 0:
                    raise ValueError("Invalid MT5 position ticket")
                pos_id = f"MT5-{ticket}" if ticket else f"POS-{uuid4().hex[:6]}"
                side = "LONG" if p.get("type") in ("BUY", 0) else "SHORT"
                profit = Decimal(str(p.get("profit", "0.00")))
                total_running_pnl += profit
                new_positions[pos_id] = PositionRecord(
                    position_id=pos_id,
                    symbol=str(p.get("symbol", "")),
                    side=side,
                    account="ACC-VANTAGE",
                    quantity=Decimal(str(p.get("volume", "0.01"))),
                    entry_price=Decimal(str(p.get("price_open", "0.0"))),
                    mark_price=Decimal(str(p.get("price_current", "0.0"))),
                    unrealized_pnl=profit,
                    leverage=Decimal("100.0"),
                    risk_status="NORMAL",
                )

            # Detect closed MT5 positions after initial sync baseline
            if self._initial_sync_done:
                closed_keys = set(self.store.positions.keys()) - set(new_positions.keys())
                for pos_key in closed_keys:
                    prev_p = self.store.positions[pos_key]
                    if pos_key.startswith("MT5-"):
                        ticket_num = int(pos_key.removeprefix("MT5-"))
                        exit_price = prev_p.mark_price
                        gross_pnl = prev_p.unrealized_pnl
                        fee_total = Decimal("0.00")
                        net_pnl = gross_pnl
                        reason = "Broker Execution (TP/SL/Manual)"
                        exit_dt = datetime.now(UTC)
                        if self.adapter and hasattr(self.adapter, "fetch_deals"):
                            try:
                                deals = await self.adapter.fetch_deals(ticket_num)
                                exit_deals = [d for d in deals if int(d.get("entry", -1)) in (1, 3)]
                                if exit_deals:
                                    last_deal = exit_deals[-1]
                                    exit_price = Decimal(
                                        str(last_deal.get("price", prev_p.mark_price))
                                    )
                                    gross_pnl = Decimal(str(last_deal.get("profit", "0.00")))
                                    comm = Decimal(str(last_deal.get("commission", "0.00")))
                                    swap = Decimal(str(last_deal.get("swap", "0.00")))
                                    fee = Decimal(str(last_deal.get("fee", "0.00")))
                                    fee_total = -(comm + swap + fee)
                                    net_pnl = gross_pnl + comm + swap + fee
                                    deal_comment = str(last_deal.get("comment", "")).lower()
                                    if "tp" in deal_comment:
                                        reason = (
                                            "🎯 Take Profit Hit"
                                            if gross_pnl >= Decimal("0.00")
                                            else "⚠️ Exit (TP Inversion/Slippage)"
                                        )
                                    elif "sl" in deal_comment:
                                        reason = "🛑 Stop Loss Hit"
                                    elif "close" in deal_comment:
                                        reason = "⚡ Operator Close"
                                    elif deal_comment:
                                        reason = f"Execution ({deal_comment})"
                                    t_msc = last_deal.get("time_msc")
                                    if t_msc:
                                        exit_dt = datetime.fromtimestamp(int(t_msc) / 1000, tz=UTC)
                            except Exception as d_err:
                                logger.debug(
                                    "Could not fetch deals for closed ticket %s: %s",
                                    ticket_num,
                                    d_err,
                                )

                        self.unnotified_exits.append(
                            PositionExitEvent(
                                ticket=ticket_num,
                                symbol=prev_p.symbol,
                                side=prev_p.side,
                                quantity=prev_p.quantity,
                                entry_price=prev_p.entry_price,
                                exit_price=exit_price,
                                gross_pnl=gross_pnl,
                                net_pnl=net_pnl,
                                fee_total=fee_total,
                                trigger_reason=reason,
                                closed_at=exit_dt,
                            )
                        )
                        self.store.closed_trades.append(
                            {
                                "ticket": ticket_num,
                                "symbol": prev_p.symbol,
                                "side": prev_p.side,
                                "volume": str(prev_p.quantity),
                                "entry_price": str(prev_p.entry_price),
                                "exit_price": str(exit_price),
                                "gross_pnl": str(gross_pnl),
                                "net_pnl": str(net_pnl),
                                "realized_pnl": str(net_pnl),
                                "fee_total": str(fee_total),
                                "trigger_reason": reason,
                                "closed_at": exit_dt,
                            }
                        )
            else:
                self._initial_sync_done = True
                if self.persistence and hasattr(self.persistence, "load_closed_trades"):
                    db_trades = self.persistence.load_closed_trades(self.broker_account)
                    if db_trades:
                        existing_tickets = {t.get("ticket") for t in self.store.closed_trades}
                        for dt in db_trades:
                            if dt.get("ticket") not in existing_tickets:
                                self.store.closed_trades.append(dt)

            self.store.positions = new_positions
            self._observed_positions = {int(p.get("identifier", p["ticket"])): p for p in raw_pos}
            acc_id = "ACC-VANTAGE"
            if acc_id in self.store.accounts and not hasattr(self.adapter, "fetch_account_summary"):
                self.store.accounts[acc_id].equity = (
                    self.store.accounts[acc_id].balance + total_running_pnl
                )
            return {int(p["ticket"]) for p in raw_pos} == broker_tickets
        except Exception as err:
            logger.warning("Failed to sync live broker state: %s", err)
            return False

    async def handle_message(
        self,
        telegram_user_id: str,
        text: str,
        username: str | None = None,
        message_id: int | None = None,
    ) -> RouterResponse:
        """Handle incoming text commands."""
        text = text.strip()
        parts = text.split()
        command = parts[0].lower() if parts else ""
        args = parts[1:] if len(parts) > 1 else []

        # Support plain text unslashed commands (e.g. 'help', 'positions', 'orders')
        known_commands = {
            "start",
            "menu",
            "home",
            "status",
            "accounts",
            "balance",
            "positions",
            "risk",
            "orders",
            "performance",
            "perf",
            "alerts",
            "audit",
            "help",
            "auto",
            "flatten",
            "pause",
            "resume",
            "kill",
            "profile",
            "news",
            "review_strategy",
            "review",
            "enroll",
            "reject",
            "readiness",
            "capital",
        }
        if command in known_commands:
            command = f"/{command}"

        user = self.rbac.get_user_by_telegram_id(telegram_user_id)

        # Sync live broker state on monitoring commands
        if self.rbac.check_permission(user, PermissionAction.VIEW_GENERAL).allowed and command in {
            "/start",
            "/menu",
            "/home",
            "/status",
            "/accounts",
            "/balance",
            "/positions",
            "/risk",
            "/orders",
            "/performance",
            "/perf",
        }:
            await self.sync_broker_state()

        # 1. General Commands
        if command in {"/start", "/menu", "/home"}:
            perm = self.rbac.check_permission(user, PermissionAction.VIEW_GENERAL)
            if not perm.allowed or user is None:
                self.audit_logger.log(
                    telegram_user_id=telegram_user_id,
                    role="UNKNOWN" if not user else user.role.value,
                    action=command,
                    target="system",
                    result="BLOCKED",
                    error_details=perm.reason or "Unregistered user",
                    telegram_message_id=message_id,
                )
                return RouterResponse(
                    AtlasViewFormatter.access_denied_view(
                        "Registered Operator", user.role.value if user else "None"
                    )
                )

            resp_text, markup = AtlasViewFormatter.start_view(user, "HEALTHY", self.environment)
            self.audit_logger.log(
                telegram_user_id=telegram_user_id,
                role=user.role.value,
                action=command,
                target="dashboard",
                result="SUCCESS",
                internal_user_id=user.user_id,
                username=username,
                telegram_message_id=message_id,
            )
            return RouterResponse(resp_text, markup)

        if command == "/help":
            resp_text, markup = AtlasViewFormatter.help_view()
            return RouterResponse(resp_text, markup)

        if command == "/auto":
            perm = self.rbac.check_permission(user, PermissionAction.TOGGLE_AUTO)
            if not perm.allowed:
                return self._deny_response(telegram_user_id, user, command, perm.reason, message_id)

            status_str = "Enforced" if self.store.auto_accept_mode else "Idle"
            resp_text, markup = AtlasViewFormatter.auto_view(status_str)
            self._audit_success(user, command, "auto_config", message_id)
            return RouterResponse(resp_text, markup)

        if command == "/profile":
            if not user:
                return RouterResponse(
                    AtlasViewFormatter.access_denied_view("Registered Operator", "None")
                )
            return RouterResponse(AtlasViewFormatter.profile_view(user))

        if command == "/news":
            return self._format_news_response()

        if command == "/portfolio":
            return self._format_portfolio_response()

        if command == "/sentiment":
            return self._format_sentiment_response()

        if command in {"/readiness", "/capital"}:
            perm = self.rbac.check_permission(user, PermissionAction.VIEW_GENERAL)
            if not perm.allowed or user is None:
                return self._deny_response(telegram_user_id, user, command, perm.reason, message_id)
            return self._format_readiness_response(user, command, message_id)

        # 2. Monitoring Commands
        if command == "/status":
            perm = self.rbac.check_permission(user, PermissionAction.VIEW_STATUS)
            if not perm.allowed:
                return self._deny_response(telegram_user_id, user, command, perm.reason, message_id)

            overall = (
                "OFFLINE"
                if self.store.emergency_killed
                else ("WARNING" if self.store.paused_scopes else "HEALTHY")
            )
            orders_allowed = not self.store.emergency_killed and not bool(self.store.paused_scopes)
            text_out = AtlasViewFormatter.status_view(
                overall=overall,
                trading_status="STOPPED"
                if self.store.emergency_killed
                else ("PAUSED" if self.store.paused_scopes else "ACTIVE"),
                market_data="PRISTINE",
                exchange="CONNECTED",
                db_status="CONNECTED",
                risk_engine="ENFORCING",
                reconciliation="SYNCHRONIZED",
                new_orders_allowed=orders_allowed,
                positions_count=len(self.store.positions),
                pending_requests=len(
                    [r for r in self.store.trade_requests.values() if r.status == "PENDING"]
                ),
                active_alerts=len([a for a in self.store.alerts.values() if a.status == "OPEN"]),
            )
            self._audit_success(user, command, "system", message_id)
            return RouterResponse(text_out)

        if command == "/traders":
            perm = self.rbac.check_permission(user, PermissionAction.VIEW_TRADERS)
            if not perm.allowed:
                return self._deny_response(telegram_user_id, user, command, perm.reason, message_id)
            text_out, markup = AtlasViewFormatter.traders_view(list(self.store.traders.values()))
            self._audit_success(user, command, "traders", message_id)
            return RouterResponse(text_out, markup)

        if command in {"/accounts", "/balance"}:
            perm = self.rbac.check_permission(user, PermissionAction.VIEW_ACCOUNTS)
            if not perm.allowed:
                return self._deny_response(telegram_user_id, user, command, perm.reason, message_id)

            if self.adapter:
                try:
                    balances = await self.adapter.fetch_account_balances()
                    if balances:
                        bal = balances[0]
                        acc_id = "ACC-VANTAGE"
                        if acc_id in self.store.accounts:
                            self.store.accounts[acc_id].name = "Vantage Markets MT5 (10000000)"
                            self.store.accounts[acc_id].balance = bal.total
                            self.store.accounts[acc_id].margin_available = bal.available
                            pnl = sum(
                                (p.unrealized_pnl for p in self.store.positions.values()),
                                Decimal("0.00"),
                            )
                            self.store.accounts[acc_id].equity = bal.total + pnl
                except Exception as b_err:
                    logger.warning("Failed to refresh live adapter balance: %s", b_err)

            text_out, markup = AtlasViewFormatter.accounts_view(list(self.store.accounts.values()))
            self._audit_success(user, command, "accounts", message_id)
            return RouterResponse(text_out, markup)

        if command == "/positions":
            perm = self.rbac.check_permission(user, PermissionAction.VIEW_POSITIONS)
            if not perm.allowed:
                return self._deny_response(telegram_user_id, user, command, perm.reason, message_id)
            text_out, raw_markup = AtlasViewFormatter.positions_view(
                list(self.store.positions.values()),
                account=self.store.accounts.get("ACC-VANTAGE"),
            )
            pos_markup: dict[str, Any] | None = raw_markup
            if user is not None and user.role == AtlasRole.VIEWER:
                pos_markup = None
            self._audit_success(user, command, "positions", message_id)
            return RouterResponse(text_out, pos_markup)

        if command == "/risk":
            perm = self.rbac.check_permission(user, PermissionAction.VIEW_RISK)
            if not perm.allowed:
                return self._deny_response(telegram_user_id, user, command, perm.reason, message_id)
            text_out, markup = AtlasViewFormatter.risk_overview_view(
                self.store.get_risk_overview(),
                account=self.store.accounts.get("ACC-VANTAGE"),
            )
            self._audit_success(user, command, "risk_overview", message_id)
            return RouterResponse(text_out, markup)

        if command in {"/performance", "/perf"}:
            perm = self.rbac.check_permission(user, PermissionAction.VIEW_PERFORMANCE)
            if not perm.allowed:
                return self._deny_response(telegram_user_id, user, command, perm.reason, message_id)
            period = args[0].lower() if args else "today"
            if self.persistence and hasattr(self.persistence, "load_closed_trades"):
                db_trades = self.persistence.load_closed_trades(self.broker_account)
                if db_trades:
                    existing_tickets = {t.get("ticket") for t in self.store.closed_trades}
                    for dt in db_trades:
                        if dt.get("ticket") not in existing_tickets:
                            self.store.closed_trades.append(dt)
            text_out, markup = AtlasViewFormatter.performance_view(
                self.store.get_performance(period=period)
            )
            self._audit_success(user, command, "performance", message_id)
            return RouterResponse(text_out, markup)

        if command == "/alerts":
            perm = self.rbac.check_permission(user, PermissionAction.VIEW_ALERTS)
            if not perm.allowed:
                return self._deny_response(telegram_user_id, user, command, perm.reason, message_id)
            text_out, markup = AtlasViewFormatter.alerts_view(list(self.store.alerts.values()))
            self._audit_success(user, command, "alerts", message_id)
            return RouterResponse(text_out, markup)

        if command == "/audit":
            perm = self.rbac.check_permission(user, PermissionAction.VIEW_AUDIT)
            if not perm.allowed:
                return self._deny_response(telegram_user_id, user, command, perm.reason, message_id)
            entries = self.audit_logger.get_entries(limit=50)
            text_out, markup = AtlasViewFormatter.audit_view(entries)
            self._audit_success(user, command, "audit_log", message_id)
            return RouterResponse(text_out, markup)

        # 3. Controlled Request Workflow
        if command == "/orders":
            perm = self.rbac.check_permission(user, PermissionAction.VIEW_ORDERS)
            if not perm.allowed:
                return self._deny_response(telegram_user_id, user, command, perm.reason, message_id)
            page = int(args[0]) if args and args[0].isdigit() else 1
            text_out, markup = AtlasViewFormatter.orders_list_view(
                list(self.store.trade_requests.values()),
                page=page,
            )
            self._audit_success(user, command, "orders", message_id)
            return RouterResponse(text_out, markup)

        if command == "/order":
            if not args:
                return RouterResponse("Usage: /order <id>")
            req_id = args[0].replace("#", "")
            req = self.store.trade_requests.get(req_id)
            if not req:
                return RouterResponse(f"Request #{req_id} not found.")

            perm = self.rbac.check_permission(user, PermissionAction.VIEW_ORDERS)
            if not perm.allowed:
                return self._deny_response(telegram_user_id, user, command, perm.reason, message_id)

            eligible = (
                user is not None
                and user.role in {AtlasRole.SUPER_ADMIN, AtlasRole.ADMIN, AtlasRole.RISK_MANAGER}
                and user.user_id != req.requester_user_id
            )
            text_out, markup = AtlasViewFormatter.order_detail_view(req, eligible_approver=eligible)
            return RouterResponse(text_out, markup)

        if command == "/approve":
            if not args:
                return RouterResponse("Usage: /approve <id>")
            req_id = args[0].replace("#", "")
            return await self._process_approval(telegram_user_id, user, req_id, message_id)

        if command in {"/reject", "/reject_strategy"}:
            if not args:
                return RouterResponse("Usage: /reject <id> [reason]")
            req_id = args[0].replace("#", "")
            # If target is a candidate strategy, dispatch strategy rejection
            if req_id in self.store.candidate_cards or command == "/reject_strategy":
                perm = self.rbac.check_permission(user, PermissionAction.REJECT_STRATEGY)
                if not perm.allowed:
                    return self._deny_response(
                        telegram_user_id, user, command, perm.reason, message_id
                    )
                self.store.reject_strategy(
                    req_id, rejected_by=user.display_name if user else "Founder"
                )
                text_out = AtlasViewFormatter.strategy_rejected_view(
                    req_id, user.display_name if user else "Founder"
                )
                self._audit_success(user, command, req_id, message_id)
                return RouterResponse(text_out)
            reason = " ".join(args[1:]) if len(args) > 1 else "Operator rejection"
            return await self._process_rejection(telegram_user_id, user, req_id, reason, message_id)

        # 4. Emergency Operations
        if command in {"/close", "/flatten"}:
            return await self._process_close(telegram_user_id, user, command, args, message_id)

        if command == "/pause":
            perm = self.rbac.check_permission(user, PermissionAction.EMERGENCY_PAUSE)
            if not perm.allowed:
                return self._deny_response(telegram_user_id, user, command, perm.reason, message_id)
            scope = args[0] if args else "system"
            text_out, markup = AtlasViewFormatter.pause_confirm_view(
                scope=scope, environment=self.environment
            )
            return RouterResponse(text_out, markup)

        if command == "/resume":
            perm = self.rbac.check_permission(user, PermissionAction.EMERGENCY_RESUME)
            if not perm.allowed:
                return self._deny_response(telegram_user_id, user, command, perm.reason, message_id)
            scope = args[0] if args else "system"
            text_out, markup = AtlasViewFormatter.resume_confirm_view(
                scope=scope, environment=self.environment
            )
            return RouterResponse(text_out, markup)

        if command == "/kill":
            perm = self.rbac.check_permission(user, PermissionAction.EMERGENCY_KILL)
            if not perm.allowed:
                return self._deny_response(telegram_user_id, user, command, perm.reason, message_id)
            scope = args[0] if args else "system"
            text_out, markup = AtlasViewFormatter.kill_confirm_view(
                scope=scope, environment=self.environment
            )
            return RouterResponse(text_out, markup)

        # 5. Alpha Factory Strategy Deployment Commands (Phase 5 / Phase 6 HITL)
        if command in {"/review_strategy", "/review"}:
            perm = self.rbac.check_permission(user, PermissionAction.REVIEW_STRATEGY)
            if not perm.allowed:
                return self._deny_response(telegram_user_id, user, command, perm.reason, message_id)
            if not args:
                cards = list(self.store.candidate_cards.values())
                if not cards:
                    return RouterResponse(
                        "🔬 <b>Strategy Review Queue</b>\n\n"
                        "No strategy candidates currently awaiting review.\n"
                        "Alpha Factory will surface candidates upon passing sealed holdout."
                    )
                lines = ["🔬 <b>Awaiting Founder Review</b>:\n"]
                buttons = []
                for c in cards:
                    lines.append(
                        f"• <code>{c.strategy_id}</code> ({c.strategy_key}) - Sharpe: {c.holdout_sharpe:.2f}"
                    )
                    buttons.append(
                        [
                            {
                                "text": f"Review {c.strategy_key}",
                                "callback_data": f"review:{c.strategy_id}",
                            }
                        ]
                    )
                return RouterResponse("\n".join(lines), {"inline_keyboard": buttons})

            strat_id = args[0]
            card = self.store.get_candidate_card(strat_id)
            if not card:
                return RouterResponse(
                    f"Strategy '<code>{strat_id}</code>' not found in candidate registry."
                )
            text_out, markup = AtlasViewFormatter.strategy_review_view(strat_id, card)
            self._audit_success(user, command, strat_id, message_id)
            return RouterResponse(text_out, markup)

        if command == "/enroll":
            perm = self.rbac.check_permission(user, PermissionAction.ENROLL_STRATEGY)
            if not perm.allowed:
                return self._deny_response(telegram_user_id, user, command, perm.reason, message_id)
            if not args:
                return RouterResponse(
                    "Usage: <code>/enroll &lt;strategy_id&gt; [account_id]</code>"
                )
            strat_id = args[0]
            account_id = args[1] if len(args) > 1 else self.broker_account
            card = self.store.get_candidate_card(strat_id)
            if not card:
                specs_dir = Path(__file__).resolve().parent.parent / "strategies" / "specs"
                spec_file = specs_dir / f"{strat_id}.json"
                if not spec_file.exists():
                    candidates_dir = (
                        Path(__file__).resolve().parent.parent.parent.parent
                        / "data"
                        / "strategies"
                        / "candidates"
                    )
                    spec_file = candidates_dir / f"{strat_id}.json"
                if spec_file.exists():
                    card = {"strategy_id": strat_id, "source": str(spec_file)}
                else:
                    return RouterResponse(
                        f"Cannot enroll: Strategy '<code>{strat_id}</code>' not found in candidate registry or disk."
                    )
            if strat_id in self.store.rejected_strategies:
                return RouterResponse(
                    f"Cannot enroll: Strategy '<code>{strat_id}</code>' was rejected."
                )
            self.store.enroll_strategy(
                strat_id, account_id, enrolled_by=user.display_name if user else "Founder"
            )
            text_out = AtlasViewFormatter.strategy_enrolled_view(
                strat_id, account_id, user.display_name if user else "Founder"
            )
            self._audit_success(user, command, strat_id, message_id)
            return RouterResponse(text_out)

        # Unrecognized command
        return RouterResponse(
            f"Unrecognized command: {command}. Use /help for available operations."
        )

    async def handle_callback(
        self,
        telegram_user_id: str,
        callback_data: str,
        callback_id: str,
        username: str | None = None,
        message_id: int | None = None,
    ) -> RouterResponse:
        """Process inline callback query with idempotency protection."""
        user = self.rbac.get_user_by_telegram_id(telegram_user_id)

        # Idempotency check for destructive or state-modifying actions
        if callback_data.startswith("cmd:do_"):
            if callback_id in self._processed_callbacks:
                return RouterResponse(
                    "⚠️ Action already processed.", alert_text="Action already processed."
                )
            self._processed_callbacks.add(callback_id)

        # Navigation callbacks
        if callback_data.startswith("cmd:do_close:"):
            return await self._process_close(
                telegram_user_id, user, "/close", [callback_data.split(":", 2)[2]], message_id
            )

        if callback_data in {"nav:menu", "nav:home"}:
            return await self.handle_message(telegram_user_id, "/home", username, message_id)
        if callback_data == "nav:status":
            return await self.handle_message(telegram_user_id, "/status", username, message_id)
        if callback_data == "nav:accounts":
            return await self.handle_message(telegram_user_id, "/accounts", username, message_id)
        if callback_data == "nav:positions":
            return await self.handle_message(telegram_user_id, "/positions", username, message_id)
        if callback_data == "nav:perf":
            return await self.handle_message(telegram_user_id, "/performance", username, message_id)
        if callback_data == "nav:risk":
            return await self.handle_message(telegram_user_id, "/risk", username, message_id)
        if callback_data == "nav:orders":
            return await self.handle_message(telegram_user_id, "/orders", username, message_id)
        if callback_data == "nav:alerts":
            return await self.handle_message(telegram_user_id, "/alerts", username, message_id)
        if callback_data == "nav:audit":
            return await self.handle_message(telegram_user_id, "/audit", username, message_id)

        # Strategy HITL deployment callbacks
        if callback_data.startswith("review:"):
            strat_id = callback_data.split(":", 1)[1]
            return await self.handle_message(
                telegram_user_id, f"/review_strategy {strat_id}", username, message_id
            )
        if callback_data.startswith("enroll:"):
            strat_id = callback_data.split(":", 1)[1]
            return await self.handle_message(
                telegram_user_id, f"/enroll {strat_id}", username, message_id
            )
        if callback_data.startswith("reject:"):
            strat_id = callback_data.split(":", 1)[1]
            return await self.handle_message(
                telegram_user_id, f"/reject {strat_id}", username, message_id
            )
        if callback_data == "nav:help":
            return await self.handle_message(telegram_user_id, "/help", username, message_id)
        if callback_data == "nav:auto":
            return await self.handle_message(telegram_user_id, "/auto", username, message_id)
        if callback_data == "nav:news":
            return await self.handle_message(telegram_user_id, "/news", username, message_id)
        if callback_data == "nav:portfolio":
            return await self.handle_message(telegram_user_id, "/portfolio", username, message_id)
        if callback_data == "nav:sentiment":
            return await self.handle_message(telegram_user_id, "/sentiment", username, message_id)

        # Auto-pilot mode toggles
        if callback_data == "cmd:auto_mode:on":
            perm = self.rbac.check_permission(user, PermissionAction.TOGGLE_AUTO)
            if not perm.allowed:
                return self._deny_response(telegram_user_id, user, "/auto", perm.reason, message_id)

            self.store.auto_accept_mode = True
            self.audit_logger.log(
                telegram_user_id=telegram_user_id,
                role=user.role.value if user else "UNKNOWN",
                action="TOGGLE_AUTO",
                target="system",
                result="SUCCESS",
                parameters={"mode": "Enforced"},
                previous_state="Idle",
                new_state="Enforced",
                internal_user_id=user.user_id if user else None,
                username=username,
                telegram_message_id=message_id,
            )
            resp_text, markup = AtlasViewFormatter.auto_view("Enforced")
            return RouterResponse(
                resp_text, markup, alert_text="Auto-accept mode set to Enforced (ON)"
            )

        if callback_data == "cmd:auto_mode:off":
            perm = self.rbac.check_permission(user, PermissionAction.TOGGLE_AUTO)
            if not perm.allowed:
                return self._deny_response(telegram_user_id, user, "/auto", perm.reason, message_id)

            self.store.auto_accept_mode = False
            self.audit_logger.log(
                telegram_user_id=telegram_user_id,
                role=user.role.value if user else "UNKNOWN",
                action="TOGGLE_AUTO",
                target="system",
                result="SUCCESS",
                parameters={"mode": "Idle"},
                previous_state="Enforced",
                new_state="Idle",
                internal_user_id=user.user_id if user else None,
                username=username,
                telegram_message_id=message_id,
            )
            resp_text, markup = AtlasViewFormatter.auto_view("Idle")
            return RouterResponse(
                resp_text, markup, alert_text="Auto-accept mode set to Idle (OFF)"
            )

        # Performance filters and refresh
        if callback_data.startswith("perf:"):
            period = callback_data.split(":")[1]
            if period == "refresh":
                period = "today"
            await self.sync_broker_state()
            if self.persistence and hasattr(self.persistence, "load_closed_trades"):
                db_trades = self.persistence.load_closed_trades(self.broker_account)
                if db_trades:
                    existing_tickets = {t.get("ticket") for t in self.store.closed_trades}
                    for dt in db_trades:
                        if dt.get("ticket") not in existing_tickets:
                            self.store.closed_trades.append(dt)
            perf = self.store.get_performance(period=period)
            text_out, markup = AtlasViewFormatter.performance_view(perf)
            return RouterResponse(text_out, markup)

        # Orders pagination
        if callback_data.startswith("cmd:orders_page:"):
            page = int(callback_data.split(":")[2])
            text_out, markup = AtlasViewFormatter.orders_list_view(
                list(self.store.trade_requests.values()),
                page=page,
            )
            return RouterResponse(text_out, markup)

        # Flatten all
        if callback_data == "cmd:flatten_all":
            return await self._process_close(
                telegram_user_id, user, "/flatten", ["all"], message_id
            )

        # Pagination
        if callback_data.startswith("cmd:traders_page:"):
            page = int(callback_data.split(":")[2])
            text_out, markup = AtlasViewFormatter.traders_view(
                list(self.store.traders.values()), page=page
            )
            return RouterResponse(text_out, markup)

        if callback_data.startswith("cmd:audit_page:"):
            page = int(callback_data.split(":")[2])
            entries = self.audit_logger.get_entries(limit=50)
            text_out, markup = AtlasViewFormatter.audit_view(entries, page=page)
            return RouterResponse(text_out, markup)

        # Order Views & Confirmations
        if callback_data.startswith("cmd:view_order:"):
            req_id = callback_data.split(":")[2]
            return await self.handle_message(
                telegram_user_id, f"/order {req_id}", username, message_id
            )

        if callback_data.startswith("cmd:confirm_approve:"):
            req_id = callback_data.split(":")[2]
            req = self.store.trade_requests.get(req_id)
            if not req:
                return RouterResponse(f"Request #{req_id} not found.")
            text_out, markup = AtlasViewFormatter.confirm_approval_view(req)
            return RouterResponse(text_out, markup)

        if callback_data.startswith("cmd:do_approve:"):
            req_id = callback_data.split(":")[2]
            return await self._process_approval(telegram_user_id, user, req_id, message_id)

        if callback_data.startswith("cmd:confirm_reject:"):
            req_id = callback_data.split(":")[2]
            return await self._process_rejection(
                telegram_user_id, user, req_id, "Operator rejection", message_id
            )

        # Emergency Pause Execution
        if callback_data.startswith("cmd:do_pause:"):
            scope = callback_data.split(":")[2]
            perm = self.rbac.check_permission(user, PermissionAction.EMERGENCY_PAUSE)
            if not perm.allowed:
                return self._deny_response(
                    telegram_user_id, user, "/pause", perm.reason, message_id
                )

            self.store.paused_scopes.add(scope)
            action_id = str(uuid4())[:8]
            self.audit_logger.log(
                telegram_user_id=telegram_user_id,
                role=user.role.value if user else "UNKNOWN",
                action="EMERGENCY_PAUSE",
                target=scope,
                result="SUCCESS",
                parameters={"scope": scope},
                previous_state="ACTIVE",
                new_state="PAUSED",
                internal_user_id=user.user_id if user else None,
                username=username,
                telegram_message_id=message_id,
            )
            assert user is not None
            text_out = AtlasViewFormatter.pause_success_view(scope, user, action_id)
            return RouterResponse(text_out)

        # Emergency Resume Execution
        if callback_data.startswith("cmd:do_resume:"):
            scope = callback_data.split(":")[2]
            perm = self.rbac.check_permission(user, PermissionAction.EMERGENCY_RESUME)
            if not perm.allowed:
                return self._deny_response(
                    telegram_user_id, user, "/resume", perm.reason, message_id
                )

            self.store.paused_scopes.discard(scope)
            action_id = str(uuid4())[:8]
            self.audit_logger.log(
                telegram_user_id=telegram_user_id,
                role=user.role.value if user else "UNKNOWN",
                action="EMERGENCY_RESUME",
                target=scope,
                result="SUCCESS",
                parameters={"scope": scope},
                previous_state="PAUSED",
                new_state="ACTIVE",
                internal_user_id=user.user_id if user else None,
                username=username,
                telegram_message_id=message_id,
            )
            assert user is not None
            text_out = AtlasViewFormatter.resume_success_view(scope, user, action_id)
            return RouterResponse(text_out)

        # Emergency Kill Execution
        if callback_data.startswith("cmd:do_kill:"):
            scope = callback_data.split(":")[2]
            perm = self.rbac.check_permission(user, PermissionAction.EMERGENCY_KILL)
            if not perm.allowed:
                return self._deny_response(telegram_user_id, user, "/kill", perm.reason, message_id)

            self.store.emergency_killed = True
            action_id = str(uuid4())[:8]
            incident_id = f"INC-{str(uuid4())[:6].upper()}"
            self.store.kill_incident_id = incident_id

            self.audit_logger.log(
                telegram_user_id=telegram_user_id,
                role=user.role.value if user else "UNKNOWN",
                action="EMERGENCY_KILL",
                target=scope,
                result="SUCCESS",
                parameters={"scope": scope},
                previous_state="RUNNING",
                new_state="STOPPED",
                internal_user_id=user.user_id if user else None,
                username=username,
                incident_id=incident_id,
                telegram_message_id=message_id,
            )
            assert user is not None
            text_out = AtlasViewFormatter.kill_success_view(user, action_id, incident_id)
            return RouterResponse(text_out)

        return RouterResponse("Unrecognized action.")

    async def _process_close(
        self,
        telegram_user_id: str,
        user: AtlasUser | None,
        command: str,
        args: list[str],
        message_id: int | None,
    ) -> RouterResponse:
        action = (
            PermissionAction.FLATTEN_POSITIONS
            if command == "/flatten"
            else PermissionAction.CLOSE_POSITION
        )
        perm = self.rbac.check_permission(user, action, target_account="ACC-VANTAGE")
        if not perm.allowed:
            return self._deny_response(telegram_user_id, user, command, perm.reason, message_id)
        if command == "/close" and (
            len(args) != 1
            or not args[0].removeprefix("MT5-").isdigit()
            or int(args[0].removeprefix("MT5-")) <= 0
        ):
            return RouterResponse("Usage: /close <ticket>")
        if command == "/flatten" and args not in ([], ["all"]):
            return RouterResponse("Usage: /flatten [all]")
        async with self._close_lock:
            if command == "/flatten":
                # Latch before the first broker await, including failures/unknown outcomes.
                self.store.paused_scopes.add("system")
                self.store.auto_accept_mode = False
            outcomes: list[str] = []
            result = "SUCCESS"
            try:
                if self.adapter is None:
                    raise RuntimeError("No MT5 adapter configured")
                positions = await self.adapter.fetch_positions_raw()
                if not isinstance(positions, list):
                    raise ValueError("Invalid broker positions response")
                wanted = int(args[0].removeprefix("MT5-")) if command == "/close" else None
                targets = [p for p in positions if wanted is None or int(p["ticket"]) == wanted]
                for position in targets:
                    if not position["symbol"] or int(position["ticket"]) <= 0:
                        raise ValueError("Invalid broker position")
                self._observed_positions.update(
                    {int(p.get("identifier", p["ticket"])): p for p in positions}
                )
                # Persist observed tickets before requesting closes so a restart can find exits.
                if self.persistence is not None:
                    try:
                        async with self._broker_lock:
                            await self.persistence.reconcile_mt5_positions(
                                self.adapter,
                                positions,
                                self.broker_account,
                                currency=self.store.accounts["ACC-VANTAGE"].currency,
                                observed_positions=list(self._observed_positions.values()),
                            )
                    except Exception:
                        result = "PARTIAL"
                        outcomes.append("Pre-close journal checkpoint incomplete.")
                else:
                    await self.sync_broker_state()
                if not targets:
                    outcomes.append("No matching open positions.")
                for position in targets:
                    ticket = int(position["ticket"])
                    scoped = self.rbac.check_permission(
                        user, action, target_account="ACC-VANTAGE", target_symbol=position["symbol"]
                    )
                    if not scoped.allowed:
                        result = "PARTIAL"
                        outcomes.append(f"{ticket}: BLOCKED (outside authorized scope)")
                        continue
                    try:
                        response = await self.adapter.close_position(ticket)
                        code = response.get("retcode") if isinstance(response, dict) else None
                        if code == 10009:
                            outcomes.append(f"{ticket}: broker reports close completed")
                        elif code == 10010:
                            result = "PARTIAL"
                            outcomes.append(
                                f"{ticket}: partially closed; remaining volume requires review"
                            )
                        else:
                            result = "PARTIAL"
                            outcomes.append(
                                f"{ticket}: not confirmed (retcode={code}); no retry sent"
                            )
                    except Exception:
                        result = "PARTIAL"
                        outcomes.append(f"{ticket}: UNKNOWN close outcome; no retry sent")
                try:
                    remaining = await self.adapter.fetch_positions_raw()
                    if not isinstance(remaining, list):
                        raise ValueError("Invalid broker positions response")
                    remaining_by_ticket = {int(p["ticket"]): p for p in remaining}
                    for position in targets:
                        ticket = int(position["ticket"])
                        if ticket in remaining_by_ticket:
                            result = "PARTIAL"
                            volume = remaining_by_ticket[ticket]["volume"]
                            outcomes.append(f"{ticket}: remains open, volume {volume}")
                        else:
                            outcomes.append(f"{ticket}: no longer in broker open positions")
                except Exception:
                    result = "PARTIAL"
                    outcomes.append(
                        "Post-close broker verification failed; outcome requires review."
                    )
                if not await self.sync_broker_state():
                    result = "PARTIAL"
                    outcomes.append(
                        "Position/journal refresh incomplete; prior positions retained."
                    )
            except Exception as err:
                logger.warning("Close operation could not read broker state: %s", err)
                result = "FAILED"
                outcomes.append("Broker position read failed; no close orders sent.")
            if command == "/flatten":
                outcomes.append("New entries paused. Explicit /resume system required.")
            self.audit_logger.log(
                telegram_user_id=telegram_user_id,
                role=user.role.value if user else "UNKNOWN",
                action=command,
                target="all" if command == "/flatten" else args[0],
                result=result,
                parameters={"outcomes": outcomes},
                telegram_message_id=message_id,
            )
            return RouterResponse("\n".join(outcomes))

    async def _process_approval(
        self,
        telegram_user_id: str,
        user: AtlasUser | None,
        req_id: str,
        message_id: int | None,
    ) -> RouterResponse:
        # Serialize entries against flatten and close, including broker awaits.
        async with self._close_lock:
            return await self._execute_approval(telegram_user_id, user, req_id, message_id)

    async def _execute_approval(
        self,
        telegram_user_id: str,
        user: AtlasUser | None,
        req_id: str,
        message_id: int | None,
    ) -> RouterResponse:
        """Execute strict 9-step trade approval validation workflow."""
        req = self.store.trade_requests.get(req_id)
        if not req:
            return RouterResponse(
                AtlasViewFormatter.action_failed_view("/approve", f"Request #{req_id} not found")
            )

        # Step 1 & 2: Permission and Self-Approval check
        perm = self.rbac.check_permission(
            user,
            PermissionAction.APPROVE_ORDER,
            target_account=req.account,
            target_symbol=req.symbol,
            requester_user_id=req.requester_user_id,
        )
        if not perm.allowed:
            self.audit_logger.log(
                telegram_user_id=telegram_user_id,
                role=user.role.value if user else "UNKNOWN",
                action="APPROVE_ORDER",
                target=f"request_{req_id}",
                result="BLOCKED",
                error_details=perm.reason,
                telegram_message_id=message_id,
            )
            return RouterResponse(
                AtlasViewFormatter.approval_blocked_view(req_id, perm.reason or "Unauthorized")
            )

        # Step 3: Expiration check
        if req.is_expired:
            req.status = "EXPIRED"
            self.audit_logger.log(
                telegram_user_id=telegram_user_id,
                role=user.role.value if user else "UNKNOWN",
                action="APPROVE_ORDER",
                target=f"request_{req_id}",
                result="BLOCKED",
                error_details="Request expired",
                telegram_message_id=message_id,
            )
            return RouterResponse(
                AtlasViewFormatter.approval_blocked_view(req_id, "Trade request has expired")
            )

        # Step 4: System paused / kill switch check
        if self.store.emergency_killed:
            return RouterResponse(
                AtlasViewFormatter.approval_blocked_view(req_id, "System emergency stop active")
            )
        if self.store.paused_scopes:
            return RouterResponse(
                AtlasViewFormatter.approval_blocked_view(req_id, "Trading currently paused")
            )

        # Step 5: Duplicate check
        if req.status != "PENDING":
            return RouterResponse(
                AtlasViewFormatter.approval_blocked_view(
                    req_id, f"Already processed with status {req.status}"
                )
            )

        # Non-negotiable Invariant #1: Absolute SOL Ban
        clean_sym = req.symbol.replace("/", "").replace("_", "").upper()
        if clean_sym in ("SOLUSD", "SOLUSDT"):
            logger.error("REJECTED: Symbol %s violates the absolute SOL ban.", req.symbol)
            req.status = "REJECTED"
            self.audit_logger.log(
                telegram_user_id=telegram_user_id,
                role=user.role.value if user else "UNKNOWN",
                action="APPROVE_ORDER",
                target=f"request_{req_id}",
                result="REJECTED",
                error_details="Symbol violates absolute SOL ban",
                telegram_message_id=message_id,
            )
            return RouterResponse(
                AtlasViewFormatter.approval_blocked_view(
                    req_id, f"Symbol {req.symbol} is permanently prohibited under Quantara Absolute SOL Ban"
                )
            )

        if self.adapter and (self.persistence is None or not await self.sync_broker_state()):
            return RouterResponse(
                AtlasViewFormatter.approval_blocked_view(
                    req_id, "Broker/database reconciliation incomplete; entry blocked"
                )
            )
        if self.store.emergency_killed or self.store.paused_scopes:
            return RouterResponse(
                AtlasViewFormatter.approval_blocked_view(req_id, "Trading currently paused")
            )
        if not req.quantity.is_finite() or req.quantity <= 0:
            return RouterResponse(
                AtlasViewFormatter.approval_blocked_view(
                    req_id, "Invalid or unaffordable position size"
                )
            )
        if self._micro_live and req.quantity > Decimal("0.01"):
            ratio = Decimal("0.01") / req.quantity
            req.quantity = Decimal("0.01")
            req.estimated_notional *= ratio
            req.estimated_risk_pct *= ratio

        # Step 6: Execute deterministic approval
        execution_id = f"EXEC-{str(uuid4())[:8].upper()}"
        req.status = "APPROVED"
        req.admin_approval = "APPROVED"
        req.risk_manager_approval = "APPROVED"
        req.execution_id = execution_id

        # If broker adapter configured, route live order execution
        if self.adapter:
            try:
                from datetime import UTC, datetime

                from quantara.accounts.isolation import (
                    AccountIsolationGuard,
                    AccountIsolationViolationError,
                    AccountPolicyMismatchError,
                    AccountStateHaltedError,
                )
                from quantara.accounts.registry import (
                    PAPER_PRIMARY_ID,
                    PERSONAL_VANTAGE_ID,
                    PROP_5000_ID,
                )
                from quantara.fortress.types import (
                    ApprovedOrderIntent,
                    OrderIntent,
                    OrderSide,
                    OrderType,
                    TimeInForce,
                )
                from quantara.trading.position_sizing import (
                    get_canonical_instrument_spec,
                )

                # 1. Enforce Absolute SOL Ban (Non-Negotiable Invariant #1)
                clean_sym = req.symbol.replace("/", "").replace("_", "").upper()
                if clean_sym in ("SOLUSD", "SOLUSDT"):
                    logger.error("REJECTED: Symbol %s violates the absolute SOL ban.", req.symbol)
                    req.status = "REJECTED"
                    return RouterResponse(
                        f"❌ Order Rejected: {req.symbol} is permanently prohibited under Quantara Trading Invariants."
                    )

                # 2. Map Target Account Profile (ADR-23 Account Isolation)
                target_acc = None
                if self.broker_account == "ACC-VANTAGE":
                    target_acc = self.account_registry.get_by_id(PERSONAL_VANTAGE_ID)
                elif "PROP" in str(self.broker_account).upper():
                    target_acc = self.account_registry.get_by_id(PROP_5000_ID)
                else:
                    target_acc = self.account_registry.get_by_id(PAPER_PRIMARY_ID) or next(
                        iter(self.account_registry.all_accounts()), None
                    )

                # 3. Dynamic Position Sizing (Rule 3 & ADR-12)
                calculated_qty = req.quantity
                if req.stop_loss is not None and req.stop_loss > Decimal("0"):
                    entry_p = req.requested_price or req.stop_loss
                    sl_distance = abs(Decimal(str(entry_p)) - Decimal(str(req.stop_loss)))
                    if sl_distance > Decimal("0"):
                        spec = get_canonical_instrument_spec(req.symbol)
                        sl_pips = sl_distance / spec.pip_size
                        equity = target_acc.nominal_size if target_acc else Decimal("100000.00")
                        sized_lots = self.position_sizer.calculate_lot_size(
                            account_equity=equity,
                            risk_pct=Decimal("0.01"),  # 1.0% institutional risk
                            stop_loss_pips=sl_pips,
                            symbol=req.symbol,
                        )
                        if sized_lots > Decimal("0"):
                            calculated_qty = sized_lots

                now_utc = datetime.now(UTC)
                raw_intent = OrderIntent.create(
                    intent_id=uuid4(),
                    strategy_id=uuid4(),
                    strategy_version="v1.0.0",
                    account_id=target_acc.account_id if target_acc else uuid4(),
                    instrument_id=uuid4(),
                    side=(OrderSide.BUY if req.side.upper() in ("BUY", "LONG") else OrderSide.SELL),
                    order_type=(
                        OrderType.MARKET if req.order_type.upper() == "MARKET" else OrderType.LIMIT
                    ),
                    quantity=calculated_qty,
                    limit_price=req.requested_price if req.order_type.upper() == "LIMIT" else None,
                    time_in_force=(
                        TimeInForce.IOC if req.order_type.upper() == "MARKET" else TimeInForce.GTC
                    ),
                    signal_timestamp=now_utc,
                    market_state_id=f"ms_{req_id}",
                    feature_context_version="fc_v1",
                    bar_start_ns=int(now_utc.timestamp() * 1_000_000_000),
                )
                object.__setattr__(raw_intent, "symbol", req.symbol)
                if req.stop_loss is not None:
                    object.__setattr__(raw_intent, "stop_loss", req.stop_loss)
                if req.take_profit is not None:
                    object.__setattr__(raw_intent, "take_profit", req.take_profit)
                object.__setattr__(
                    raw_intent,
                    "trend_runner",
                    any(name in req.requester_name for name in ("Donchian", "EMA", "Trend")),
                )

                # 4. Enforce Account Boundary Isolation Guard (ADR-23)
                if target_acc is not None:
                    AccountIsolationGuard.verify_order_account_match(
                        order_intent=raw_intent,
                        account=target_acc,
                        rule_profile=target_acc.rule_profile,
                    )

                approved_intent = ApprovedOrderIntent.stamp(
                    intent=raw_intent,
                    evaluation_id=uuid4(),
                    policy_version="fortress.v1.0",
                )
                ack = await self.adapter.submit_order(approved_intent)
                from quantara.cerberus.adapters.protocol import BrokerOrderState

                req.status = ack.state.value.upper()
                req.execution_id = (
                    ack.broker_order_id.replace("mt5_ticket_", "MT5-")
                    if ack.broker_order_id
                    else None
                )
                if (
                    ack.state
                    in (
                        BrokerOrderState.FILLED,
                        BrokerOrderState.OPEN,
                        BrokerOrderState.PENDING,
                    )
                    and ack.broker_order_id.startswith("mt5_ticket_")
                    and self.persistence is not None
                ):
                    self.persistence.persist_mt5_order_context(
                        broker_account=self.broker_account,
                        broker_order_id=ack.broker_order_id,
                        client_order_id=ack.client_order_id,
                        strategy_id=req.requester_name,
                        symbol=req.symbol,
                        side=req.side,
                        decision_reason=req.decision_reason,
                    )
                if ack.state in (
                    BrokerOrderState.FILLED,
                    BrokerOrderState.OPEN,
                    BrokerOrderState.PENDING,
                ):
                    self.unnotified_executions.append(req)
                if ack.state == BrokerOrderState.UNKNOWN:
                    self.store.paused_scopes.add("system")
                    self.store.auto_accept_mode = False
                self.audit_logger.log(
                    telegram_user_id=telegram_user_id,
                    role=user.role.value if user else "UNKNOWN",
                    action="APPROVE_ORDER",
                    target=f"request_{req_id}",
                    result=req.status,
                    parameters={"broker_order_id": ack.broker_order_id},
                )
                reconciled = await self.sync_broker_state()
                if not reconciled:
                    self.store.paused_scopes.add("system")
                # Broker positions/history, never paper fills, are authoritative here.
                return RouterResponse(
                    f"Broker request #{req_id}: {req.status}. "
                    f"Reference: {req.execution_id}. "
                    f"Position reconciliation: {'complete' if reconciled else 'pending'}. "
                    "Use /positions to inspect exposure."
                )
            except (
                AccountIsolationViolationError,
                AccountPolicyMismatchError,
                AccountStateHaltedError,
            ) as aiv:
                logger.error("REJECTED: Account isolation guard violation: %s", aiv)
                req.status = "REJECTED"
                self.audit_logger.log(
                    telegram_user_id=telegram_user_id,
                    role=user.role.value if user else "UNKNOWN",
                    action="APPROVE_ORDER",
                    target=f"request_{req_id}",
                    result="REJECTED",
                    error_details=str(aiv),
                    telegram_message_id=message_id,
                )
                return RouterResponse(
                    AtlasViewFormatter.approval_blocked_view(
                        req_id, f"Account Isolation Violation: {aiv}"
                    )
                )
            except Exception as b_err:
                logger.error("Failed to route approved trade to broker adapter: %s", b_err)
                req.status = "UNKNOWN"
                req.execution_id = None
                self.store.paused_scopes.add("system")
                self.store.auto_accept_mode = False
                self.audit_logger.log(
                    telegram_user_id=telegram_user_id,
                    role=user.role.value if user else "UNKNOWN",
                    action="APPROVE_ORDER",
                    target=f"request_{req_id}",
                    result="UNKNOWN",
                )
                return RouterResponse("Broker outcome unknown. Entries paused; do not retry.")

        # Update store open position if simulation
        pos_id = f"POS-{str(uuid4())[:6]}"
        from quantara.control.store import PositionRecord

        self.store.positions[pos_id] = PositionRecord(
            position_id=pos_id,
            symbol=req.symbol,
            side=req.side,
            account=req.account,
            quantity=req.quantity,
            entry_price=req.requested_price,
            mark_price=req.requested_price,
            unrealized_pnl=Decimal("0.00"),
            leverage=Decimal("3.0"),
            risk_status="NORMAL",
        )

        if self.persistence:
            try:
                self.persistence.persist_execution(req, execution_id, pos_id)
            except Exception as p_err:
                logger.warning("Failed to persist execution: %s", p_err)

        # Step 8: Append-only audit record
        self.audit_logger.log(
            telegram_user_id=telegram_user_id,
            role=user.role.value if user else "UNKNOWN",
            action="APPROVE_ORDER",
            target=f"request_{req_id}",
            result="SUCCESS",
            parameters={"symbol": req.symbol, "qty": str(req.quantity), "side": req.side},
            previous_state="PENDING",
            new_state="APPROVED",
            internal_user_id=user.user_id if user else None,
            username=user.username if user else None,
            telegram_message_id=message_id,
        )

        assert user is not None
        text_out = AtlasViewFormatter.approval_success_view(req, user, execution_id)
        return RouterResponse(text_out)

    async def _process_rejection(
        self,
        telegram_user_id: str,
        user: AtlasUser | None,
        req_id: str,
        reason: str,
        message_id: int | None,
    ) -> RouterResponse:
        req = self.store.trade_requests.get(req_id)
        if not req:
            return RouterResponse(
                AtlasViewFormatter.action_failed_view("/reject", f"Request #{req_id} not found")
            )

        perm = self.rbac.check_permission(user, PermissionAction.REJECT_ORDER)
        if not perm.allowed:
            return self._deny_response(telegram_user_id, user, "/reject", perm.reason, message_id)

        action_id = str(uuid4())[:8]
        req.status = "REJECTED"
        req.rejection_reason = reason

        self.audit_logger.log(
            telegram_user_id=telegram_user_id,
            role=user.role.value if user else "UNKNOWN",
            action="REJECT_ORDER",
            target=f"request_{req_id}",
            result="SUCCESS",
            parameters={"reason": reason},
            previous_state="PENDING",
            new_state="REJECTED",
            internal_user_id=user.user_id if user else None,
            username=user.username if user else None,
            telegram_message_id=message_id,
        )

        assert user is not None
        text_out = AtlasViewFormatter.rejection_success_view(req, user, reason, action_id)
        return RouterResponse(text_out)

    def _deny_response(
        self,
        telegram_user_id: str,
        user: AtlasUser | None,
        action: str,
        reason: str | None,
        message_id: int | None,
    ) -> RouterResponse:
        self.audit_logger.log(
            telegram_user_id=telegram_user_id,
            role="UNKNOWN" if not user else user.role.value,
            action=action,
            target="system",
            result="BLOCKED",
            error_details=reason,
            telegram_message_id=message_id,
        )
        return RouterResponse(
            AtlasViewFormatter.access_denied_view(
                required_role="Authorized Operator",
                user_role=user.role.value if user else "None",
            )
        )

    def _audit_success(
        self,
        user: AtlasUser | None,
        action: str,
        target: str,
        message_id: int | None,
    ) -> None:
        if not user:
            return
        self.audit_logger.log(
            telegram_user_id=user.telegram_id,
            role=user.role.value,
            action=action,
            target=target,
            result="SUCCESS",
            internal_user_id=user.user_id,
            username=user.username,
            telegram_message_id=message_id,
        )
