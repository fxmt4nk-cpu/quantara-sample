"""Strategy Lifecycle Management and State Machine (Quantara v2.1).

Governs the canonical strategy promotion and operational lifecycle:
DISCOVERED -> VALIDATED -> PAPER -> LIVE -> SUSPENDED -> RETIRED
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID, uuid4

from quantara.market_data import _as_decimal, _ensure_utc

logger = logging.getLogger("quantara.strategies.lifecycle")

__all__ = [
    "StrategyLifecycleState",
    "StrategyLifecycleEvent",
    "StrategySuspensionReason",
    "StrategyLifecycleManager",
]


class StrategyLifecycleState(StrEnum):
    """Authoritative states of a quantitative strategy within Quantara."""

    DISCOVERED = "discovered"    # Synthesized by Alpha Factory / Crawler; AST verified
    VALIDATED = "validated"      # Cleared all 5 gates (WFO, Monte Carlo, Holdouts)
    PAPER = "paper"              # Enrolled in forward paper trading soak ($100k account)
    LIVE = "live"                # Promoted to funded or live capital execution
    SUSPENDED = "suspended"      # Temporarily blocked from new orders (drift or drawdown)
    RETIRED = "retired"          # Permanently retired due to alpha decay or regime invalidation


class StrategySuspensionReason(StrEnum):
    """Objective failure triggers for automatic strategy suspension."""

    ROLLING_EXPECTANCY_DEGRADATION = "rolling_expectancy_degradation"
    MAX_ALLOCATED_DRAWDOWN_EXCEEDED = "max_allocated_drawdown_exceeded"
    EXECUTION_SLIPPAGE_ANOMALY = "execution_slippage_anomaly"
    REGIME_MISMATCH = "regime_mismatch"
    CONSECUTIVE_STOP_LOSSES = "consecutive_stop_losses"
    DATA_QUALITY_UNCERTAIN = "data_quality_uncertain"
    MANUAL_OPERATOR_OVERRIDE = "manual_operator_override"


@dataclass(frozen=True)
class StrategyLifecycleEvent:
    """Append-only audit record of strategy state transition (ADR-26)."""

    event_id: UUID
    strategy_id: str
    from_state: StrategyLifecycleState
    to_state: StrategyLifecycleState
    reason: str
    metrics_snapshot: dict[str, str]
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __post_init__(self) -> None:
        object.__setattr__(self, "from_state", StrategyLifecycleState(self.from_state))
        object.__setattr__(self, "to_state", StrategyLifecycleState(self.to_state))
        object.__setattr__(self, "timestamp", _ensure_utc(self.timestamp, field_name="timestamp"))


class StrategyLifecycleManager:
    """Manages strategy transitions and automated suspension guards."""

    def __init__(self, strategy_id: str, initial_state: StrategyLifecycleState = StrategyLifecycleState.PAPER) -> None:
        self.strategy_id = strategy_id
        self.current_state = initial_state
        self._events: list[StrategyLifecycleEvent] = []

    def transition(
        self,
        to_state: StrategyLifecycleState,
        reason: str,
        metrics: dict[str, str] | None = None,
    ) -> StrategyLifecycleEvent:
        event = StrategyLifecycleEvent(
            event_id=uuid4(),
            strategy_id=self.strategy_id,
            from_state=self.current_state,
            to_state=to_state,
            reason=reason,
            metrics_snapshot=metrics or {},
            timestamp=datetime.now(UTC),
        )
        old_state = self.current_state
        self.current_state = to_state
        self._events.append(event)
        logger.info(
            "Strategy %s transitioned: %s -> %s (reason: %s)",
            self.strategy_id,
            old_state,
            to_state,
            reason,
        )
        return event

    def evaluate_live_health(
        self,
        rolling_expectancy_pips: Decimal,
        realized_drawdown_pct: Decimal,
        max_allowed_drawdown_pct: Decimal = Decimal("0.05"),
        min_expectancy_pips: Decimal = Decimal("5.0"),
    ) -> StrategyLifecycleState:
        """Evaluate running strategy against suspension thresholds."""
        exp = _as_decimal(rolling_expectancy_pips, field_name="rolling_expectancy")
        dd = _as_decimal(realized_drawdown_pct, field_name="realized_drawdown")

        # 1. Check Drawdown Breach
        if dd >= max_allowed_drawdown_pct:
            if self.current_state == StrategyLifecycleState.LIVE:
                self.transition(
                    to_state=StrategyLifecycleState.SUSPENDED,
                    reason=f"Drawdown {dd:.2%} breached allocation threshold {max_allowed_drawdown_pct:.2%}",
                    metrics={"drawdown": str(dd), "expectancy": str(exp)},
                )
            return self.current_state

        # 2. Check Expectancy Decay
        if exp < min_expectancy_pips:
            if self.current_state == StrategyLifecycleState.LIVE:
                self.transition(
                    to_state=StrategyLifecycleState.SUSPENDED,
                    reason=f"Rolling expectancy {exp:.2f} pips degraded below minimum {min_expectancy_pips:.2f} pips",
                    metrics={"drawdown": str(dd), "expectancy": str(exp)},
                )
            return self.current_state

        return self.current_state
