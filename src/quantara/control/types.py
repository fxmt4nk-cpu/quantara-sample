"""Domain models for Telegram Control Gateway and Founder HITL interaction (Phase 7 M3)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from quantara.fortress.types import OrderSide, OrderType
from quantara.market_data import _as_decimal, _ensure_utc

__all__ = [
    "AlertSeverity",
    "TelegramAlert",
    "ProposalStatus",
    "TradeProposal",
    "ControlCommandType",
    "ControlCommand",
    "CommandExecutionResult",
]


class AlertSeverity(StrEnum):
    """Severity classification for operational Telegram alerts."""

    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"
    EMERGENCY = "emergency"


@dataclass(frozen=True)
class TelegramAlert:
    """Operational alert message dispatched to Status Bot."""

    severity: AlertSeverity
    title: str
    message: str
    alert_id: UUID = field(default_factory=uuid4)
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "severity", AlertSeverity(self.severity))
        object.__setattr__(self, "timestamp", _ensure_utc(self.timestamp, "timestamp"))


class ProposalStatus(StrEnum):
    """Lifecycle states of a Founder-reviewable trade proposal."""

    CREATED = "created"
    PENDING_ACTION = "pending_action"
    APPROVED = "approved"
    DENIED = "denied"
    EXPIRED = "expired"
    EXECUTED = "executed"
    FAILED_RISK = "failed_risk"


@dataclass
class TradeProposal:
    """Trade proposal presented to Founder for manual interactive review."""

    proposal_id: UUID
    strategy_id: UUID
    strategy_version: str
    account_id: UUID
    instrument_id: UUID
    symbol: str
    side: OrderSide
    order_type: OrderType
    quantity: Decimal
    proposed_entry: Decimal
    bar_start_ns: int
    market_state_id: str
    feature_context_version: str
    limit_price: Decimal | None = None
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None
    risk_reward_ratio: Decimal | None = None
    status: ProposalStatus = ProposalStatus.CREATED
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    expires_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    ai_summary: str | None = None
    rejection_reason: str | None = None

    def __post_init__(self) -> None:
        self.side = OrderSide(self.side)
        self.order_type = OrderType(self.order_type)
        self.status = ProposalStatus(self.status)
        self.quantity = _as_decimal(self.quantity, field_name="quantity")
        self.proposed_entry = _as_decimal(self.proposed_entry, field_name="proposed_entry")
        if self.limit_price is not None:
            self.limit_price = _as_decimal(self.limit_price, field_name="limit_price")
        if self.stop_loss is not None:
            self.stop_loss = _as_decimal(self.stop_loss, field_name="stop_loss")
        if self.take_profit is not None:
            self.take_profit = _as_decimal(self.take_profit, field_name="take_profit")
        if self.risk_reward_ratio is not None:
            self.risk_reward_ratio = _as_decimal(
                self.risk_reward_ratio, field_name="risk_reward_ratio"
            )
        self.created_at = _ensure_utc(self.created_at, "created_at")
        self.expires_at = _ensure_utc(self.expires_at, "expires_at")

    @property
    def is_expired(self) -> bool:
        """Check whether proposal validity duration has passed."""
        return datetime.now(UTC) > self.expires_at


class ControlCommandType(StrEnum):
    """Predefined fixed command registry for Telegram Admin Bot."""

    EXECUTE_TRADE = "execute_trade"
    DENY_TRADE = "deny_trade"
    VIEW_DETAILS = "view_details"
    VIEW_RISK = "view_risk"
    PAUSE_STRATEGY = "pause_strategy"
    EMERGENCY_STOP = "emergency_stop"
    VIEW_SYSTEM_STATUS = "view_system_status"


@dataclass(frozen=True)
class ControlCommand:
    """Deterministic command payload submitted to Control Gateway."""

    command_id: UUID
    command_type: ControlCommandType
    actor_id: str
    proposal_id: UUID | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __post_init__(self) -> None:
        object.__setattr__(self, "command_type", ControlCommandType(self.command_type))
        object.__setattr__(self, "timestamp", _ensure_utc(self.timestamp, "timestamp"))


@dataclass(frozen=True)
class CommandExecutionResult:
    """Outcome of command execution by Control API."""

    command_id: UUID
    success: bool
    message: str
    order_id: UUID | None = None
    details: dict[str, Any] = field(default_factory=dict)
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))
