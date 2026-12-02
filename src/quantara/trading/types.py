"""Trading domain models and records (Phase 6 M6 / ADR-23, ADR-26)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from quantara.cerberus.adapters.protocol import BrokerOrderState
from quantara.fortress.types import FortressPolicyConfig
from quantara.market_data import _as_decimal, _ensure_utc

__all__ = [
    "PaperAccount",
    "EnrolledStrategy",
    "CausalExecutionRecord",
    "PipelineStepReport",
]


@dataclass(frozen=True)
class PaperAccount:
    """Paper trading account entity bound strictly to account_type='PAPER'."""

    account_id: UUID
    account_name: str
    cash_balance: Decimal
    currency: str = "USD"
    account_type: str = "PAPER"
    created_at: datetime = datetime.now(UTC)

    def __post_init__(self) -> None:
        if self.account_type != "PAPER":
            raise ValueError("account_type must be strictly 'PAPER'")
        object.__setattr__(
            self, "cash_balance", _as_decimal(self.cash_balance, field_name="cash_balance")
        )
        object.__setattr__(
            self, "created_at", _ensure_utc(self.created_at, field_name="created_at")
        )


@dataclass(frozen=True)
class EnrolledStrategy:
    """Strategy enrolled for paper execution after Phase 5 promotion verification."""

    enrollment_id: UUID
    strategy_id: str
    account_id: UUID
    policy_config: FortressPolicyConfig
    enrolled_by: str
    enrolled_at: datetime
    active: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "enrolled_at", _ensure_utc(self.enrolled_at, field_name="enrolled_at")
        )


@dataclass(frozen=True)
class CausalExecutionRecord:
    """Full causal execution record binding fill to market state and risk verdict (ADR-26)."""

    fill_id: UUID
    order_id: UUID
    client_order_id: str
    broker_fill_id: str
    market_state_id: str
    feature_context_version: str
    intent_id: UUID
    risk_evaluation_id: UUID
    fill_price: Decimal
    fill_quantity: Decimal
    fee: Decimal
    reconciliation_id: UUID | None = None
    fee_currency: str = "USD"
    filled_at: datetime = datetime.now(UTC)
    realized_pnl: Decimal = Decimal("0.0")
    gross_pnl: Decimal = Decimal("0.0")
    execution_kind: str = "ENTRY"
    data_mode: str = "HISTORICAL_REPLAY"
    decision_bar_close_at: datetime | None = None
    broker_tick_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.data_mode not in ("LIVE_FEED", "HISTORICAL_REPLAY", "UNKNOWN"):
            raise ValueError(f"Invalid execution data_mode: {self.data_mode}")
        if self.decision_bar_close_at is not None:
            object.__setattr__(
                self,
                "decision_bar_close_at",
                _ensure_utc(self.decision_bar_close_at, field_name="decision_bar_close_at"),
            )
        if self.broker_tick_at is not None:
            object.__setattr__(
                self,
                "broker_tick_at",
                _ensure_utc(self.broker_tick_at, field_name="broker_tick_at"),
            )
        object.__setattr__(
            self, "fill_price", _as_decimal(self.fill_price, field_name="fill_price")
        )
        object.__setattr__(
            self, "fill_quantity", _as_decimal(self.fill_quantity, field_name="fill_quantity")
        )
        object.__setattr__(self, "fee", _as_decimal(self.fee, field_name="fee"))
        object.__setattr__(self, "filled_at", _ensure_utc(self.filled_at, field_name="filled_at"))
        object.__setattr__(
            self, "realized_pnl", _as_decimal(self.realized_pnl, field_name="realized_pnl")
        )
        object.__setattr__(
            self, "gross_pnl", _as_decimal(self.gross_pnl, field_name="gross_pnl")
        )


@dataclass(frozen=True)
class PipelineStepReport:
    """Trace and telemetry emitted at each pipeline bar or trade evaluation step."""

    timestamp: datetime
    market_state_id: str
    feature_context_version: str
    signal_emitted: bool
    risk_verdict: str
    order_id: UUID | None
    client_order_id: str | None
    broker_state: BrokerOrderState | None
    fill_price: Decimal | None
    fill_quantity: Decimal | None
    reconciled: bool
    notes: str = ""
