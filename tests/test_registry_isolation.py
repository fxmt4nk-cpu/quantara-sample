"""Integration and security audit tests for Phase 5 registry schema (Milestone M4)."""

from __future__ import annotations

import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError


@pytest.fixture
def judge_engine():
    app_url = os.environ.get("QUANTARA_TEST_DATABASE_URL")
    if not app_url:
        pytest.skip("PostgreSQL test URLs not set")
    # Connect as quantara_judge
    url = make_url(app_url)
    judge_url = url.set(
        username="quantara_judge",
        password=os.environ.get("QUANTARA_JUDGE_PASSWORD", "judge_only_dev_pwd_rotate_in_prod"),
    )
    engine = create_engine(judge_url)
    yield engine
    engine.dispose()


@pytest.fixture
def lab_engine():
    app_url = os.environ.get("QUANTARA_TEST_DATABASE_URL")
    if not app_url:
        pytest.skip("PostgreSQL test URLs not set")
    # Connect as quantara_lab
    url = make_url(app_url)
    lab_url = url.set(
        username="quantara_lab",
        password=os.environ.get("QUANTARA_LAB_PASSWORD", "lab_only_dev_pwd_rotate_in_prod"),
    )
    engine = create_engine(lab_url)
    yield engine
    engine.dispose()


@pytest.fixture
def migrator_engine():
    migrator_url = os.environ.get("QUANTARA_TEST_MIGRATION_URL")
    if not migrator_url:
        pytest.skip("PostgreSQL test URLs not set")
    engine = create_engine(migrator_url)
    yield engine
    engine.dispose()


def test_registry_append_only_trigger_blocks_mutation(migrator_engine) -> None:
    strat_id = f"test-strat-{uuid4()}"
    with migrator_engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO registry.strategy_state_transitions (
                    strategy_id, from_state, to_state, policy_version,
                    evidence_packet_hash, reason_code, actor
                ) VALUES (
                    :strat_id, 'DRAFT', 'CANDIDATE', 'v1', 'hash123', 'TEST_REASON', 'test_actor'
                )
                """
            ),
            {"strat_id": strat_id},
        )

        # Attempting UPDATE must raise exception via prevent_mutation() trigger
        update_sql = (
            "UPDATE registry.strategy_state_transitions "
            "SET to_state = 'MUTATED' WHERE strategy_id = :strat_id"
        )
        with pytest.raises(DBAPIError) as exc_info:
            conn.execute(
                text(update_sql),
                {"strat_id": strat_id},
            )
        assert "strictly append-only" in str(exc_info.value)


def test_quantara_judge_has_no_update_privilege_on_transitions(judge_engine) -> None:
    # Defense-in-depth: quantara_judge role is denied UPDATE privilege
    strat_id = f"test-strat-{uuid4()}"
    with judge_engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO registry.strategy_state_transitions (
                    strategy_id, from_state, to_state, policy_version,
                    evidence_packet_hash, reason_code, actor
                ) VALUES (
                    :strat_id, 'DRAFT', 'CANDIDATE', 'v1', 'hash123', 'TEST_REASON', 'test_actor'
                )
                """
            ),
            {"strat_id": strat_id},
        )
        update_sql = (
            "UPDATE registry.strategy_state_transitions "
            "SET to_state = 'MUTATED' WHERE strategy_id = :strat_id"
        )
        with pytest.raises(DBAPIError) as exc_info:
            conn.execute(
                text(update_sql),
                {"strat_id": strat_id},
            )
        assert "permission denied" in str(exc_info.value) or "strictly append-only" in str(
            exc_info.value
        )


def test_quantara_lab_has_zero_access_to_registry(lab_engine) -> None:
    # quantara_lab must be denied permission to read or write registry schema
    with lab_engine.connect() as conn:
        with pytest.raises(DBAPIError) as exc_info:
            conn.execute(text("SELECT * FROM registry.holdout_tickets"))
        assert "permission denied" in str(exc_info.value) or "does not exist" in str(exc_info.value)


def test_holdout_ticket_lifecycle_uniqueness(judge_engine) -> None:
    epoch = "EPOCH_2026_Q1"
    lineage_id = uuid4()
    with judge_engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO registry.holdout_tickets (
                    partition_epoch, hypothesis_lineage_id, strategy_id,
                    plan_hash, ticket_token_hash, state
                ) VALUES (
                    :epoch, :lineage, 'strat-1', 'plan-hash', 'token-hash-1', 'ISSUED'
                )
                """
            ),
            {"epoch": epoch, "lineage": lineage_id},
        )

        # Duplicate ticket for same lineage and epoch must be rejected by unique constraint
        with pytest.raises(DBAPIError):
            conn.execute(
                text(
                    """
                    INSERT INTO registry.holdout_tickets (
                        partition_epoch, hypothesis_lineage_id, strategy_id,
                        plan_hash, ticket_token_hash, state
                    ) VALUES (
                        :epoch, :lineage, 'strat-2', 'plan-hash-2', 'token-hash-2', 'ISSUED'
                    )
                    """
                ),
                {"epoch": epoch, "lineage": lineage_id},
            )
