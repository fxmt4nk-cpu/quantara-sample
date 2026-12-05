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
    "compute_evidence_grade",
]


def compute_evidence_grade(
    *,
    data_mode: str,
    fill_ratio: Decimal = Decimal("1.0"),
    fees_verified: bool = True,
    reconciled: bool = True,
    has_quality_flag: bool = False,
    known_bad: bool = False,
    filled_at: datetime | None = None,
    fix_effective_at: datetime | None = None,
) -> str:
    """Compute Phase 0.4 evidence grade (A, B, C, or X) for an execution or round trip.

    Rules:
    - X: excluded known-bad or before fix_effective_at.
    - C: non-LIVE_FEED (replay/degraded/unknown), partial fill (fill_ratio < 1.0), or unreconciled.
    - B: LIVE_FEED + full fill + reconciled, but has one quality flag or unverified fees.
    - A: LIVE_FEED + full fill + verified fees + reconciled + no quality flags.
    """
    if known_bad:
        return "X"
    if (
        fix_effective_at is not None
        and filled_at is not None
        and _ensure_utc(filled_at, field_name="filled_at")
        < _ensure_utc(fix_effective_at, field_name="fix_effective_at")
    ):
        return "X"
    if data_mode != "LIVE_FEED" or fill_ratio < Decimal("1.0") or not reconciled:
        return "C"
    if has_quality_flag or not fees_verified:
        return "B"
    return "A"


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
    requested_quantity: Decimal | None = None
    fill_ratio: Decimal = Decimal("1.0")
    quote_timestamp: datetime | None = None
    quote_source: str | None = None
    entry_fee: Decimal = Decimal("0.0")
    exit_fee: Decimal = Decimal("0.0")
    slippage: Decimal = Decimal("0.0")
    net_pnl: Decimal | None = None
    evidence_grade: str | None = None
    exit_reason_code: str | None = None
    exit_reason_detail: str | None = None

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
        if self.quote_timestamp is not None:
            object.__setattr__(
                self,
                "quote_timestamp",
                _ensure_utc(self.quote_timestamp, field_name="quote_timestamp"),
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
        object.__setattr__(
            self, "fill_ratio", _as_decimal(self.fill_ratio, field_name="fill_ratio")
        )
        object.__setattr__(
            self, "entry_fee", _as_decimal(self.entry_fee, field_name="entry_fee")
        )
        object.__setattr__(
            self, "exit_fee", _as_decimal(self.exit_fee, field_name="exit_fee")
        )
        object.__setattr__(
            self, "slippage", _as_decimal(self.slippage, field_name="slippage")
        )
        if self.requested_quantity is not None:
            object.__setattr__(
                self,
                "requested_quantity",
                _as_decimal(self.requested_quantity, field_name="requested_quantity"),
            )
        if self.net_pnl is not None:
            object.__setattr__(
                self, "net_pnl", _as_decimal(self.net_pnl, field_name="net_pnl")
            )
        if self.evidence_grade is None:
            object.__setattr__(
                self,
                "evidence_grade",
                compute_evidence_grade(
                    data_mode=self.data_mode,
                    fill_ratio=self.fill_ratio,
                    fees_verified=True,
                    reconciled=True,
                    has_quality_flag=(self.quote_source in (None, "unknown")),
                    filled_at=self.filled_at,
                ),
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
