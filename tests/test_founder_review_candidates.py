"""Unit tests for Phase 9 - Founder Review CLI and HITL enrollment gatekeeping."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.founder_review_candidates import (
    DEFAULT_PAPER_ACCOUNT,
    enroll_candidate,
    review_candidate,
)


def test_review_candidate_finds_matching_strategy() -> None:
    mock_conn = MagicMock()
    mock_candidates = [
        {
            "strategy_id": "alpha_momentum_eurusd",
            "origin": "production",
            "status": "PENDING_FOUNDER_AUTHORIZATION",
            "structure_hash": "hash_123",
            "mean_test_sharpe": 1.85,
        },
        {
            "strategy_id": "test_strat_gbpusd",
            "origin": "test",
            "status": "PENDING_FOUNDER_AUTHORIZATION",
            "structure_hash": "hash_456",
            "mean_test_sharpe": 0.50,
        },
    ]

    with patch("scripts.founder_review_candidates.get_candidates", return_value=mock_candidates):
        cand = review_candidate("alpha_momentum_eurusd", mock_conn)
        assert cand is not None
        assert cand["strategy_id"] == "alpha_momentum_eurusd"
        assert cand["origin"] == "production"

        missing = review_candidate("nonexistent_id", mock_conn)
        assert missing is None


def test_enroll_candidate_rejects_non_production_origin() -> None:
    mock_conn = MagicMock()
    mock_candidate = {
        "strategy_id": "dogfood_sample_1",
        "origin": "dogfood",
        "status": "PENDING_FOUNDER_AUTHORIZATION",
        "structure_hash": "hash_dogfood",
    }

    with (
        patch("scripts.founder_review_candidates.review_candidate", return_value=mock_candidate),
        pytest.raises(PermissionError, match="non-production origin 'dogfood'"),
    ):
        enroll_candidate(
            strategy_id="dogfood_sample_1",
            account_id=DEFAULT_PAPER_ACCOUNT,
            reason="Test enrollment",
            conn=mock_conn,
        )


def test_enroll_candidate_rejects_already_enrolled() -> None:
    mock_conn = MagicMock()
    mock_candidate = {
        "strategy_id": "prod_active_strat",
        "origin": "production",
        "status": "ENROLLED",
        "structure_hash": "hash_prod",
    }

    with (
        patch("scripts.founder_review_candidates.review_candidate", return_value=mock_candidate),
        pytest.raises(ValueError, match="already actively enrolled"),
    ):
        enroll_candidate(
            strategy_id="prod_active_strat",
            account_id=DEFAULT_PAPER_ACCOUNT,
            reason="Test enrollment",
            conn=mock_conn,
        )


def test_enroll_candidate_rejects_duplicate_structure_hash() -> None:
    mock_conn = MagicMock()
    mock_candidate = {
        "strategy_id": "prod_new_clone",
        "origin": "production",
        "status": "PENDING_FOUNDER_AUTHORIZATION",
        "structure_hash": "hash_existing_active",
    }

    # Simulate existing active strategy sharing identical structure_hash
    mock_conn.execute.return_value.fetchone.return_value = ("existing_active_strategy_id",)

    with (
        patch("scripts.founder_review_candidates.review_candidate", return_value=mock_candidate),
        pytest.raises(ValueError, match="Diversity violation"),
    ):
        enroll_candidate(
            strategy_id="prod_new_clone",
            account_id=DEFAULT_PAPER_ACCOUNT,
            reason="Attempted clone enrollment",
            conn=mock_conn,
        )


def test_enroll_candidate_success_invokes_bulk_enroll() -> None:
    mock_conn = MagicMock()
    mock_candidate = {
        "strategy_id": "prod_approved_alpha",
        "origin": "production",
        "status": "PENDING_FOUNDER_AUTHORIZATION",
        "structure_hash": "hash_unique_new",
    }

    # No duplicate found
    mock_conn.execute.return_value.fetchone.return_value = None

    with (
        patch("scripts.founder_review_candidates.review_candidate", return_value=mock_candidate),
        patch("scripts.founder_review_candidates.PaperEnrollmentGate") as mock_gate_cls,
    ):
        mock_gate_inst = MagicMock()
        mock_gate_cls.return_value = mock_gate_inst

        enroll_candidate(
            strategy_id="prod_approved_alpha",
            account_id=DEFAULT_PAPER_ACCOUNT,
            reason="Founder reviewed 5-fold WFO Sharpe 2.1 evidence packet",
            conn=mock_conn,
        )

        mock_gate_inst.bulk_enroll_strategies.assert_called_once()
        call_kwargs = mock_gate_inst.bulk_enroll_strategies.call_args.kwargs
        assert call_kwargs["strategy_ids"] == ["prod_approved_alpha"]
        assert call_kwargs["founder_authorized"] is True
        assert "Founder reviewed" in call_kwargs["authorization_reason"]
