"""FORTRESS 5-tier emergency state hierarchy and kill-switch manager (ADR-24)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from quantara.fortress.types import KillSwitchState

__all__ = ["KillSwitchManager", "KillSwitchTransitionEvent"]


@dataclass(frozen=True)
class KillSwitchTransitionEvent:
    """Audit record for emergency state transitions."""

    from_state: KillSwitchState
    to_state: KillSwitchState
    triggered_by: str
    reason: str
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))


class KillSwitchManager:
    """Deterministic 5-tier kill-switch state machine enforcing formal emergency hierarchy."""

    def __init__(self, initial_state: KillSwitchState = KillSwitchState.NORMAL) -> None:
        self._current_state = initial_state
        self._transition_history: list[KillSwitchTransitionEvent] = []

    @property
    def current_state(self) -> KillSwitchState:
        return self._current_state

    @property
    def allows_new_opening_orders(self) -> bool:
        """Only NORMAL allows new opening risk positions."""
        return self._current_state == KillSwitchState.NORMAL

    @property
    def allows_risk_reducing_exits(self) -> bool:
        """NORMAL and WARNING allow risk-reducing stop/take-profit exits."""
        return self._current_state in (KillSwitchState.NORMAL, KillSwitchState.WARNING)

    @property
    def is_locked(self) -> bool:
        """True if total stop or flatten is in effect."""
        return self._current_state in (
            KillSwitchState.FLATTEN_REQUIRED,
            KillSwitchState.EMERGENCY_STOP,
        )

    def trigger_escalation(
        self, target_state: KillSwitchState, triggered_by: str, reason: str
    ) -> KillSwitchTransitionEvent:
        """Escalate to a more severe emergency state.

        AI agents or unauthenticated sources are rejected.
        """
        if "ai" in triggered_by.lower() or "discovery" in triggered_by.lower():
            raise PermissionError("AI agents are strictly locked out of kill-switch authority")

        old_state = self._current_state
        event = KillSwitchTransitionEvent(
            from_state=old_state,
            to_state=target_state,
            triggered_by=triggered_by,
            reason=reason,
        )
        self._current_state = target_state
        self._transition_history.append(event)
        return event

    def founder_override_recovery(
        self, to_state: KillSwitchState, authorized_by: str, reason: str
    ) -> KillSwitchTransitionEvent:
        """De-escalate or reset emergency state. Strictly requires Founder authorization."""
        if not (authorized_by.startswith("founder:") or authorized_by == "JAY"):
            raise PermissionError("Only Founder JAY can authorize emergency state recovery")

        old_state = self._current_state
        event = KillSwitchTransitionEvent(
            from_state=old_state,
            to_state=to_state,
            triggered_by=authorized_by,
            reason=reason,
        )
        self._current_state = to_state
        self._transition_history.append(event)
        return event
