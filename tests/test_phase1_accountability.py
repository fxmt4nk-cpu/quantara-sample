"""Phase 1 tests: immutable trade decision records, sha256 integrity, and exit reason codes."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

from quantara.trading.accountability import (
    EXIT_REASON_CODES,
    TradeDecisionRecord,
    build_trade_decision_payload,
    compute_decision_sha256,
    normalize_exit_reason_code,
)
from quantara.trading.journal import SQLAlchemyExecutionJournal


def test_exit_reason_codes_mapped_without_guessing() -> None:
    assert normalize_exit_reason_code("STOP_LOSS") == "STOP_LOSS"
    assert normalize_exit_reason_code("TAKE_PROFIT") == "TAKE_PROFIT"
    assert normalize_exit_reason_code("TIME_STOP") == "TIME_STOP"
    assert normalize_exit_reason_code("WEEKEND_FLAT") == "WEEKEND_FLAT"
    assert normalize_exit_reason_code("REVERSAL_CLOSE") == "REVERSAL"
    assert normalize_exit_reason_code("SIGNAL_EXIT") == "SIGNAL_EXIT"
    assert normalize_exit_reason_code("RISK_BREACH") == "RISK_BREACH"
    assert normalize_exit_reason_code("KILL_SWITCH") == "KILL_SWITCH"
    assert normalize_exit_reason_code("MANUAL") == "MANUAL"
    assert normalize_exit_reason_code("arlf_xauusd_long") == "UNKNOWN"
    assert normalize_exit_reason_code(None) == "UNKNOWN"
    assert normalize_exit_reason_code("") == "UNKNOWN"
    assert all(
        normalize_exit_reason_code(code) in EXIT_REASON_CODES for code in EXIT_REASON_CODES
    )


def test_trade_decision_record_persisted_with_valid_sha256_and_immutable() -> None:
    dsn = os.environ.get("QUANTARA_DATABASE_URL")
    if not dsn:
        pytest.skip("QUANTARA_DATABASE_URL not set")

    engine = create_engine(dsn)
    journal = SQLAlchemyExecutionJournal(engine)
    coid = f"ord_test_{uuid4().hex[:16]}"
    oid = uuid4()
    aid = uuid4()
    now = datetime.now(UTC)

    payload = build_trade_decision_payload(
        client_order_id=coid,
        order_id=oid,
        strategy_id="test_strat_phase1",
        account_id=aid,
        symbol="EUR/USD",
        side="buy",
        decision_bar_close_at=now,
        data_mode="LIVE_FEED",
        decision_reason="test_strat_phase1 BUY EUR/USD @ 1.1050",
        structure_hash="sh_abc",
        params_hash="ph_def",
        enrollment_id=str(uuid4()),
        approval_id=str(uuid4()),
        enrolled_by="founder",
        approved_at=now.isoformat(),
        evidence_packet_id="ev_123",
        scope="paper_soak",
        features={"rsi_14": 28.5, "atr_14": 0.0012},
        condition_funnel=["session_ok", "rsi_oversold"],
        theme="MEAN_REVERSION",
        archetype="FADE",
        regime="RANGING",
        planned_entry=Decimal("1.1050"),
        planned_stop=Decimal("1.1000"),
        planned_target=Decimal("1.1150"),
        planned_r_multiple=Decimal("2.0"),
        risk_percent=Decimal("0.01"),
        sizing_inputs={"equity": "100000", "stop_distance": "0.0050", "tick_value": "1.0"},
        expected_win_rate=0.55,
        expected_expectancy=0.45,
        tick_age_seconds=0.5,
        bar_age_seconds=1.2,
        warmup_status="WARM",
    )
    record = TradeDecisionRecord.from_payload(payload)
    assert record.decision_sha256 == compute_decision_sha256(payload)

    journal.record_trade_decision(record)

    with engine.connect() as conn:
        row = conn.execute(
            text(
                """
                SELECT client_order_id, decision_reason, canonical_json, decision_sha256
                FROM trading.trade_decisions
                WHERE client_order_id = :coid
                """
            ),
            {"coid": coid},
        ).fetchone()
        assert row is not None
        assert row[0] == coid
        assert row[1] == "test_strat_phase1 BUY EUR/USD @ 1.1050"
        assert row[3] == compute_decision_sha256(row[2])
        assert row[2]["spec_hash"]["structure_hash"] == "sh_abc"
        assert row[2]["governance"]["enrolled_by"] == "founder"
        assert row[2]["warmup_status"] == "WARM"

    # Append-only trigger must block UPDATE/DELETE
    with pytest.raises(ProgrammingError, match="append-only"), engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE trading.trade_decisions SET decision_reason = 'tamper' WHERE client_order_id = :coid"
            ),
            {"coid": coid},
        )
