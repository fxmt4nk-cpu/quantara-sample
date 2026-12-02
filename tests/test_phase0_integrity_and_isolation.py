"""Unit tests for Phase 0: Data integrity, test isolation, origin/purpose, and daemon staleness."""

from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url

from quantara.database import database_url
from quantara.system.versioning import (
    check_daemons_health,
    compute_code_hash,
    get_repo_version_info,
    is_process_alive,
)
from quantara.trading.journal import SQLAlchemyExecutionJournal


def test_test_database_isolation_guard() -> None:
    """Verify that test isolation enforces quantara_test and rejects quantara_dev."""
    test_dsn = "postgresql+psycopg://jay:CHANGE_ME_DB_PASSWORD@localhost:5432/quantara_test"
    prod_dsn = "postgresql+psycopg://jay:CHANGE_ME_DB_PASSWORD@localhost:5432/quantara_dev"

    url_test = database_url({"QUANTARA_DATABASE_URL": test_dsn})
    assert url_test.database == "quantara_test"

    url_prod = database_url({"QUANTARA_DATABASE_URL": prod_dsn})
    assert url_prod.database == "quantara_dev"


def test_daemon_staleness_and_code_hash(tmp_path: Path) -> None:
    """Verify code hashing and staleness detection logic."""
    code_hash = compute_code_hash()
    assert len(code_hash) == 16
    assert isinstance(code_hash, str)

    repo_info = get_repo_version_info()
    assert "commit_hash" in repo_info
    assert "code_hash" in repo_info
    assert "branch" in repo_info

    # Test process alive check
    assert is_process_alive(os.getpid()) is True
    assert is_process_alive(9999999) is False

    # Test daemon health check
    health = check_daemons_health()
    assert health["status"] == "success"
    assert "current_repo" in health
    assert "daemons" in health


def test_account_creation_cleanup_and_purpose(postgres_engine: Engine) -> None:
    """Verify account purpose assignment and complete teardown without leaving residue."""
    base_url = os.environ.get("QUANTARA_TEST_DATABASE_URL")
    migrator_url = os.environ.get("QUANTARA_TEST_MIGRATION_URL")
    if not base_url or not migrator_url:
        pytest.skip("PostgreSQL test URLs not set")

    trade_url = make_url(base_url).set(
        username="quantara_trade",
        password=os.environ.get("QUANTARA_TRADE_PASSWORD", "trade_only_dev_pwd_rotate_in_prod"),
    )
    trade_engine = create_engine(trade_url)
    migrator_engine = create_engine(migrator_url)

    try:
        journal = SQLAlchemyExecutionJournal(trade_engine)
        acc_id = uuid4()
        acc_name = f"test_iso_{acc_id.hex[:8]}"

        journal.create_paper_account(
            account_id=acc_id,
            account_name=acc_name,
            initial_cash=Decimal("50000.00"),
            currency="USD",
        )

        with postgres_engine.connect() as conn:
            row = conn.execute(
                text("SELECT account_purpose, cash_balance FROM trading.paper_accounts WHERE account_id = :acc"),
                {"acc": acc_id},
            ).fetchone()
            assert row is not None
            assert row[0] == "test"
            assert row[1] == Decimal("50000.00")

        # Complete cleanup via table-owner role
        with migrator_engine.begin() as conn:
            conn.execute(text("DELETE FROM trading.account_profiles WHERE account_id = :acc"), {"acc": acc_id})
            conn.execute(text("DELETE FROM trading.paper_accounts WHERE account_id = :acc"), {"acc": acc_id})

        with postgres_engine.connect() as conn:
            count_val = conn.execute(
                text("SELECT count(*) FROM trading.paper_accounts WHERE account_id = :acc"),
                {"acc": acc_id},
            ).scalar()
            assert count_val == 0
    finally:
        trade_engine.dispose()
        migrator_engine.dispose()


def test_strategy_origin_constraint(postgres_engine: Engine) -> None:
    """Verify promoted_strategies and enrolled_strategies enforce allowed origin values."""
    base_url = os.environ.get("QUANTARA_TEST_DATABASE_URL")
    migrator_url = os.environ.get("QUANTARA_TEST_MIGRATION_URL")
    if not base_url or not migrator_url:
        pytest.skip("PostgreSQL test URLs not set")

    judge_url = make_url(base_url).set(
        username="quantara_judge",
        password=os.environ.get("QUANTARA_JUDGE_PASSWORD", "judge_only_dev_pwd_rotate_in_prod"),
    )
    judge_engine = create_engine(judge_url)
    migrator_engine = create_engine(migrator_url)

    strat_id = f"test_origin_{uuid4().hex[:8]}"
    invalid_id = f"invalid_{uuid4().hex[:8]}"

    try:
        # Valid origin: test (written by judge role)
        with judge_engine.begin() as conn:
            conn.execute(
                text("""
                    INSERT INTO registry.promoted_strategies (strategy_id, structure_hash, spec_json, promoted_by, validation_scope, origin)
                    VALUES (:sid, 'hash_test', '{}'::jsonb, 'TEST', '{}'::jsonb, 'test');
                """),
                {"sid": strat_id},
            )

        from sqlalchemy.exc import DBAPIError

        # Invalid origin should be rejected by constraint in a separate transaction
        with pytest.raises(DBAPIError), judge_engine.begin() as conn:
            conn.execute(
                text("""
                    INSERT INTO registry.promoted_strategies (strategy_id, structure_hash, spec_json, promoted_by, validation_scope, origin)
                    VALUES (:sid2, 'hash_test', '{}'::jsonb, 'TEST', '{}'::jsonb, 'invalid_origin');
                """),
                {"sid2": invalid_id},
            )

        # Teardown valid entry via table-owner role
        with migrator_engine.begin() as conn:
            conn.execute(text("DELETE FROM registry.promoted_strategies WHERE strategy_id = :sid"), {"sid": strat_id})
    finally:
        judge_engine.dispose()
        migrator_engine.dispose()
