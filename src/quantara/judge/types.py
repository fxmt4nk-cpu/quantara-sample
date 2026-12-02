"""Judge data models, strategy FSM states, and ticket records (Phase 5, ADR-13, ADR-15)."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID

__all__ = [
    "CriticReview",
    "CriticVerdict",
    "EvidencePacket",
    "HoldoutTicket",
    "HoldoutTicketState",
    "JudgeDecision",
    "PromotedStrategyRecord",
    "StrategyState",
    "StrategyStateTransition",
]


class StrategyState(StrEnum):
    DRAFT = "DRAFT"
    CANDIDATE = "CANDIDATE"
    BACKTESTED = "BACKTESTED"
    VALIDATED = "VALIDATED"
    ROBUSTNESS_TESTED = "ROBUSTNESS_TESTED"
    OOS_VALIDATED = "OOS_VALIDATED"
    PAPER = "PAPER"
    PROMOTED = "PROMOTED"
    HOLD = "HOLD"
    REJECTED = "REJECTED"
    FAILED = "FAILED"
    SUSPENDED = "SUSPENDED"
    DEPRECATED = "DEPRECATED"


class HoldoutTicketState(StrEnum):
    ISSUED = "ISSUED"
    CONSUMED = "CONSUMED"
    REVOKED = "REVOKED"


class CriticVerdict(StrEnum):
    PASS_REVIEW = "PASS_REVIEW"
    WARN = "WARN"
    VETO = "VETO"
    HOLD = "HOLD"
    REVIEW_PENDING = "REVIEW_PENDING"


@dataclass(frozen=True, slots=True)
class CriticReview:
    """Advisory evaluation emitted by AI critic / researcher."""

    verdict: CriticVerdict
    critic_id: str
    rationale: str
    timestamp_ns: int = 0


@dataclass(frozen=True, slots=True)
class EvidencePacket:
    """Cryptographically hashed and signed evidence packet submitted for Judge evaluation."""

    strategy_id: str
    structure_hash: str
    params_hash: str
    hypothesis_lineage_id: UUID
    plan_hash: str
    current_state: StrategyState
    target_state: StrategyState
    mean_test_sharpe: Decimal
    wfo_efficiency_ratio: Decimal
    placebo_passed: bool
    canary_passed: bool
    cost_stress_passed: bool
    dataset_manifest_hash: str = ""
    partition_epoch: str = ""
    code_commit_hash: str = ""
    signer_key_id: str = ""
    signature: str = ""
    critic_review: CriticReview | None = None
    evidence_hash: str = ""
    origin: str = "production"
    target_account: str | None = None
    valid_regimes: tuple[str, ...] = ()
    per_regime_metrics: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.strategy_id:
            raise ValueError("strategy_id cannot be empty")


@dataclass(frozen=True, slots=True)
class HoldoutTicket:
    """Single-use sealed holdout ticket issued exclusively by Judge (ADR-13)."""

    ticket_id: UUID
    partition_epoch: str
    hypothesis_lineage_id: UUID
    strategy_id: str
    plan_hash: str
    ticket_secret: str
    ticket_token_hash: str
    state: HoldoutTicketState = HoldoutTicketState.ISSUED


@dataclass(frozen=True, slots=True)
class StrategyStateTransition:
    """Immutable transition record written to registry.strategy_state_transitions."""

    transition_id: UUID
    strategy_id: str
    from_state: StrategyState
    to_state: StrategyState
    policy_version: str
    evidence_packet_hash: str
    reason_code: str
    actor: str


@dataclass(frozen=True, slots=True)
class JudgeDecision:
    """Outcome of JudgePolicy evaluation on an evidence packet."""

    strategy_id: str
    from_state: StrategyState
    to_state: StrategyState
    approved: bool
    reason_code: str
    transition_record: StrategyStateTransition | None = None


@dataclass(frozen=True, slots=True)
class PromotedStrategyRecord:
    """Record of a strategy promoted to registry.promoted_strategies."""

    strategy_id: str
    structure_hash: str
    spec_json: str
    promoted_by: str
    validation_scope_json: str
    origin: str = "production"
