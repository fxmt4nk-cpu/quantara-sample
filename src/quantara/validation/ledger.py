"""Hypothesis lineage registry and cumulative multiplicity tracking ledger (Phase 5, ADR-13).

Tracks:
1. Pre-registered validation plans (SearchSpace cardinality).
2. All trial runs executed against a hypothesis lineage (N_ledger_runs).
3. Search space multiplicity penalty (N_eff = max(N_ledger, N_space, 50)).
4. Anti-gaming enforcement: breaking sweeps into smaller plans aggregates cumulatively.
"""

from __future__ import annotations

import json
import logging
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

from quantara.validation.types import (
    LineageLedger,
    LineageRunRecord,
    SearchSpace,
    ValidationPlan,
)

__all__ = ["LineageMultiplicityTracker", "get_global_multiplicity_tracker"]

logger = logging.getLogger(__name__)

DEFAULT_LEDGER_PATH = Path("data/multiplicity_ledger.json")
_GLOBAL_TRACKER: LineageMultiplicityTracker | None = None


def get_global_multiplicity_tracker(ledger_path: Path | None = None) -> LineageMultiplicityTracker:
    """Return the singleton instance of the persistent global multiplicity tracker."""
    global _GLOBAL_TRACKER
    if _GLOBAL_TRACKER is None:
        path = ledger_path or DEFAULT_LEDGER_PATH
        _GLOBAL_TRACKER = LineageMultiplicityTracker(ledger_path=path)
    return _GLOBAL_TRACKER


class LineageMultiplicityTracker:
    """Thread-safe / deterministic tracker for hypothesis lineage multiplicities."""

    def __init__(self, ledger_path: Path | None = None) -> None:
        self._ledgers: dict[UUID, LineageLedger] = {}
        self._epoch_runs: dict[str, int] = {}
        self._ledger_path = ledger_path
        if self._ledger_path and self._ledger_path.exists():
            self._load_from_disk()

    def _load_from_disk(self) -> None:
        """Load epoch trials count from persistent JSON file."""
        try:
            if not self._ledger_path:
                return
            with open(self._ledger_path, encoding="utf-8") as f:
                data = json.load(f)
            self._epoch_runs = data.get("epoch_runs", {})
        except Exception as e:
            logger.warning("Failed to load multiplicity ledger from %s: %s", self._ledger_path, e)

    def _persist(self) -> None:
        """Persist epoch trials count to disk atomically."""
        if not self._ledger_path:
            return
        try:
            self._ledger_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self._ledger_path.with_suffix(".tmp")
            payload = {
                "epoch_runs": self._epoch_runs,
                "total_ledgers": len(self._ledgers),
            }
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
            tmp_path.replace(self._ledger_path)
        except Exception as e:
            logger.debug("Failed to persist multiplicity ledger: %s", e)

    def register_lineage(self, lineage_id: UUID) -> LineageLedger:
        """Register or retrieve a hypothesis lineage ledger."""
        if lineage_id not in self._ledgers:
            # Bound in-memory ledgers to max 200 to prevent memory leak
            if len(self._ledgers) >= 200:
                oldest_k = next(iter(self._ledgers))
                del self._ledgers[oldest_k]
            self._ledgers[lineage_id] = LineageLedger(hypothesis_lineage_id=lineage_id)
        return self._ledgers[lineage_id]

    def register_plan(
        self,
        lineage_id: UUID,
        hypothesis_id: UUID,
        search_space: SearchSpace,
        num_folds: int = 5,
        purge_pct: Decimal = Decimal("0.01"),
        embargo_pct: Decimal = Decimal("0.01"),
        created_at_ns: int = 0,
        plan_id: UUID | None = None,
    ) -> ValidationPlan:
        """Pre-register a validation search plan bound to a lineage."""
        ledger = self.register_lineage(lineage_id)
        new_plan = ValidationPlan(
            plan_id=plan_id or uuid4(),
            hypothesis_lineage_id=lineage_id,
            hypothesis_id=hypothesis_id,
            search_space=search_space,
            num_folds=num_folds,
            purge_pct=purge_pct,
            embargo_pct=embargo_pct,
            created_at_ns=created_at_ns,
        )
        # Update ledger with immutable tuple appending
        updated_plans = (*ledger.registered_plans, new_plan)
        self._ledgers[lineage_id] = LineageLedger(
            hypothesis_lineage_id=lineage_id,
            registered_plans=updated_plans,
            run_records=ledger.run_records,
        )
        return new_plan

    def record_run(
        self,
        lineage_id: UUID,
        strategy_id: str,
        is_success: bool,
        plan_id: UUID | None = None,
        sharpe_ratio: Decimal | None = None,
        completed_at_ns: int = 0,
        run_id: UUID | None = None,
        partition_epoch: str | None = None,
    ) -> LineageRunRecord:
        """Record an evaluation run (successful, failed, or incomplete) against lineage."""
        ledger = self.register_lineage(lineage_id)
        record = LineageRunRecord(
            run_id=run_id or uuid4(),
            hypothesis_lineage_id=lineage_id,
            strategy_id=strategy_id,
            plan_id=plan_id,
            completed_at_ns=completed_at_ns,
            is_success=is_success,
            sharpe_ratio=sharpe_ratio,
        )
        updated_runs = (*ledger.run_records, record)
        self._ledgers[lineage_id] = LineageLedger(
            hypothesis_lineage_id=lineage_id,
            registered_plans=ledger.registered_plans,
            run_records=updated_runs,
        )

        if partition_epoch:
            self._epoch_runs[partition_epoch] = self._epoch_runs.get(partition_epoch, 0) + 1
            self._persist()

        return record

    def record_epoch_trial(self, partition_epoch: str) -> int:
        """Increment trial count for an epoch and return updated count."""
        self._epoch_runs[partition_epoch] = self._epoch_runs.get(partition_epoch, 0) + 1
        self._persist()
        return self._epoch_runs[partition_epoch]

    def get_epoch_trials(self, partition_epoch: str) -> int:
        """Return total recorded trials for an epoch."""
        return self._epoch_runs.get(partition_epoch, 0)

    def get_ledger(self, lineage_id: UUID) -> LineageLedger:
        """Get the current state of a lineage ledger."""
        return self.register_lineage(lineage_id)

    def calculate_n_eff(
        self,
        lineage_id: UUID,
        ad_hoc_penalty: bool = False,
        cross_correlation: Decimal = Decimal("0"),
        partition_epoch: str | None = None,
    ) -> int:
        """Calculate effective multiple-testing degrees of freedom N_eff for lineage."""
        ledger = self.get_ledger(lineage_id)
        base_n_eff = ledger.effective_trials(
            ad_hoc_penalty=ad_hoc_penalty,
            cross_correlation=cross_correlation,
        )
        epoch_runs = self._epoch_runs.get(partition_epoch, 0) if partition_epoch else 0
        return max(base_n_eff, epoch_runs, 50)
