"""Stage 6 Verification: Supervised Paper Soak (PAPER_SOAK_APPROVED).

Tests empirical forward performance tracking in Phase 6 paper engine:
1. Minimum 30 calendar days continuous forward paper trading.
2. Zero unresolved order or position reconciliation events.
3. Zero ADR-27 execution drift suspensions (tracking error decay or drawdown limit).
4. Zero FORTRESS pre-trade risk firewall violations.
5. Verifiable audit report and cryptographic hash determinism.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest

from quantara.trading.soak import (
    PaperSoakEvaluator,
)


@pytest.fixture
def evaluator() -> PaperSoakEvaluator:
    return PaperSoakEvaluator()


def test_full_30_day_paper_soak_satisfaction(evaluator: PaperSoakEvaluator):
    """Proves exit gate PAPER_SOAK_APPROVED when all 30-day forward conditions are met."""
    enrolled_at = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    evaluated_at = enrolled_at + timedelta(days=30, hours=1)

    report = evaluator.evaluate_soak(
        strategy_id="strat_london_open_donchian",
        account_id=UUID("11111111-2222-3333-4444-555555555555"),
        enrolled_at=enrolled_at,
        evaluated_at=evaluated_at,
        completed_trades=25,
        reconciliation_errors=0,
        drift_suspensions=0,
        fortress_violations=0,
        is_active=True,
    )

    assert report.passed is True
    assert len(report.reasons) == 0
    assert report.soak_duration_days >= Decimal("30.0")
    assert report.audit_hash != ""


def test_duration_shortfall_rejection(evaluator: PaperSoakEvaluator):
    """Rejects gate when strategy has not achieved full 30 days continuous soak."""
    enrolled_at = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    evaluated_at = enrolled_at + timedelta(days=15)  # Only 15 days elapsed

    report = evaluator.evaluate_soak(
        strategy_id="strat_shortfall_test",
        account_id=UUID("11111111-2222-3333-4444-555555555555"),
        enrolled_at=enrolled_at,
        evaluated_at=evaluated_at,
        completed_trades=15,
        reconciliation_errors=0,
        drift_suspensions=0,
        fortress_violations=0,
        is_active=True,
    )

    assert report.passed is False
    assert any(
        "Duration shortfall: 15.00 days elapsed out of required 30 days" in r
        for r in report.reasons
    )


def test_reconciliation_error_rejection(evaluator: PaperSoakEvaluator):
    """Rejects gate if any position or order reconciliation mismatch occurred."""
    enrolled_at = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    evaluated_at = enrolled_at + timedelta(days=31)

    report = evaluator.evaluate_soak(
        strategy_id="strat_reconcile_fail",
        account_id=UUID("11111111-2222-3333-4444-555555555555"),
        enrolled_at=enrolled_at,
        evaluated_at=evaluated_at,
        completed_trades=20,
        reconciliation_errors=1,  # 1 reconciliation failure
        drift_suspensions=0,
        fortress_violations=0,
        is_active=True,
    )

    assert report.passed is False
    assert any("Unresolved reconciliation errors: 1" in r for r in report.reasons)


def test_adr27_drift_suspension_rejection(evaluator: PaperSoakEvaluator):
    """Rejects gate if strategy triggered an ADR-27 drift suspension during soak."""
    enrolled_at = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    evaluated_at = enrolled_at + timedelta(days=32)

    report = evaluator.evaluate_soak(
        strategy_id="strat_drift_fail",
        account_id=UUID("11111111-2222-3333-4444-555555555555"),
        enrolled_at=enrolled_at,
        evaluated_at=evaluated_at,
        completed_trades=20,
        reconciliation_errors=0,
        drift_suspensions=1,  # 1 drift suspension
        fortress_violations=0,
        is_active=True,
    )

    assert report.passed is False
    assert any("ADR-27 drift suspensions encountered: 1" in r for r in report.reasons)


def test_fortress_violation_rejection(evaluator: PaperSoakEvaluator):
    """Rejects gate if strategy triggered a FORTRESS pre-trade risk firewall violation."""
    enrolled_at = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    evaluated_at = enrolled_at + timedelta(days=35)

    report = evaluator.evaluate_soak(
        strategy_id="strat_fortress_fail",
        account_id=UUID("11111111-2222-3333-4444-555555555555"),
        enrolled_at=enrolled_at,
        evaluated_at=evaluated_at,
        completed_trades=20,
        reconciliation_errors=0,
        drift_suspensions=0,
        fortress_violations=2,  # 2 firewall violations
        is_active=True,
    )

    assert report.passed is False
    assert any("FORTRESS risk firewall violations encountered: 2" in r for r in report.reasons)


def test_inactive_strategy_rejection(evaluator: PaperSoakEvaluator):
    """Rejects gate if strategy is not actively running at evaluation time."""
    enrolled_at = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    evaluated_at = enrolled_at + timedelta(days=30)

    report = evaluator.evaluate_soak(
        strategy_id="strat_inactive_fail",
        account_id=UUID("11111111-2222-3333-4444-555555555555"),
        enrolled_at=enrolled_at,
        evaluated_at=evaluated_at,
        completed_trades=20,
        reconciliation_errors=0,
        drift_suspensions=0,
        fortress_violations=0,
        is_active=False,  # Inactive
    )

    assert report.passed is False
    assert any("Strategy is not currently active" in r for r in report.reasons)
