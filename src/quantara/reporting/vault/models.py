"""Typed frozen dataclasses for the Quantara Obsidian Vault Exporter."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal


@dataclass(frozen=True)
class TradeRow:
    """Represents an execution fill record."""

    filled_at: datetime
    execution_kind: str | None
    realized_pnl: Decimal
    data_mode: str
    evidence_grade: str | None = None


@dataclass(frozen=True)
class FunnelEventRow:
    """Represents an Alpha Factory funnel stage event."""

    recorded_at: datetime
    cycle_id: str
    strategy_id: str
    theme: str
    instrument: str
    timeframe: str
    stage: str
    status: str
    rejection_reason: str | None


@dataclass(frozen=True)
class OptionBStats:
    """Statistical metrics for Option B forward soak graduation."""

    n_live: int
    sharpe_ci_lower: float | None
    kelly: float | None
    sqn: float | None
    max_dd_pct: float | None
    gates_passed: bool | None  # None = not computable


@dataclass(frozen=True)
class StrategyRecord:
    """Complete aggregated strategy state record."""

    strategy_id: str
    origin: str
    account_name: str
    active: bool
    enrolled_at: datetime
    live_trades: int
    replay_trades: int
    unknown_trades: int
    live_realized_pnl: Decimal | None
    last_live_trade_at: datetime | None
    option_b: OptionBStats | None
    recent_live_trades: tuple[TradeRow, ...]
    funnel: tuple[FunnelEventRow, ...]


@dataclass(frozen=True)
class GateResult:
    """Readiness gate evaluation result."""

    gate_id: str
    passed: bool
    description: str
    detail: str


@dataclass(frozen=True)
class NeedsItem:
    """Actionable 'Needs Founder' decision item."""

    title: str
    detail: str
    source: str
