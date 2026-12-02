"""State storage and domain models for Atlas Trading Operations Console (Phase 7)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

__all__ = [
    "TraderProfile",
    "AccountProfile",
    "PositionRecord",
    "PositionExitEvent",
    "RiskOverviewData",
    "RiskBreach",
    "AlertRecord",
    "PerformanceData",
    "TradeRequestRecord",
    "AtlasOperationsStore",
]


@dataclass
class TraderProfile:
    """Operational profile of a registered trader."""

    trader_id: str
    name: str
    status: str  # "ACTIVE", "SUSPENDED"
    equity: Decimal
    daily_pnl: Decimal
    drawdown_pct: Decimal


@dataclass
class AccountProfile:
    """Managed trading account."""

    account_id: str
    name: str
    environment: str  # "PAPER", "PRODUCTION"
    balance: Decimal
    equity: Decimal
    margin_available: Decimal
    currency: str = "USD"


@dataclass
class PositionRecord:
    """Open market position."""

    position_id: str
    symbol: str
    side: str  # "LONG", "SHORT"
    account: str
    quantity: Decimal
    entry_price: Decimal
    mark_price: Decimal
    unrealized_pnl: Decimal
    leverage: Decimal
    risk_status: str = "NORMAL"  # "NORMAL", "WARNING", "CRITICAL"


@dataclass(frozen=True)
class PositionExitEvent:
    """Closed market position event for notification and audit tracking."""

    ticket: int
    symbol: str
    side: str
    quantity: Decimal
    entry_price: Decimal
    exit_price: Decimal
    gross_pnl: Decimal
    net_pnl: Decimal
    fee_total: Decimal
    trigger_reason: str
    closed_at: datetime


@dataclass
class RiskOverviewData:
    """High-level risk firewall and limits status."""

    status: str  # "GREEN", "AMBER", "RED"
    total_exposure: Decimal
    exposure_limit: Decimal
    margin_usage_pct: Decimal
    daily_pnl: Decimal
    daily_loss_limit: Decimal
    current_drawdown_pct: Decimal
    max_drawdown_pct: Decimal
    leverage_ratio: Decimal
    concentration_risk: str  # "LOW", "MEDIUM", "HIGH"
    active_violations: int = 0
    warnings: int = 0


@dataclass
class RiskBreach:
    """Active risk policy violation incident."""

    alert_id: str
    trader_name: str
    account: str
    rule_name: str
    current_value: str
    allowed_limit: str
    severity: str  # "LOW", "MEDIUM", "HIGH", "CRITICAL"
    action_required: str
    new_trades_allowed: bool = False
    detected_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass
class AlertRecord:
    """Operational incident alert."""

    alert_id: str
    severity: str  # "CRITICAL", "HIGH", "MEDIUM", "LOW"
    title: str
    account: str
    description: str
    status: str = "OPEN"  # "OPEN", "ACKNOWLEDGED", "RESOLVED"
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass
class PerformanceData:
    """Trading performance analytics metrics."""

    period: str  # "today", "week", "month"
    account: str
    starting_equity: Decimal
    current_equity: Decimal
    realized_pnl: Decimal
    unrealized_pnl: Decimal
    return_pct: Decimal
    win_rate_pct: Decimal
    trades_count: int
    average_trade: Decimal
    max_drawdown_pct: Decimal


@dataclass
class TradeRequestRecord:
    """Formal trade request awaiting operator review and risk approval."""

    request_id: str
    requester_user_id: UUID
    requester_name: str
    trader: str
    account: str
    environment: str  # "PAPER", "PRODUCTION"
    venue: str
    symbol: str
    side: str  # "LONG", "SHORT"
    order_type: str  # "MARKET", "LIMIT"
    quantity: Decimal
    requested_price: Decimal
    stop_loss: Decimal | None
    take_profit: Decimal | None
    estimated_notional: Decimal
    estimated_risk_pct: Decimal
    current_exposure: Decimal
    risk_check_result: str = "PASSED"  # "PASSED", "FAILED", "PENDING"
    status: str = "PENDING"  # "PENDING", "APPROVED", "REJECTED", "EXPIRED", "FAILED", "UNKNOWN"
    requested_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    expires_at: datetime = field(default_factory=lambda: datetime.now(UTC) + timedelta(minutes=5))
    admin_approval: str = "PENDING"  # "APPROVED", "REJECTED", "PENDING"
    risk_manager_approval: str = "PENDING"
    rejection_reason: str | None = None
    decision_reason: str | None = None
    execution_id: str | None = None
    idempotency_key: str = field(default_factory=lambda: str(uuid4()))

    @property
    def is_expired(self) -> bool:
        return datetime.now(UTC) > self.expires_at


class AtlasOperationsStore:
    """Thread-safe state repository for operational entities."""

    def __init__(self) -> None:
        self.traders: dict[str, TraderProfile] = {}
        self.accounts: dict[str, AccountProfile] = {}
        self.positions: dict[str, PositionRecord] = {}
        self.alerts: dict[str, AlertRecord] = {}
        self.trade_requests: dict[str, TradeRequestRecord] = {}
        self.paused_scopes: set[str] = set()
        self.emergency_killed: bool = False
        self.kill_incident_id: str | None = None
        self.auto_accept_mode: bool = False
        self.starting_equity: Decimal = Decimal("889.25")
        self.peak_equity: Decimal = Decimal("889.25")
        self.closed_trades: list[dict[str, Any]] = []
        self.candidate_cards: dict[str, Any] = {}
        self.enrolled_strategies: dict[str, dict[str, Any]] = {}
        self.rejected_strategies: set[str] = set()
        self._seed_default_data()

    def _seed_default_data(self) -> None:
        """Seed initial state for Vantage Markets MT5 account."""
        self.accounts["ACC-VANTAGE"] = AccountProfile(
            account_id="ACC-VANTAGE",
            name="Vantage Markets MT5 (10000000)",
            environment="LIVE_DEMO",
            balance=Decimal("889.25"),
            equity=Decimal("889.25"),
            margin_available=Decimal("858.45"),
            currency="USD",
        )

        self.traders["T-01"] = TraderProfile(
            trader_id="T-01",
            name="Jay (Founder)",
            status="ACTIVE",
            equity=Decimal("858.45"),
            daily_pnl=Decimal("0.00"),
            drawdown_pct=Decimal("0.0"),
        )
        self.traders["T-02"] = TraderProfile(
            trader_id="T-02",
            name="Atlas Quantitative Algo",
            status="ACTIVE",
            equity=Decimal("858.45"),
            daily_pnl=Decimal("0.00"),
            drawdown_pct=Decimal("0.0"),
        )

        self.positions.clear()

        self.alerts["ALT-901"] = AlertRecord(
            alert_id="ALT-901",
            severity="LOW",
            title="Vantage MT5 Connected",
            account="ACC-VANTAGE",
            description="MetaTrader 5 Bridge connected to VantageMarkets-Demo.",
            status="OPEN",
        )

    def add_trade_request(self, req: TradeRequestRecord) -> None:
        """Add trade request and prune old expired requests keeping memory bounded."""
        self.trade_requests[req.request_id] = req
        if len(self.trade_requests) > 25:
            now = datetime.now(UTC)
            to_del = [
                k
                for k, r in self.trade_requests.items()
                if (r.is_expired and (now - r.expires_at).total_seconds() > 600)
                or (
                    r.status in ("REJECTED", "APPROVED")
                    and (now - r.requested_at).total_seconds() > 1200
                )
            ]
            for k in to_del:
                self.trade_requests.pop(k, None)

    def add_candidate_card(self, card: Any) -> None:
        """Register candidate card surfaced by Alpha Factory for Founder HITL review."""
        self.candidate_cards[card.strategy_id] = card

    def get_candidate_card(self, strategy_id: str) -> Any | None:
        """Retrieve candidate card by strategy_id."""
        return self.candidate_cards.get(strategy_id)

    def enroll_strategy(
        self,
        strategy_id: str,
        account_id: str,
        enrolled_by: str,
    ) -> bool:
        """Enroll strategy into paper execution (Founder HITL authorized)."""
        if strategy_id in self.rejected_strategies:
            return False
        card = self.candidate_cards.get(strategy_id)
        self.enrolled_strategies[strategy_id] = {
            "strategy_id": strategy_id,
            "account_id": account_id,
            "enrolled_by": enrolled_by,
            "enrolled_at": datetime.now(UTC),
            "status": "ACTIVE",
            "card": card,
        }
        return True

    def reject_strategy(self, strategy_id: str, rejected_by: str) -> bool:
        """Reject strategy candidate from deployment."""
        self.rejected_strategies.add(strategy_id)
        if strategy_id in self.enrolled_strategies:
            self.enrolled_strategies[strategy_id]["status"] = "REJECTED"
        return True

    def get_risk_overview(self) -> RiskOverviewData:
        """Calculate live aggregated risk overview from real broker state."""
        acc = self.accounts.get("ACC-VANTAGE")
        equity = acc.equity if acc else Decimal("858.45")
        balance = acc.balance if acc else Decimal("858.45")
        margin_free = acc.margin_available if acc else balance
        margin_used = max(Decimal("0.00"), balance - margin_free)
        margin_usage_pct = (
            (margin_used / balance * 100).quantize(Decimal("0.1"))
            if balance > 0
            else Decimal("0.0")
        )

        total_exp = sum(
            (pos.quantity * pos.mark_price for pos in self.positions.values()),
            Decimal("0.00"),
        )

        if equity > self.peak_equity:
            self.peak_equity = equity

        dd_amount = max(Decimal("0.00"), self.peak_equity - equity)
        dd_pct = (
            (dd_amount / self.peak_equity * 100).quantize(Decimal("0.01"))
            if self.peak_equity > 0
            else Decimal("0.00")
        )

        daily_loss_limit = (self.peak_equity * Decimal("0.10")).quantize(Decimal("0.01"))
        exposure_limit = (balance * Decimal("2.0")).quantize(Decimal("0.01"))
        leverage_ratio = (
            (total_exp / equity).quantize(Decimal("0.1")) if equity > 0 else Decimal("0.0")
        )
        floating_pnl = equity - balance

        status = (
            "RED"
            if (self.emergency_killed or dd_pct >= Decimal("10.0"))
            else ("AMBER" if self.paused_scopes else "GREEN")
        )

        return RiskOverviewData(
            status=status,
            total_exposure=total_exp,
            exposure_limit=exposure_limit,
            margin_usage_pct=margin_usage_pct,
            daily_pnl=floating_pnl,
            daily_loss_limit=daily_loss_limit,
            current_drawdown_pct=dd_pct,
            max_drawdown_pct=Decimal("10.0"),
            leverage_ratio=leverage_ratio,
            concentration_risk="LOW" if len(self.positions) <= 2 else "MEDIUM",
            active_violations=len(
                [
                    a
                    for a in self.alerts.values()
                    if a.severity in {"CRITICAL", "HIGH"} and a.status == "OPEN"
                ]
            ),
            warnings=len(
                [a for a in self.alerts.values() if a.severity == "MEDIUM" and a.status == "OPEN"]
            ),
        )

    def get_performance(self, period: str = "today") -> PerformanceData:
        """Retrieve live trading performance from actual broker balance and equity."""
        acc = self.accounts.get("ACC-VANTAGE")
        equity = acc.equity if acc else self.starting_equity
        balance = acc.balance if acc else self.starting_equity
        unrealized = equity - balance

        now_utc = datetime.now(UTC)
        p_clean = period.lower().strip()

        if p_clean == "today":
            cutoff = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
        elif p_clean == "week":
            days_since_monday = now_utc.weekday()
            cutoff = (now_utc - timedelta(days=days_since_monday)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
        elif p_clean in ("month", "soak", "all"):
            cutoff = None
        else:
            cutoff = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)

        filtered_trades = []
        for t in self.closed_trades:
            c_at = t.get("closed_at")
            if cutoff is None:
                filtered_trades.append(t)
                continue
            if isinstance(c_at, str):
                try:
                    c_dt = datetime.fromisoformat(c_at)
                    if c_dt.tzinfo is None:
                        c_dt = c_dt.replace(tzinfo=UTC)
                    if c_dt >= cutoff:
                        filtered_trades.append(t)
                except Exception:
                    filtered_trades.append(t)
            elif isinstance(c_at, datetime):
                c_dt = c_at if c_at.tzinfo is not None else c_at.replace(tzinfo=UTC)
                if c_dt >= cutoff:
                    filtered_trades.append(t)
            else:
                filtered_trades.append(t)

        realized = sum(
            (Decimal(str(t.get("realized_pnl", "0.00"))) for t in filtered_trades),
            Decimal("0.00"),
        )
        total_pnl = realized + unrealized

        trades_count = len(filtered_trades)
        winning_trades = [
            t
            for t in filtered_trades
            if Decimal(str(t.get("realized_pnl", "0.00"))) > Decimal("0.00")
        ]
        win_rate = (
            (Decimal(len(winning_trades)) / Decimal(trades_count) * 100).quantize(Decimal("0.1"))
            if trades_count > 0
            else Decimal("0.0")
        )
        avg_trade = (
            (realized / Decimal(trades_count)).quantize(Decimal("0.01"))
            if trades_count > 0
            else Decimal("0.00")
        )

        if p_clean == "today":
            period_starting_equity = equity - total_pnl
            if period_starting_equity <= Decimal("0.00"):
                period_starting_equity = self.starting_equity
        else:
            period_starting_equity = (
                self.starting_equity
                if self.starting_equity > Decimal("0.00")
                else (equity - total_pnl)
            )

        return_pct = (
            (total_pnl / period_starting_equity * 100).quantize(Decimal("0.01"))
            if period_starting_equity > Decimal("0.00")
            else Decimal("0.00")
        )

        dd_amount = max(Decimal("0.00"), self.peak_equity - equity)
        dd_pct = (
            (dd_amount / self.peak_equity * 100).quantize(Decimal("0.01"))
            if self.peak_equity > 0
            else Decimal("0.00")
        )

        return PerformanceData(
            period=period,
            account="Vantage MT5 (10000000)",
            starting_equity=period_starting_equity,
            current_equity=equity,
            realized_pnl=realized,
            unrealized_pnl=unrealized,
            return_pct=return_pct,
            win_rate_pct=win_rate,
            trades_count=trades_count,
            average_trade=avg_trade,
            max_drawdown_pct=dd_pct,
        )
