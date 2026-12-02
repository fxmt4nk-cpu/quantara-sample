"""Integration and security verification tests for Phase 6 Milestone M6.

Covers Journaling, Enrollment Gate, append-only triggers, and role isolation.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from quantara.cerberus.gateway import CerberusGateway
from quantara.fortress.types import (
    ApprovedOrderIntent,
    FortressPolicyConfig,
    OrderIntent,
    OrderSide,
    OrderType,
    TimeInForce,
)
from quantara.trading import (
    CausalExecutionRecord,
    PaperEnrollmentGate,
    SQLAlchemyExecutionJournal,
)


@pytest.fixture
def trade_db_engine() -> Iterator[Engine]:
    """Engine connected as quantara_trade role."""
    base_url = os.environ.get("QUANTARA_TEST_DATABASE_URL")
    if not base_url:
        pytest.skip("PostgreSQL test URLs not set")
    url = make_url(base_url)
    trade_url = url.set(
        username="quantara_trade",
        password=os.environ.get("QUANTARA_TRADE_PASSWORD", "trade_only_dev_pwd_rotate_in_prod"),
    )
    engine = create_engine(trade_url)
    yield engine
    engine.dispose()


@pytest.fixture
def migrator_engine() -> Iterator[Engine]:
    """Engine connected as quantara_migrator role for seed data setup."""
    migrator_url = os.environ.get("QUANTARA_TEST_MIGRATION_URL")
    if not migrator_url:
        pytest.skip("PostgreSQL test URLs not set")
    engine = create_engine(migrator_url)
    yield engine
    engine.dispose()


@pytest.fixture
def judge_engine() -> Iterator[Engine]:
    """Engine connected as quantara_judge role."""
    base_url = os.environ.get("QUANTARA_TEST_DATABASE_URL")
    if not base_url:
        pytest.skip("PostgreSQL test URLs not set")
    url = make_url(base_url)
    judge_url = url.set(
        username="quantara_judge",
        password=os.environ.get("QUANTARA_JUDGE_PASSWORD", "judge_only_dev_pwd_rotate_in_prod"),
    )
    engine = create_engine(judge_url)
    yield engine
    engine.dispose()


@pytest.fixture
def lab_engine() -> Iterator[Engine]:
    """Engine connected as quantara_lab role."""
    base_url = os.environ.get("QUANTARA_TEST_DATABASE_URL")
    if not base_url:
        pytest.skip("PostgreSQL test URLs not set")
    url = make_url(base_url)
    lab_url = url.set(
        username="quantara_lab",
        password=os.environ.get("QUANTARA_LAB_PASSWORD", "lab_only_dev_pwd_rotate_in_prod"),
    )
    engine = create_engine(lab_url)
    yield engine
    engine.dispose()


def test_paper_account_creation_and_type_constraint(trade_db_engine: Engine) -> None:
    journal = SQLAlchemyExecutionJournal(trade_db_engine)
    acc_id = uuid4()
    acc_name = f"paper_acc_{acc_id.hex[:12]}"

    acc = journal.create_paper_account(
        account_id=acc_id,
        account_name=acc_name,
        initial_cash=Decimal("500000.00"),
        currency="USD",
    )
    assert acc.account_id == acc_id
    assert acc.account_name == acc_name
    assert acc.account_type == "PAPER"
    assert acc.cash_balance == Decimal("500000.00")

    fetched = journal.get_paper_account(acc_id)
    assert fetched is not None
    assert fetched.cash_balance == Decimal("500000.00")


def test_paper_enrollment_gate_blocks_unpromoted_strategies(
    trade_db_engine: Engine, migrator_engine: Engine
) -> None:
    """Enrollment must reject any strategy not in registry.promoted_strategies."""
    gate = PaperEnrollmentGate(trade_db_engine)
    journal = SQLAlchemyExecutionJournal(trade_db_engine)

    acc_id = uuid4()
    journal.create_paper_account(acc_id, f"acc_{acc_id.hex[:8]}", Decimal("100000.00"))

    unpromoted_id = f"strat_unpromoted_{uuid4().hex[:12]}"
    with pytest.raises(ValueError, match="not in registry.promoted_strategies"):
        gate.enroll_strategy(
            strategy_id=unpromoted_id,
            account_id=acc_id,
            policy_config=FortressPolicyConfig(),
        )

    # Now promote a strategy in registry as migrator / judge
    promoted_id = f"strat_promoted_{uuid4().hex[:12]}"
    with migrator_engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO registry.promoted_strategies (
                    strategy_id, structure_hash, spec_json, promoted_by, validation_scope
                ) VALUES (
                    :strat_id, 'hash_abc', '{"name": "test"}', 'JUDGE_PHASE_5', '{"tier": "oos"}'
                )
                """
            ),
            {"strat_id": promoted_id},
        )

    # Now enrollment succeeds
    enrolled = gate.enroll_strategy(
        strategy_id=promoted_id,
        account_id=acc_id,
        policy_config=FortressPolicyConfig(max_drawdown_pct=Decimal("0.08")),
        enrolled_by="JAY",
    )
    assert enrolled.strategy_id == promoted_id
    assert enrolled.active is True
    assert gate.is_enrolled(promoted_id, acc_id) is True


def test_causal_journaling_and_append_only_triggers(
    trade_db_engine: Engine, migrator_engine: Engine
) -> None:
    """Verify unbroken causal execution chain and immutability trigger protection (ADR-26)."""
    journal = SQLAlchemyExecutionJournal(trade_db_engine)
    gateway = CerberusGateway()

    acc_id = uuid4()
    journal.create_paper_account(acc_id, f"acc_{acc_id.hex[:8]}", Decimal("100000.00"))

    # Create approved order intent and CERBERUS record
    intent_id = uuid4()
    intent = OrderIntent.create(
        intent_id=intent_id,
        strategy_id=uuid4(),
        strategy_version="v1.0.0",
        account_id=acc_id,
        instrument_id=uuid4(),
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Decimal("1.50"),
        limit_price=None,
        time_in_force=TimeInForce.IOC,
        signal_timestamp=datetime.now(UTC),
        market_state_id="ms_hash_9876",
        feature_context_version="fc_v1",
        bar_start_ns=1_700_000_000_000_000_000,
    )
    eval_id = uuid4()
    approved = ApprovedOrderIntent.stamp(
        intent=intent,
        evaluation_id=eval_id,
        policy_version="fortress.v1.0",
    )
    record = gateway.register_intent(approved)

    # 1. Record active order
    strat_str_id = f"strat_{intent.strategy_id.hex[:12]}"
    journal.record_order(record, acc_id, strat_str_id, intent.instrument_id)

    # 2. Record state transition
    journal.record_state_transition(record.order_id, "CREATED", "SUBMITTED", "Dispatched to broker")

    # 3. Layer 1: quantara_trade has no UPDATE privilege on order_events
    with pytest.raises(DBAPIError, match="permission denied"), trade_db_engine.begin() as conn:
        conn.execute(
            text("UPDATE trading.order_events SET reason = 'tampered' WHERE order_id = :oid"),
            {"oid": record.order_id},
        )

    # Layer 2: append-only trigger prevents UPDATE even for privileged migrator
    with (
        pytest.raises(DBAPIError, match="strictly append-only"),
        migrator_engine.begin() as conn,
    ):
        conn.execute(
            text("UPDATE trading.order_events SET reason = 'tampered' WHERE order_id = :oid"),
            {"oid": record.order_id},
        )

    # 4. Record execution fill with causal links
    fill_id = uuid4()
    exec_record = CausalExecutionRecord(
        fill_id=fill_id,
        order_id=record.order_id,
        client_order_id=record.client_order_id,
        broker_fill_id="bk_fill_999",
        market_state_id="ms_hash_9876",
        feature_context_version="fc_v1",
        intent_id=intent_id,
        risk_evaluation_id=eval_id,
        fill_price=Decimal("65000.00"),
        fill_quantity=Decimal("1.50"),
        fee=Decimal("6.50"),
        reconciliation_id=None,
    )
    journal.record_execution(exec_record)
    with trade_db_engine.connect() as conn:
        recorded_at = conn.execute(
            text("SELECT recorded_at FROM trading.executions WHERE fill_id = :fid"),
            {"fid": fill_id},
        ).scalar_one()
    assert recorded_at is not None

    # 5. Layer 1: quantara_trade has no UPDATE privilege on executions
    with pytest.raises(DBAPIError, match="permission denied"), trade_db_engine.begin() as conn:
        conn.execute(
            text("UPDATE trading.executions SET fill_price = 1000 WHERE fill_id = :fid"),
            {"fid": fill_id},
        )

    # Layer 2: append-only trigger blocks UPDATE on executions
    with (
        pytest.raises(DBAPIError, match="strictly append-only"),
        migrator_engine.begin() as conn,
    ):
        conn.execute(
            text("UPDATE trading.executions SET fill_price = 1000 WHERE fill_id = :fid"),
            {"fid": fill_id},
        )

    # 6. Record reconciliation event and test immutability
    recon_id = journal.record_reconciliation_event(
        order_id=record.order_id,
        client_order_id=record.client_order_id,
        discrepancy_type="REST_QUERY_MATCH",
        resolved=True,
        notes="All order attributes matched broker response",
    )
    assert recon_id is not None
    with pytest.raises(DBAPIError, match="permission denied"), trade_db_engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE trading.reconciliation_events "
                "SET discrepancy_type = 'tampered' WHERE reconciliation_id = :rid"
            ),
            {"rid": recon_id},
        )

    with (
        pytest.raises(DBAPIError, match="strictly append-only"),
        migrator_engine.begin() as conn,
    ):
        conn.execute(
            text(
                "UPDATE trading.reconciliation_events "
                "SET discrepancy_type = 'tampered' WHERE reconciliation_id = :rid"
            ),
            {"rid": recon_id},
        )


def test_role_isolation_security_audit(
    judge_engine: Engine, lab_engine: Engine, trade_db_engine: Engine
) -> None:
    """Verify ADR-23 role segregation between quantara_trade, quantara_judge, and quantara_lab."""
    # 1. quantara_judge has ZERO access to schema trading
    with pytest.raises(DBAPIError) as exc_judge, judge_engine.begin() as conn:
        conn.execute(text("SELECT COUNT(*) FROM trading.paper_accounts"))
    assert "permission denied" in str(exc_judge.value).lower()

    # 2. quantara_lab has ZERO access to schema trading
    with pytest.raises(DBAPIError) as exc_lab, lab_engine.begin() as conn:
        conn.execute(text("SELECT COUNT(*) FROM trading.active_orders"))
    assert "permission denied" in str(exc_lab.value).lower()

    # 3. quantara_trade has ZERO access to schema experiments
    with pytest.raises(DBAPIError) as exc_trade, trade_db_engine.begin() as conn:
        conn.execute(text("SELECT COUNT(*) FROM experiments.experiment_metrics"))
    assert "permission denied" in str(exc_trade.value).lower()
