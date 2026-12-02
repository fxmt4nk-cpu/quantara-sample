"""Sealed holdout ticket issuer and cryptographic reader (Phase 5, ADR-13, ADR-15).

Invariants:
1. Tickets issued ONLY when strategy is in ROBUSTNESS_TESTED and critic approved.
2. Single ticket per (partition_epoch, hypothesis_lineage_id).
3. Secret token hashed: ticket_token_hash = sha256(ticket_secret).
4. Reader verifies ticket and immediately consumes it. Once consumed, the epoch is burned.
"""

from __future__ import annotations

import hashlib
import secrets
from uuid import UUID, uuid4

from quantara.judge.types import HoldoutTicket, HoldoutTicketState, StrategyState

__all__ = ["HoldoutReader", "HoldoutTicketIssuer", "HoldoutTicketValidationError"]


class HoldoutTicketValidationError(Exception):
    """Raised when holdout ticket verification fails or ticket is reused."""


MAX_HOLDOUT_LOOKS_PER_EPOCH: int = 50


class HoldoutTicketIssuer:
    """Manages holdout ticket issuance and state (running as quantara_judge)."""

    def __init__(self) -> None:
        self._issued_tickets: dict[tuple[str, UUID], HoldoutTicket] = {}
        self._epoch_look_counts: dict[str, int] = {}
        self._retired_epochs: set[str] = set()

    def get_epoch_looks(self, partition_epoch: str) -> int:
        """Return the number of holdout look evaluations consumed for an epoch."""
        return self._epoch_look_counts.get(partition_epoch, 0)

    def is_epoch_retired(self, partition_epoch: str) -> bool:
        """Return True if partition epoch has exceeded holdout evaluation budget (50 looks)."""
        return (
            partition_epoch in self._retired_epochs
            or self.get_epoch_looks(partition_epoch) >= MAX_HOLDOUT_LOOKS_PER_EPOCH
        )

    def issue_ticket(
        self,
        partition_epoch: str,
        hypothesis_lineage_id: UUID,
        strategy_id: str,
        plan_hash: str,
        strategy_state: StrategyState,
        critic_vetoed: bool = False,
    ) -> HoldoutTicket:
        """Issue single-use holdout ticket for (partition_epoch, hypothesis_lineage_id)."""
        # 0. Check partition epoch holdout budget
        if self.is_epoch_retired(partition_epoch):
            self._retired_epochs.add(partition_epoch)
            raise HoldoutTicketValidationError(
                f"Partition epoch '{partition_epoch}' has reached or exceeded the maximum "
                f"holdout budget ({MAX_HOLDOUT_LOOKS_PER_EPOCH} looks) and is retired per ADR-24."
            )

        key = (partition_epoch, hypothesis_lineage_id)

        # 1. Check if ticket already issued or consumed for this lineage and epoch
        if key in self._issued_tickets:
            existing = self._issued_tickets[key]
            raise HoldoutTicketValidationError(
                f"Holdout ticket already exists for lineage {hypothesis_lineage_id} "
                f"and epoch '{partition_epoch}' (state: {existing.state.value}). Epoch is burned."
            )

        # 2. Check strategy state: must be ROBUSTNESS_TESTED
        if strategy_state != StrategyState.ROBUSTNESS_TESTED:
            raise HoldoutTicketValidationError(
                f"Cannot issue holdout ticket: strategy must be in "
                f"ROBUSTNESS_TESTED, got {strategy_state.value}"
            )

        # 3. Check critic review
        if critic_vetoed:
            raise HoldoutTicketValidationError("Cannot issue holdout ticket: AI Critic issued VETO")

        # 4. Generate cryptographically secure ticket secret and token hash
        secret = secrets.token_hex(32)
        token_hash = hashlib.sha256(secret.encode("utf-8")).hexdigest()

        ticket = HoldoutTicket(
            ticket_id=uuid4(),
            partition_epoch=partition_epoch,
            hypothesis_lineage_id=hypothesis_lineage_id,
            strategy_id=strategy_id,
            plan_hash=plan_hash,
            ticket_secret=secret,
            ticket_token_hash=token_hash,
            state=HoldoutTicketState.ISSUED,
        )
        self._issued_tickets[key] = ticket
        return ticket

    def get_ticket(self, partition_epoch: str, hypothesis_lineage_id: UUID) -> HoldoutTicket | None:
        return self._issued_tickets.get((partition_epoch, hypothesis_lineage_id))

    def consume_ticket(self, partition_epoch: str, hypothesis_lineage_id: UUID) -> None:
        key = (partition_epoch, hypothesis_lineage_id)
        if key not in self._issued_tickets:
            raise HoldoutTicketValidationError("Ticket does not exist")
        ticket = self._issued_tickets[key]
        if ticket.state != HoldoutTicketState.ISSUED:
            raise HoldoutTicketValidationError(f"Ticket already {ticket.state.value}")

        consumed = HoldoutTicket(
            ticket_id=ticket.ticket_id,
            partition_epoch=ticket.partition_epoch,
            hypothesis_lineage_id=ticket.hypothesis_lineage_id,
            strategy_id=ticket.strategy_id,
            plan_hash=ticket.plan_hash,
            ticket_secret="",  # cleared upon consumption
            ticket_token_hash=ticket.ticket_token_hash,
            state=HoldoutTicketState.CONSUMED,
        )
        self._issued_tickets[key] = consumed

        # Increment epoch look budget counter
        new_count = self._epoch_look_counts.get(partition_epoch, 0) + 1
        self._epoch_look_counts[partition_epoch] = new_count
        if new_count >= MAX_HOLDOUT_LOOKS_PER_EPOCH:
            self._retired_epochs.add(partition_epoch)


class HoldoutReader:
    """Reader for sealed holdout data, requiring a valid single-use ticket."""

    def __init__(self, issuer: HoldoutTicketIssuer) -> None:
        self.issuer = issuer

    def unlock_and_consume(
        self,
        ticket: HoldoutTicket,
        provided_secret: str,
    ) -> bool:
        """Validate ticket secret, verify against token hash, and consume ticket."""
        computed_hash = hashlib.sha256(provided_secret.encode("utf-8")).hexdigest()
        if computed_hash != ticket.ticket_token_hash:
            raise HoldoutTicketValidationError("Invalid ticket secret: hash mismatch")

        current = self.issuer.get_ticket(ticket.partition_epoch, ticket.hypothesis_lineage_id)
        if current is None or current.state != HoldoutTicketState.ISSUED:
            cur_st = current.state.value if current else "None"
            msg = f"Ticket is not valid for use (current state: {cur_st})"
            raise HoldoutTicketValidationError(msg)

        self.issuer.consume_ticket(ticket.partition_epoch, ticket.hypothesis_lineage_id)
        return True
