"""Account isolation domain models and rule profiles (Quantara v2.1 Dual-Track Architecture).

Preserves ADR-12 (Decimal bit-exact math), ADR-18 (Deterministic risk authority),
and ADR-23 (Account and node isolation).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID, uuid4

from quantara.market_data import _as_decimal, _ensure_utc

__all__ = [
    "AccountType",
    "AccountStatus",
    "DrawdownType",
    "AccountRuleProfile",
    "AccountFinancialState",
    "AccountProfile",
]


class AccountType(StrEnum):
    """Execution track classification for account isolation (v2.1)."""

    PERSONAL_LIVE = "personal_live"          # Track 1: Real personal capital on Vantage MT5 ($500-$1,000)
    PROP_EVALUATION = "prop_evaluation"      # Track 2: Prop firm challenge / evaluation ($5,000 nominal)
    PROP_FUNDED = "prop_funded"              # Track 2: Passed evaluation; live funded prop capital
    PAPER_RESEARCH = "paper_research"        # Forward soak research ($100,000 virtual cash)


class AccountStatus(StrEnum):
    """Operational status of a trading account."""

    ACTIVE = "active"
    PAUSED = "paused"
    HALTED = "halted"
    BREACHED = "breached"
    RETIRED = "retired"


class DrawdownType(StrEnum):
    """Drawdown measurement semantics required by prop firm contracts."""

    STATIC = "static"                        # Measured against initial/nominal account balance
    TRAILING_EQUITY = "trailing_equity"      # Trails highest water mark of equity in real-time
    TRAILING_BALANCE = "trailing_balance"    # Trails closed balance at end-of-day


@dataclass(frozen=True)
class AccountRuleProfile:
    """Contractual and internal safety risk rules governing an account (ADR-18, ADR-31)."""

    profile_id: UUID
    account_id: UUID
    name: str
    version: int
    drawdown_type: DrawdownType
    nominal_size: Decimal

    # Contractual limits (hard rules defined by firm agreement)
    contractual_daily_loss_pct: Decimal       # e.g., Decimal("0.05") -> 5% ($250 on $5k)
    contractual_max_drawdown_pct: Decimal     # e.g., Decimal("0.10") -> 10% ($500 on $5k)
    profit_target_pct: Decimal | None         # e.g., Decimal("0.08") -> 8% ($400 on $5k Phase 1)

    # Internal safety buffers (FORTRESS halts well BEFORE firm breach)
    internal_daily_loss_pct: Decimal          # e.g., Decimal("0.025") -> 2.5% ($125 on $5k) or $62.50
    internal_max_drawdown_pct: Decimal        # e.g., Decimal("0.050") -> 5.0% ($250 on $5k) or $150.00
    risk_per_trade_pct: Decimal               # e.g., Decimal("0.005") -> 0.5% ($25.00 on $5k) or $12.50

    # Operational rules
    daily_reset_timezone: str = "UTC"         # Prop firm daily P&L reset timezone (e.g., UTC, America/New_York)
    allow_news_trading: bool = False          # Trading during high-impact red folder news
    allow_weekend_holding: bool = False       # Holding open positions over Friday market close
    minimum_trading_days: int = 5
    max_leverage: Decimal = Decimal("30.0")

    def __post_init__(self) -> None:
        for attr in (
            "nominal_size",
            "contractual_daily_loss_pct",
            "contractual_max_drawdown_pct",
            "internal_daily_loss_pct",
            "internal_max_drawdown_pct",
            "risk_per_trade_pct",
            "max_leverage",
        ):
            object.__setattr__(self, attr, _as_decimal(getattr(self, attr), field_name=attr))
        if self.profit_target_pct is not None:
            object.__setattr__(
                self, "profit_target_pct", _as_decimal(self.profit_target_pct, field_name="profit_target_pct")
            )
        object.__setattr__(self, "drawdown_type", DrawdownType(self.drawdown_type))

    @property
    def contractual_daily_loss_amount(self) -> Decimal:
        return self.nominal_size * self.contractual_daily_loss_pct

    @property
    def internal_daily_loss_amount(self) -> Decimal:
        return self.nominal_size * self.internal_daily_loss_pct

    @property
    def contractual_max_drawdown_amount(self) -> Decimal:
        return self.nominal_size * self.contractual_max_drawdown_pct

    @property
    def internal_max_drawdown_amount(self) -> Decimal:
        return self.nominal_size * self.internal_max_drawdown_pct

    @property
    def risk_per_trade_amount(self) -> Decimal:
        return self.nominal_size * self.risk_per_trade_pct

    @property
    def profit_target_amount(self) -> Decimal | None:
        if self.profit_target_pct is None:
            return None
        return self.nominal_size * self.profit_target_pct


@dataclass(frozen=True)
class AccountFinancialState:
    """Point-in-time financial snapshot evaluated by account-specific risk authorities."""

    balance: Decimal
    equity: Decimal
    available_margin: Decimal
    peak_equity: Decimal
    daily_starting_equity: Decimal
    gross_exposure: Decimal
    net_exposure: Decimal
    realized_daily_pnl: Decimal = Decimal("0")
    unrealized_pnl: Decimal = Decimal("0")

    def __post_init__(self) -> None:
        for attr in (
            "balance",
            "equity",
            "available_margin",
            "peak_equity",
            "daily_starting_equity",
            "gross_exposure",
            "net_exposure",
            "realized_daily_pnl",
            "unrealized_pnl",
        ):
            object.__setattr__(self, attr, _as_decimal(getattr(self, attr), field_name=attr))

    @property
    def current_drawdown_pct(self) -> Decimal:
        if self.peak_equity <= 0:
            return Decimal("0")
        return max(Decimal("0"), (self.peak_equity - self.equity) / self.peak_equity)

    @property
    def daily_loss_pct(self) -> Decimal:
        if self.daily_starting_equity <= 0:
            return Decimal("0")
        return max(Decimal("0"), (self.daily_starting_equity - self.equity) / self.daily_starting_equity)

    @property
    def drawdown_amount(self) -> Decimal:
        return max(Decimal("0"), self.peak_equity - self.equity)

    @property
    def daily_loss_amount(self) -> Decimal:
        return max(Decimal("0"), self.daily_starting_equity - self.equity)


@dataclass
class AccountProfile:
    """Canonical account entity ensuring absolute state and risk policy isolation."""

    account_id: UUID
    account_name: str
    account_type: AccountType
    broker_id: str
    currency: str
    nominal_size: Decimal
    status: AccountStatus = AccountStatus.ACTIVE
    rule_profile: AccountRuleProfile | None = None
    kill_switch_active: bool = False
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __post_init__(self) -> None:
        self.account_type = AccountType(self.account_type)
        self.status = AccountStatus(self.status)
        self.nominal_size = _as_decimal(self.nominal_size, field_name="nominal_size")
        self.created_at = _ensure_utc(self.created_at, field_name="created_at")
        self.updated_at = _ensure_utc(self.updated_at, field_name="updated_at")
