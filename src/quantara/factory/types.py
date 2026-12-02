"""Data contracts and schemas for Alpha Factory deterministic cycles (Phase 5, ADR-13, ADR-18).

Immutable value objects representing founder scope, cycle config, candidate cards,
jobs, leases, and end-to-end factory output traces.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from quantara.discovery.types import DiscoveryPromptManifest, HypothesisRegistration
from quantara.judge.types import StrategyState
from quantara.market_data import InstrumentSpecification, NormalizedCandle
from quantara.pipeline import PipelineExecutionResult
from quantara.strategies.spec import StrategySpec
from quantara.validation.types import SearchSpace, ValidationPlan, WFOResult

__all__ = [
    "CandidateCard",
    "FactoryCycleConfig",
    "FactoryCycleOutput",
    "JobStatus",
    "ResearchJob",
    "ResearchScopeManifest",
]


class JobStatus(StrEnum):
    """Execution status of an autonomous research job."""

    PENDING = "PENDING"
    ACQUIRED = "ACQUIRED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


@dataclass(frozen=True, slots=True)
class ResearchScopeManifest:
    """Founder-approved boundary conditions for Alpha Factory research cycles."""

    scope_id: UUID
    target_asset_classes: tuple[str, ...]
    allowed_instruments: tuple[str, ...]
    allowed_timeframes: tuple[str, ...]
    max_parameters: int
    max_search_budget: int
    min_wfo_folds: int = 5
    min_placebo_trials: int = 1000
    founder_authorized: bool = True
    scope_signature: str = ""

    def __post_init__(self) -> None:
        if not self.target_asset_classes:
            raise ValueError("target_asset_classes cannot be empty")
        if not self.allowed_instruments:
            raise ValueError("allowed_instruments cannot be empty")
        if not self.allowed_timeframes:
            raise ValueError("allowed_timeframes cannot be empty")
        if self.min_wfo_folds < 5:
            raise ValueError("min_wfo_folds must be >= 5 per Alpha Factory policy")
        if self.min_placebo_trials < 100:
            raise ValueError("min_placebo_trials must be >= 100 per Alpha Factory policy")
        if not self.founder_authorized:
            raise ValueError("ResearchScope must be explicitly founder_authorized")

    def canonical_string(self) -> str:
        parts = [
            f"scope_id={self.scope_id}",
            f"assets={','.join(sorted(self.target_asset_classes))}",
            f"instruments={','.join(sorted(self.allowed_instruments))}",
            f"timeframes={','.join(sorted(self.allowed_timeframes))}",
            f"max_params={self.max_parameters}",
            f"max_budget={self.max_search_budget}",
            f"min_folds={self.min_wfo_folds}",
            f"min_placebo={self.min_placebo_trials}",
            f"auth={str(self.founder_authorized).lower()}",
        ]
        return "|".join(parts)


@dataclass(frozen=True, slots=True)
class FactoryCycleConfig:
    """Configuration and cryptographic parameters for a deterministic Alpha Factory cycle."""

    cycle_id: UUID
    seed: int
    partition_epoch: str
    code_commit_hash: str
    dataset_manifest_hash: str
    research_signing_key: bytes
    judge_enclave_key: bytes
    research_key_id: str = "research_worker_primary_2026"
    judge_key_id: str = "judge_kms_primary_2026"
    allow_test_shortfall: bool = False
    min_cross_instruments: int = 2
    allow_missing_portfolio_check: bool = False
    requested_theme: str | None = None
    executed_theme: str | None = None
    archetype: str | None = None
    run_id: str | None = None
    pooled_oos_enabled: bool = False
    cross_instrument_pooled_enabled: bool = False

    def __post_init__(self) -> None:
        if not self.code_commit_hash:
            raise ValueError("code_commit_hash cannot be empty")
        if not self.dataset_manifest_hash:
            raise ValueError("dataset_manifest_hash cannot be empty")
        if not self.research_signing_key:
            raise ValueError("research_signing_key cannot be empty")
        if not self.judge_enclave_key:
            raise ValueError("judge_enclave_key cannot be empty")


@dataclass(frozen=True, slots=True)
class CandidateCard:
    """Immutable candidate record surfaced for Founder Human-In-The-Loop review.

    Invariants:
    1. Alpha Factory stops at OOS_VALIDATED.
    2. is_enrolled_in_paper and is_enrolled_in_live MUST be False.
    3. Enrollment into paper trading strictly requires explicit founder command /enroll.
    """

    strategy_id: str
    strategy_key: str
    hypothesis_id: UUID
    hypothesis_lineage_id: UUID
    structure_hash: str
    params_hash: str
    wfo_folds: int
    mean_test_sharpe: Decimal
    wfo_efficiency_ratio: Decimal
    holdout_trades: int
    holdout_sharpe: Decimal
    holdout_return_pct: Decimal
    holdout_expectancy: Decimal
    holdout_proof_signature: str
    final_state: StrategyState
    wfo_test_trades: int = 0
    wfo_win_rate: Decimal = Decimal("0")
    wfo_expectancy: Decimal = Decimal("0")
    wfo_worst_drawdown_pct: Decimal = Decimal("0")
    cross_instrument_sharpes: tuple[tuple[str, Decimal], ...] = ()
    portfolio_correlation: Decimal | None = None
    is_enrolled_in_paper: bool = False
    is_enrolled_in_live: bool = False
    enrollment_action_required: str = "Founder HITL approval required via /enroll <strategy_id>"
    deflated_sharpe: Decimal | None = None
    sharpe_confidence_lower: Decimal | None = None
    cost_stress_expectancy_1_5x: Decimal | None = None
    cost_stress_expectancy_2_0x: Decimal | None = None
    valid_regimes: tuple[str, ...] = ()
    per_regime_sharpe: dict[str, Decimal] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.is_enrolled_in_paper or self.is_enrolled_in_live:
            raise ValueError(
                "Alpha Factory violation: CandidateCard cannot be automatically enrolled "
                "in paper or live trading without explicit Founder authorization."
            )


@dataclass(frozen=True, slots=True)
class FactoryCycleOutput:
    """Full deterministic trace of an end-to-end Alpha Factory execution cycle."""

    cycle_id: UUID
    scope: ResearchScopeManifest
    hypothesis: HypothesisRegistration
    prompt_manifest: DiscoveryPromptManifest
    compiled_spec: StrategySpec
    validation_plan: ValidationPlan
    pipeline_result: PipelineExecutionResult
    candidate_card: CandidateCard
    cycle_fingerprint: str
    cross_instrument_wfo: tuple[tuple[str, WFOResult], ...] = ()


@dataclass
class ResearchJob:
    """Durable unit of work executed by an unattended Alpha Factory research worker."""

    job_id: UUID
    idempotency_key: str
    scope: ResearchScopeManifest
    hypothesis: HypothesisRegistration
    config: FactoryCycleConfig
    instrument: InstrumentSpecification
    train_and_val_candles: Sequence[NormalizedCandle]
    sealed_holdout_candles: Sequence[NormalizedCandle]
    search_space: SearchSpace | None = None
    status: JobStatus = JobStatus.PENDING
    worker_id: str | None = None
    lease_token: UUID | None = None
    lease_expires_at: datetime | None = None
    heartbeat_at: datetime | None = None
    retry_count: int = 0
    max_retries: int = 3
    error_message: str | None = None
    result: FactoryCycleOutput | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    completed_at: datetime | None = None
