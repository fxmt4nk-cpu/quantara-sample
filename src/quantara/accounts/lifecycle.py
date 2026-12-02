"""Funded account and prop firm lifecycle management state machine (Quantara v2.1).

Tracks the exact state progression:
CHALLENGE_CREATED -> EVALUATION_PHASE_1 -> VERIFICATION_PHASE_2 -> FUNDED_ACCOUNT -> PAYOUT_ELIGIBLE -> PAYOUT_CONFIRMED
Plus terminal states: SUSPENDED, BREACHED, EXPIRED, REVOKED.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID, uuid4

from quantara.accounts.models import AccountProfile, AccountRuleProfile, AccountStatus
from quantara.market_data import _as_decimal, _ensure_utc

logger = logging.getLogger("quantara.accounts.lifecycle")

__all__ = [
    "PropLifecycleState",
    "PropLifecycleEvent",
    "FundedAccountLifecycleManager",
]


class PropLifecycleState(StrEnum):
    """Authoritative lifecycle progression states for prop evaluation accounts."""

    CHALLENGE_CREATED = "challenge_created"          # Initial state upon purchasing challenge
    EVALUATION_PHASE_1 = "evaluation_phase_1"        # Active trading in Phase 1 (typically 8%-10% target)
    VERIFICATION_PHASE_2 = "verification_phase_2"    # Active trading in Phase 2 (typically 5% target)
    FUNDED_ACCOUNT = "funded_account"                # Live funded status; earning profit split
    PAYOUT_ELIGIBLE = "payout_eligible"              # Trading cycle complete; ready for payout request
    PAYOUT_CONFIRMED = "payout_confirmed"            # Payout confirmed and distributed to operator

    # Interruption & Termination States
    SUSPENDED = "suspended"                          # Temporarily halted by internal safety buffer
    BREACHED = "breached"                            # Terminated due to contractual firm rule violation
    EXPIRED = "expired"                              # Challenge window elapsed without meeting target
    REVOKED = "revoked"                              # Inactive or revoked by firm policy


@dataclass(frozen=True)
class PropLifecycleEvent:
    """Immutable audit record of a prop account state transition (ADR-26)."""

    event_id: UUID
    account_id: UUID
    from_state: PropLifecycleState
    to_state: PropLifecycleState
    reason: str
    net_profit: Decimal
    trading_days: int
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __post_init__(self) -> None:
        object.__setattr__(self, "from_state", PropLifecycleState(self.from_state))
        object.__setattr__(self, "to_state", PropLifecycleState(self.to_state))
        object.__setattr__(self, "net_profit", _as_decimal(self.net_profit, field_name="net_profit"))
        object.__setattr__(self, "timestamp", _ensure_utc(self.timestamp, field_name="timestamp"))


class FundedAccountLifecycleManager:
    """State machine governing prop challenge evaluation and payout readiness."""

    def __init__(self, account: AccountProfile, rule_profile: AccountRuleProfile) -> None:
        if rule_profile.account_id != account.account_id:
            raise ValueError(f"Rule profile {rule_profile.profile_id} does not belong to account {account.account_id}")
        self.account = account
        self.rule_profile = rule_profile
        self.current_state = PropLifecycleState.EVALUATION_PHASE_1
        self._events: list[PropLifecycleEvent] = []

    @property
    def history(self) -> tuple[PropLifecycleEvent, ...]:
        return tuple(self._events)

    def transition(self, to_state: PropLifecycleState, reason: str, net_profit: Decimal, trading_days: int) -> PropLifecycleEvent:
        event = PropLifecycleEvent(
            event_id=uuid4(),
            account_id=self.account.account_id,
            from_state=self.current_state,
            to_state=to_state,
            reason=reason,
            net_profit=net_profit,
            trading_days=trading_days,
            timestamp=datetime.now(UTC),
        )
        old_state = self.current_state
        self.current_state = to_state
        self._events.append(event)

        # Update account operational status accordingly
        if to_state == PropLifecycleState.BREACHED:
            self.account.status = AccountStatus.BREACHED
            self.account.kill_switch_active = True
        elif to_state == PropLifecycleState.SUSPENDED:
            self.account.status = AccountStatus.PAUSED
        elif to_state in (PropLifecycleState.EVALUATION_PHASE_1, PropLifecycleState.VERIFICATION_PHASE_2, PropLifecycleState.FUNDED_ACCOUNT):
            self.account.status = AccountStatus.ACTIVE

        logger.info(
            "Account %s transitioned: %s -> %s (reason: %s, profit: %s, days: %s)",
            self.account.account_name,
            old_state,
            to_state,
            reason,
            net_profit,
            trading_days,
        )
        return event

    def evaluate_progress(
        self,
        current_equity: Decimal,
        daily_loss_amount: Decimal,
        max_drawdown_amount: Decimal,
        trading_days: int,
    ) -> PropLifecycleState:
        """Evaluate current trading metrics against contractual prop rules and safety buffers."""
        current_equity = _as_decimal(current_equity, field_name="current_equity")
        daily_loss = _as_decimal(daily_loss_amount, field_name="daily_loss_amount")
        max_dd = _as_decimal(max_drawdown_amount, field_name="max_drawdown_amount")
        net_profit = current_equity - self.rule_profile.nominal_size

        # 1. Check Hard Contractual Breach (Absolute priority)
        if daily_loss >= self.rule_profile.contractual_daily_loss_amount:
            return self.transition(
                to_state=PropLifecycleState.BREACHED,
                reason=f"Contractual daily loss breached: ${daily_loss:.2f} >= ${self.rule_profile.contractual_daily_loss_amount:.2f}",
                net_profit=net_profit,
                trading_days=trading_days,
            ).to_state

        if max_dd >= self.rule_profile.contractual_max_drawdown_amount:
            return self.transition(
                to_state=PropLifecycleState.BREACHED,
                reason=f"Contractual max drawdown breached: ${max_dd:.2f} >= ${self.rule_profile.contractual_max_drawdown_amount:.2f}",
                net_profit=net_profit,
                trading_days=trading_days,
            ).to_state

        # 2. Check Internal Safety Buffer (HALT / SUSPEND before firm breach)
        if daily_loss >= self.rule_profile.internal_daily_loss_amount:
            if self.current_state != PropLifecycleState.SUSPENDED:
                self.transition(
                    to_state=PropLifecycleState.SUSPENDED,
                    reason=f"Internal daily loss buffer reached: ${daily_loss:.2f} >= ${self.rule_profile.internal_daily_loss_amount:.2f}",
                    net_profit=net_profit,
                    trading_days=trading_days,
                )
            return self.current_state

        if max_dd >= self.rule_profile.internal_max_drawdown_amount:
            if self.current_state != PropLifecycleState.SUSPENDED:
                self.transition(
                    to_state=PropLifecycleState.SUSPENDED,
                    reason=f"Internal max drawdown buffer reached: ${max_dd:.2f} >= ${self.rule_profile.internal_max_drawdown_amount:.2f}",
                    net_profit=net_profit,
                    trading_days=trading_days,
                )
            return self.current_state

        # 3. Check Profit Target Advancement
        target = self.rule_profile.profit_target_amount
        if target is not None and net_profit >= target and trading_days >= self.rule_profile.minimum_trading_days:
            if self.current_state == PropLifecycleState.EVALUATION_PHASE_1:
                return self.transition(
                    to_state=PropLifecycleState.VERIFICATION_PHASE_2,
                    reason=f"Phase 1 target reached: ${net_profit:.2f} >= ${target:.2f} with {trading_days} trading days",
                    net_profit=net_profit,
                    trading_days=trading_days,
                ).to_state
            elif self.current_state == PropLifecycleState.VERIFICATION_PHASE_2:
                return self.transition(
                    to_state=PropLifecycleState.FUNDED_ACCOUNT,
                    reason=f"Phase 2 verification passed: ${net_profit:.2f} >= ${target:.2f} with {trading_days} trading days",
                    net_profit=net_profit,
                    trading_days=trading_days,
                ).to_state

        return self.current_state
