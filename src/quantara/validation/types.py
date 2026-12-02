"""Validation partitioning, search space multiplicity, and purged walk-forward models (ADR-13)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID

__all__ = [
    "CandidateEvaluation",
    "FoldPartition",
    "LineageLedger",
    "LineageRunRecord",
    "ParameterRange",
    "PartitionType",
    "SearchSpace",
    "ValidationPlan",
    "WFOResult",
]


class PartitionType(StrEnum):
    DEVELOPMENT = "development"
    PURGED_WFO = "purged_wfo"
    SEALED_HOLDOUT = "sealed_holdout"


@dataclass(frozen=True, slots=True)
class FoldPartition:
    """A single purged walk-forward fold with train and test intervals and embargo."""

    fold_index: int
    train_start_ns: int
    train_end_ns: int
    purge_start_ns: int  # Purge zone between train and test
    purge_end_ns: int
    test_start_ns: int
    test_end_ns: int
    embargo_start_ns: int  # Embargo zone after test
    embargo_end_ns: int

    def __post_init__(self) -> None:
        if self.fold_index < 0:
            raise ValueError("fold_index cannot be negative")
        if self.train_start_ns >= self.train_end_ns:
            raise ValueError("train_start_ns must be strictly before train_end_ns")
        if self.train_end_ns > self.purge_start_ns:
            raise ValueError("train_end_ns cannot be after purge_start_ns")
        if self.purge_start_ns > self.purge_end_ns:
            raise ValueError("purge_start_ns cannot be after purge_end_ns")
        if self.purge_end_ns > self.test_start_ns:
            raise ValueError("purge_end_ns cannot be after test_start_ns")
        if self.test_start_ns >= self.test_end_ns:
            raise ValueError("test_start_ns must be strictly before test_end_ns")
        if self.test_end_ns > self.embargo_start_ns:
            raise ValueError("test_end_ns cannot be after embargo_start_ns")
        if self.embargo_start_ns > self.embargo_end_ns:
            raise ValueError("embargo_start_ns cannot be after embargo_end_ns")


@dataclass(frozen=True, slots=True)
class ParameterRange:
    """Discrete range of candidate parameter values in a search plan."""

    name: str
    values: tuple[str | int | float | Decimal, ...]

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("ParameterRange name cannot be empty")
        if not self.values:
            raise ValueError(f"ParameterRange '{self.name}' must have at least one value")

    @property
    def cardinality(self) -> int:
        return len(self.values)


@dataclass(frozen=True, slots=True)
class SearchSpace:
    """Grid or collection of parameter ranges defining a search space."""

    parameters: tuple[ParameterRange, ...] = ()

    @property
    def cardinality(self) -> int:
        if not self.parameters:
            return 1
        prod = 1
        for param in self.parameters:
            prod *= param.cardinality
        return prod

    def generate_candidates(self) -> tuple[dict[str, Any], ...]:
        """Generate grid of all parameter combinations in the search space."""
        import itertools

        if not self.parameters:
            return ({},)
        names = [p.name for p in self.parameters]
        value_lists = [p.values for p in self.parameters]
        candidates = []
        for combination in itertools.product(*value_lists):
            candidates.append(dict(zip(names, combination, strict=False)))
        return tuple(candidates)


@dataclass(frozen=True, slots=True)
class ValidationPlan:
    """Pre-registered validation search plan bound to a hypothesis lineage (ADR-13)."""

    plan_id: UUID
    hypothesis_lineage_id: UUID
    hypothesis_id: UUID
    search_space: SearchSpace
    num_folds: int = 5
    purge_pct: Decimal = Decimal("0.01")  # 1% purge
    embargo_pct: Decimal = Decimal("0.01")  # 1% embargo
    created_at_ns: int = 0

    def __post_init__(self) -> None:
        if self.num_folds < 2:
            raise ValueError("num_folds must be at least 2")
        if self.purge_pct < Decimal("0") or self.purge_pct >= Decimal("1"):
            raise ValueError("purge_pct must be in [0, 1)")
        if self.embargo_pct < Decimal("0") or self.embargo_pct >= Decimal("1"):
            raise ValueError("embargo_pct must be in [0, 1)")

    @property
    def plan_cardinality(self) -> int:
        return self.search_space.cardinality


@dataclass(frozen=True, slots=True)
class LineageRunRecord:
    """Single evaluation run registered against a hypothesis lineage."""

    run_id: UUID
    hypothesis_lineage_id: UUID
    strategy_id: str
    plan_id: UUID | None
    completed_at_ns: int
    is_success: bool
    sharpe_ratio: Decimal | None = None


@dataclass(frozen=True, slots=True)
class LineageLedger:
    """Multiplicity tracking ledger for a specific hypothesis lineage (ADR-13)."""

    hypothesis_lineage_id: UUID
    registered_plans: tuple[ValidationPlan, ...] = ()
    run_records: tuple[LineageRunRecord, ...] = ()

    @property
    def n_space_lineage(self) -> int:
        """Cumulative search-space cardinality across all plans in lineage."""
        if not self.registered_plans:
            return 0
        return sum(plan.plan_cardinality for plan in self.registered_plans)

    @property
    def n_ledger_runs(self) -> int:
        """Total trial runs recorded (including failures and incomplete trials)."""
        return len(self.run_records)

    def effective_trials(
        self,
        ad_hoc_penalty: bool = False,
        cross_correlation: Decimal = Decimal("0"),
    ) -> int:
        """Compute N_eff according to Bailey & López de Prado / ADR-13.

        N_eff = max(N_ledger_runs, N_space_lineage, 50)
        If ad-hoc candidate without plan, minimum penalty is 1000.
        If cross-correlation rho > 0: N_eff,corr = N_eff * (1 - rho) + rho
        """
        if ad_hoc_penalty:
            base_n = max(self.n_ledger_runs, self.n_space_lineage, 1000)
        else:
            base_n = max(self.n_ledger_runs, self.n_space_lineage, 50)

        if cross_correlation > Decimal("0"):
            rho = min(cross_correlation, Decimal("1"))
            corr_n = Decimal(base_n) * (Decimal("1") - rho) + rho
            return max(1, int(corr_n.to_integral_value()))
        return base_n


@dataclass(frozen=True, slots=True)
class CandidateEvaluation:
    """Performance evaluation of a candidate in a specific fold."""

    fold_index: int
    train_return_pct: Decimal
    train_sharpe: Decimal
    test_return_pct: Decimal
    test_sharpe: Decimal
    test_max_drawdown_pct: Decimal
    test_trades: int
    selected_parameters: Mapping[str, Any] = field(default_factory=dict)
    test_wins: int = 0
    test_losses: int = 0
    test_expectancy: Decimal = Decimal("0")
    test_kelly_fraction: Decimal = Decimal("0")
    test_geometric_growth_pct: Decimal = Decimal("0")
    test_sqn: Decimal = Decimal("0")


@dataclass(frozen=True, slots=True)
class WFOResult:
    """Aggregated result of Purged Walk-Forward Optimization across folds."""

    strategy_id: str
    hypothesis_lineage_id: UUID
    num_folds: int
    fold_evaluations: tuple[CandidateEvaluation, ...]
    mean_test_sharpe: Decimal
    mean_test_return_pct: Decimal
    wfo_efficiency_ratio: Decimal  # test_sharpe / train_sharpe (generalization ratio)
    passes_walk_forward: bool
    candidate_matrix: tuple[tuple[Decimal, ...], ...] = ()
    test_period_returns: tuple[tuple[int, Decimal], ...] = ()
    winning_parameters: dict[str, Any] = field(default_factory=dict)  # Training-selected optimized params
    mean_test_kelly: Decimal = Decimal("0")
    mean_geometric_growth_pct: Decimal = Decimal("0")
    mean_test_sqn: Decimal = Decimal("0")
    sqn_rating: str = "POOR"
    per_regime_sharpe: dict[str, Decimal] = field(default_factory=dict)
    per_regime_trades: dict[str, int] = field(default_factory=dict)
    valid_regimes: tuple[str, ...] = ()
    pooled_oos_used: bool = False
    pooled_oos_sharpe: Decimal = Decimal("0")
    pooled_oos_ci_lower: Decimal = Decimal("0")
    pooled_oos_efficiency_ratio: Decimal = Decimal("0")
    fold_mean_test_sharpe: Decimal | None = None
    underpowered_fold_count: int = 0

    @property
    def total_test_trades(self) -> int:
        return sum(fold.test_trades for fold in self.fold_evaluations)

    @property
    def total_test_wins(self) -> int:
        return sum(fold.test_wins for fold in self.fold_evaluations)

    @property
    def test_win_rate(self) -> Decimal:
        return (
            Decimal(self.total_test_wins) / Decimal(self.total_test_trades)
            if self.total_test_trades
            else Decimal("0")
        )

    @property
    def test_expectancy(self) -> Decimal:
        total_trades = self.total_test_trades
        if not total_trades:
            return Decimal("0")
        return sum(
            (fold.test_expectancy * Decimal(fold.test_trades) for fold in self.fold_evaluations),
            Decimal("0"),
        ) / Decimal(total_trades)

    @property
    def worst_test_drawdown_pct(self) -> Decimal:
        return max(
            (fold.test_max_drawdown_pct for fold in self.fold_evaluations),
            default=Decimal("0"),
        )
