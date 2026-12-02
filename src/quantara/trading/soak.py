"""Supervised Paper Soak Evaluation and Audit Gate (Phase 6, Stage 6).

Enforces the 30-day forward paper trading soak gate (PAPER_SOAK_APPROVED):
1. Minimum 30 continuous calendar days (720 hours) in active paper execution.
2. Zero unresolved order or position reconciliation events.
3. Zero ADR-27 execution drift suspensions (tracking error > 2.5 sigma or > 6% DD).
4. Zero FORTRESS risk firewall violations.
5. Emits verifiable PaperSoakAuditReport for Founder Human-In-The-Loop review.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

__all__ = [
    "PaperSoakAuditReport",
    "PaperSoakEvaluator",
    "PaperSoakRequirements",
]


@dataclass(frozen=True, slots=True)
class PaperSoakRequirements:
    """Formal requirements for Stage 6 PAPER_SOAK_APPROVED exit gate."""

    min_soak_days: int = 30
    min_completed_trades: int = 10
    max_reconciliation_errors: int = 0
    max_drift_suspensions: int = 0
    max_fortress_violations: int = 0


@dataclass(frozen=True, slots=True)
class PaperSoakAuditReport:
    """Comprehensive audit assessment of an enrolled strategy's forward paper soak."""

    strategy_id: str
    account_id: UUID
    enrolled_at: datetime
    evaluated_at: datetime
    soak_duration_days: Decimal
    completed_trades: int
    reconciliation_errors: int
    drift_suspensions: int
    fortress_violations: int
    is_active: bool
    passed: bool
    reasons: tuple[str, ...]
    audit_hash: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy_id": self.strategy_id,
            "account_id": str(self.account_id),
            "enrolled_at": self.enrolled_at.isoformat(),
            "evaluated_at": self.evaluated_at.isoformat(),
            "soak_duration_days": str(self.soak_duration_days),
            "completed_trades": self.completed_trades,
            "reconciliation_errors": self.reconciliation_errors,
            "drift_suspensions": self.drift_suspensions,
            "fortress_violations": self.fortress_violations,
            "is_active": self.is_active,
            "passed": self.passed,
            "reasons": list(self.reasons),
            "audit_hash": self.audit_hash,
        }


class PaperSoakEvaluator:
    """Evaluates strategy paper forward soak metrics against strict Phase 6 requirements."""

    def __init__(self, requirements: PaperSoakRequirements | None = None) -> None:
        self.requirements = requirements or PaperSoakRequirements()

    def evaluate_soak(
        self,
        strategy_id: str,
        account_id: UUID,
        enrolled_at: datetime,
        evaluated_at: datetime,
        completed_trades: int,
        reconciliation_errors: int,
        drift_suspensions: int,
        fortress_violations: int,
        is_active: bool,
    ) -> PaperSoakAuditReport:
        """Evaluate forward paper soak metrics and produce deterministic audit report."""
        if enrolled_at.tzinfo is None or evaluated_at.tzinfo is None:
            raise ValueError("enrolled_at and evaluated_at must be timezone-aware (UTC)")

        elapsed_seconds = (evaluated_at - enrolled_at).total_seconds()
        if elapsed_seconds < 0:
            raise ValueError("evaluated_at cannot precede enrolled_at")

        soak_duration_days = Decimal(str(elapsed_seconds / 86400.0)).quantize(Decimal("0.01"))
        reasons: list[str] = []

        # 1. Check duration >= 30 days
        if soak_duration_days < Decimal(str(self.requirements.min_soak_days)):
            shortfall = Decimal(str(self.requirements.min_soak_days)) - soak_duration_days
            reasons.append(
                f"Duration shortfall: {soak_duration_days} days elapsed out of required "
                f"{self.requirements.min_soak_days} days ({shortfall} days remaining)"
            )

        # 2. Check completed trades >= 10
        if completed_trades < self.requirements.min_completed_trades:
            reasons.append(
                f"Trade sample shortfall: {completed_trades} trades executed out of required "
                f"{self.requirements.min_completed_trades}"
            )

        # 3. Check reconciliation errors == 0
        if reconciliation_errors > self.requirements.max_reconciliation_errors:
            reasons.append(
                f"Unresolved reconciliation errors: {reconciliation_errors} "
                f"(maximum permitted: {self.requirements.max_reconciliation_errors})"
            )

        # 4. Check drift suspensions == 0
        if drift_suspensions > self.requirements.max_drift_suspensions:
            reasons.append(
                f"ADR-27 drift suspensions encountered: {drift_suspensions} "
                f"(maximum permitted: {self.requirements.max_drift_suspensions})"
            )

        # 5. Check fortress violations == 0
        if fortress_violations > self.requirements.max_fortress_violations:
            reasons.append(
                f"FORTRESS risk firewall violations encountered: {fortress_violations} "
                f"(maximum permitted: {self.requirements.max_fortress_violations})"
            )

        # 6. Check active state
        if not is_active:
            reasons.append("Strategy is not currently active in paper trading")

        passed = len(reasons) == 0

        # Compute audit hash
        payload = {
            "strategy_id": strategy_id,
            "account_id": str(account_id),
            "enrolled_at": enrolled_at.isoformat(),
            "evaluated_at": evaluated_at.isoformat(),
            "soak_duration_days": str(soak_duration_days),
            "completed_trades": completed_trades,
            "reconciliation_errors": reconciliation_errors,
            "drift_suspensions": drift_suspensions,
            "fortress_violations": fortress_violations,
            "is_active": is_active,
            "passed": passed,
        }
        dumped = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        audit_hash = hashlib.sha256(dumped.encode("utf-8")).hexdigest()

        return PaperSoakAuditReport(
            strategy_id=strategy_id,
            account_id=account_id,
            enrolled_at=enrolled_at,
            evaluated_at=evaluated_at,
            soak_duration_days=soak_duration_days,
            completed_trades=completed_trades,
            reconciliation_errors=reconciliation_errors,
            drift_suspensions=drift_suspensions,
            fortress_violations=fortress_violations,
            is_active=is_active,
            passed=passed,
            reasons=tuple(reasons),
            audit_hash=audit_hash,
        )
