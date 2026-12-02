"""FORTRESS domain models and contracts (Phase 6 M3 / ADR-17, ADR-18, ADR-24)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from quantara.market_data import _as_decimal, _ensure_utc

__all__ = [
    "OrderSide",
    "OrderType",
    "TimeInForce",
    "KillSwitchState",
    "RiskDecisionVerdict",
    "RiskRejectionReason",
    "OrderIntent",
    "ApprovedOrderIntent",
    "RiskEvaluationResult",
    "AccountRiskSnapshot",
    "FortressPolicyConfig",
]


class OrderSide(StrEnum):
    BUY = "buy"
    SELL = "sell"


class OrderType(StrEnum):
    MARKET = "market"
    LIMIT = "limit"


class TimeInForce(StrEnum):
    GTC = "gtc"
    IOC = "ioc"
    FOK = "fok"


class KillSwitchState(StrEnum):
    NORMAL = "normal"
    WARNING = "warning"
    NEW_ORDERS_HALTED = "new_orders_halted"
    FLATTEN_REQUIRED = "flatten_required"
    EMERGENCY_STOP = "emergency_stop"


class RiskDecisionVerdict(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


class RiskRejectionReason(StrEnum):
    MAX_DRAWDOWN_EXCEEDED = "max_drawdown_exceeded"
    DAILY_LOSS_EXCEEDED = "daily_loss_exceeded"
    INSUFFICIENT_MARGIN = "insufficient_margin"
    MAX_EXPOSURE_EXCEEDED = "max_exposure_exceeded"
    MAX_ORDER_SIZE_EXCEEDED = "max_order_size_exceeded"
    MIN_ORDER_SIZE_VIOLATED = "min_order_size_violated"
    PRICE_OUTSIDE_BAND = "price_outside_band"
    SPREAD_TOO_WIDE = "spread_too_wide"
    STALE_MARKET_DATA = "stale_market_data"
    DATA_QUALITY_DEGRADED = "data_quality_degraded"
    KILL_SWITCH_ACTIVE = "kill_switch_active"
    SYSTEM_NOT_SYNCHRONIZED = "system_not_synchronized"
    CAPITAL_CEILING_EXCEEDED = "capital_ceiling_exceeded"
    MAX_LEVERAGE_EXCEEDED = "max_leverage_exceeded"
    STOPLOSS_GUARD_COOLDOWN = "stoploss_guard_cooldown"
    TURBULENCE_CRITICAL = "turbulence_critical"
    REGIME_MISMATCH = "regime_mismatch"


@dataclass(frozen=True)
class OrderIntent:
    """Canonical declarative order intent emitted by strategy/signal evaluators (ADR-17)."""

    intent_id: UUID
    strategy_id: UUID
    strategy_version: str
    account_id: UUID
    instrument_id: UUID
    side: OrderSide
    order_type: OrderType
    quantity: Decimal
    limit_price: Decimal | None
    time_in_force: TimeInForce
    signal_timestamp: datetime
    market_state_id: str
    feature_context_version: str
    idempotency_key: str
    strategy_type: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "side", OrderSide(self.side))
        object.__setattr__(self, "order_type", OrderType(self.order_type))
        object.__setattr__(self, "time_in_force", TimeInForce(self.time_in_force))
        object.__setattr__(self, "quantity", _as_decimal(self.quantity, field_name="quantity"))
        if self.limit_price is not None:
            object.__setattr__(
                self, "limit_price", _as_decimal(self.limit_price, field_name="limit_price")
            )
        if self.order_type == OrderType.LIMIT and self.limit_price is None:
            raise ValueError("limit_price is mandatory for LIMIT order intents")
        if self.quantity <= 0:
            raise ValueError("quantity must be strictly positive")
        object.__setattr__(
            self, "signal_timestamp", _ensure_utc(self.signal_timestamp, "signal_timestamp")
        )

    @classmethod
    def create(
        cls,
        *,
        intent_id: UUID,
        strategy_id: UUID,
        strategy_version: str,
        account_id: UUID,
        instrument_id: UUID,
        side: OrderSide,
        order_type: OrderType,
        quantity: Decimal,
        limit_price: Decimal | None,
        time_in_force: TimeInForce,
        signal_timestamp: datetime,
        market_state_id: str,
        feature_context_version: str,
        bar_start_ns: int,
        strategy_type: str | None = None,
    ) -> OrderIntent:
        """Create an OrderIntent and compute its canonical deterministic SHA-256 idempotency key."""
        idempotency_payload = (
            f"{strategy_id}:{account_id}:{instrument_id}:{bar_start_ns}:"
            f"{side.value}:{order_type.value}"
        )
        idempotency_key = hashlib.sha256(idempotency_payload.encode()).hexdigest()

        return cls(
            intent_id=intent_id,
            strategy_id=strategy_id,
            strategy_version=strategy_version,
            account_id=account_id,
            instrument_id=instrument_id,
            side=side,
            order_type=order_type,
            quantity=quantity,
            limit_price=limit_price,
            time_in_force=time_in_force,
            signal_timestamp=signal_timestamp,
            market_state_id=market_state_id,
            feature_context_version=feature_context_version,
            idempotency_key=idempotency_key,
            strategy_type=strategy_type,
        )


@dataclass(frozen=True)
class AccountRiskSnapshot:
    """Real-time financial status of trading account evaluated by FORTRESS."""

    equity: Decimal
    balance: Decimal
    available_margin: Decimal
    peak_equity: Decimal
    daily_starting_equity: Decimal
    gross_exposure: Decimal
    net_exposure: Decimal

    def __post_init__(self) -> None:
        for attr in (
            "equity",
            "balance",
            "available_margin",
            "peak_equity",
            "daily_starting_equity",
            "gross_exposure",
            "net_exposure",
        ):
            object.__setattr__(self, attr, _as_decimal(getattr(self, attr), field_name=attr))

    @property
    def current_drawdown_pct(self) -> Decimal:
        if self.peak_equity <= 0:
            return Decimal("0")
        return (self.peak_equity - self.equity) / self.peak_equity

    @property
    def daily_loss_pct(self) -> Decimal:
        if self.daily_starting_equity <= 0:
            return Decimal("0")
        return (self.daily_starting_equity - self.equity) / self.daily_starting_equity

    def with_allocation_ceiling(self, ceiling: Decimal) -> AccountRiskSnapshot:
        """Return constrained snapshot where authorized capital is bounded by ceiling.

        Actual broker balance, equity, and margin remain observable for reconciliation,
        while authorized trading baseline equity is bounded to the ceiling.
        Drawdown and daily loss are measured against the authorized allocation ceiling.
        """
        ceiling_dec = _as_decimal(ceiling, field_name="ceiling")
        if self.peak_equity > ceiling_dec:
            dollar_dd = max(Decimal("0"), self.peak_equity - self.equity)
            effective_peak = ceiling_dec
            effective_equity = max(Decimal("0"), ceiling_dec - dollar_dd)

            dollar_daily_loss = max(Decimal("0"), self.daily_starting_equity - self.equity)
            effective_daily = ceiling_dec
            if dollar_daily_loss > 0:
                effective_equity = min(
                    effective_equity, max(Decimal("0"), ceiling_dec - dollar_daily_loss)
                )
        else:
            effective_equity = min(self.equity, ceiling_dec)
            effective_peak = min(self.peak_equity, ceiling_dec)
            effective_daily = min(self.daily_starting_equity, ceiling_dec)

        effective_margin = min(self.available_margin, effective_equity)
        effective_balance = min(self.balance, effective_equity)

        return AccountRiskSnapshot(
            equity=effective_equity,
            balance=effective_balance,
            available_margin=effective_margin,
            peak_equity=effective_peak,
            daily_starting_equity=effective_daily,
            gross_exposure=self.gross_exposure,
            net_exposure=self.net_exposure,
        )


@dataclass(frozen=True)
class FortressPolicyConfig:
    """Strict pre-trade risk policy configuration (AI has ZERO authority to alter)."""

    max_drawdown_pct: Decimal = Decimal("0.10")  # 10%
    max_daily_loss_pct: Decimal = Decimal("0.03")  # 3%
    max_gross_exposure: Decimal = Decimal("100000.00")
    max_order_notional: Decimal = Decimal("25000.00")
    min_order_notional: Decimal = Decimal("10.00")
    max_spread_pct: Decimal = Decimal("0.005")  # 0.5%
    fat_finger_band_pct: Decimal = Decimal("0.02")  # 2% from mid price
    max_market_staleness_ns: int = 2_000_000_000  # 2.0s
    capital_allocation_ceiling: Decimal | None = None
    max_leverage_ratio: Decimal = Decimal("5.0")
    enable_stoploss_guard: bool = True
    stoploss_guard_max_losses: int = 3
    stoploss_guard_window_seconds: int = 7200
    stoploss_guard_cooldown_seconds: int = 14400
    enable_turbulence_filter: bool = True
    turbulence_warning_threshold: Decimal = Decimal("9.5")
    turbulence_critical_threshold: Decimal = Decimal("13.3")
    enable_brooks_regime_filter: bool = True
    policy_version: str = "fortress.v1.0"


@dataclass(frozen=True)
class ApprovedOrderIntent:
    """Cryptographically stamped and risk-cleared order intent passed to CERBERUS."""

    intent: OrderIntent
    evaluation_id: UUID
    evaluation_timestamp: datetime
    policy_version: str
    fortress_signature: str

    @classmethod
    def stamp(
        cls,
        intent: OrderIntent,
        evaluation_id: UUID,
        policy_version: str,
        secret: str = "fortress_kernel_key",
    ) -> ApprovedOrderIntent:
        ts = datetime.now(UTC)
        payload = (
            f"{intent.intent_id}:{intent.idempotency_key}:{evaluation_id}:"
            f"{policy_version}:{ts.isoformat()}"
        )
        sig = hashlib.sha256(f"{payload}:{secret}".encode()).hexdigest()
        return cls(
            intent=intent,
            evaluation_id=evaluation_id,
            evaluation_timestamp=ts,
            policy_version=policy_version,
            fortress_signature=sig,
        )


@dataclass(frozen=True)
class RiskEvaluationResult:
    """Outcome of FORTRESS pre-trade risk evaluation."""

    verdict: RiskDecisionVerdict
    approved_intent: ApprovedOrderIntent | None = None
    reason: RiskRejectionReason | None = None
    details: str = ""
    evaluated_at: datetime = field(default_factory=lambda: datetime.now(UTC))
