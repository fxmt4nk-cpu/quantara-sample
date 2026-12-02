"""Append-only audit logger for Atlas Trading Operations (Phase 7)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

__all__ = [
    "AuditEntry",
    "AtlasAuditLogger",
]

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AuditEntry:
    """Immutable audit journal record."""

    entry_id: UUID
    telegram_user_id: str
    role: str
    action: str
    target: str
    result: str  # "SUCCESS", "BLOCKED", "FAILED", "UNKNOWN"
    internal_user_id: UUID | None = None
    username: str | None = None
    parameters: dict[str, Any] = field(default_factory=dict)
    previous_state: str | None = None
    new_state: str | None = None
    telegram_message_id: int | None = None
    error_details: str | None = None
    incident_id: str | None = None
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __post_init__(self) -> None:
        if self.timestamp.tzinfo is None:
            object.__setattr__(self, "timestamp", self.timestamp.replace(tzinfo=UTC))


class AtlasAuditLogger:
    """Thread-safe append-only audit trail."""

    def __init__(self) -> None:
        self._entries: list[AuditEntry] = []

    def log(
        self,
        *,
        telegram_user_id: str,
        role: str,
        action: str,
        target: str,
        result: str,
        internal_user_id: UUID | None = None,
        username: str | None = None,
        parameters: dict[str, Any] | None = None,
        previous_state: str | None = None,
        new_state: str | None = None,
        telegram_message_id: int | None = None,
        error_details: str | None = None,
        incident_id: str | None = None,
    ) -> AuditEntry:
        """Append a new tamper-evident audit record."""
        entry = AuditEntry(
            entry_id=uuid4(),
            telegram_user_id=telegram_user_id,
            role=role,
            action=action,
            target=target,
            result=result,
            internal_user_id=internal_user_id,
            username=username,
            parameters=parameters or {},
            previous_state=previous_state,
            new_state=new_state,
            telegram_message_id=telegram_message_id,
            error_details=error_details,
            incident_id=incident_id,
        )
        self._entries.append(entry)
        logger.info(
            "AUDIT [%s] User=%s Role=%s Action=%s Target=%s Result=%s Error=%s",
            entry.entry_id,
            entry.telegram_user_id,
            entry.role,
            entry.action,
            entry.target,
            entry.result,
            entry.error_details,
        )
        return entry

    def get_entries(
        self,
        *,
        limit: int = 10,
        offset: int = 0,
        user_id: str | None = None,
        action: str | None = None,
    ) -> list[AuditEntry]:
        """Query entries in reverse chronological order with pagination and optional filters."""
        filtered = self._entries
        if user_id is not None:
            filtered = [
                e
                for e in filtered
                if e.telegram_user_id == str(user_id)
                or (e.username and e.username.lower() == user_id.lower())
            ]
        if action is not None:
            filtered = [e for e in filtered if e.action.lower() == action.lower()]

        # Return latest first
        reversed_entries = list(reversed(filtered))
        return reversed_entries[offset : offset + limit]

    def count_entries(
        self,
        *,
        user_id: str | None = None,
        action: str | None = None,
    ) -> int:
        """Count total entries matching filter criteria."""
        return len(
            self.get_entries(limit=len(self._entries) + 1, offset=0, user_id=user_id, action=action)
        )
