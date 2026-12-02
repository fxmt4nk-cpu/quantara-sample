"""Tests for PostgresStatePersistence safe degradation and in-memory fallback."""

from __future__ import annotations

from contextlib import contextmanager
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest

from quantara.control.store import TradeRequestRecord
from quantara.trading.persistence import PostgresStatePersistence


class _RecordingConnection:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def execute(self, statement: Any, params: dict[str, Any]) -> None:
        self.calls.append((str(statement), params))


class _RecordingEngine:
    def __init__(self) -> None:
        self.connection = _RecordingConnection()

    @contextmanager
    def begin(self):
        yield self.connection


def test_persistence_in_memory_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    # Explicitly empty DB URL falls back to in-memory mode without error
    monkeypatch.delenv("QUANTARA_DATABASE_URL", raising=False)
    persistence = PostgresStatePersistence(db_url=None)
    assert persistence.is_connected is False

    accounts = persistence.load_accounts()
    assert accounts == {}

    positions = persistence.load_positions()
    assert positions == {}

    req = TradeRequestRecord(
        request_id="REQ-TEST",
        requester_user_id=uuid4(),
        requester_name="TestStrategy",
        trader="TestTrader",
        account="ACC-101",
        environment="PAPER",
        venue="Binance",
        symbol="BTCUSDT",
        side="LONG",
        order_type="MARKET",
        quantity=Decimal("0.05"),
        requested_price=Decimal("80000.00"),
        stop_loss=Decimal("78000.00"),
        take_profit=Decimal("84000.00"),
        estimated_notional=Decimal("4000.00"),
        estimated_risk_pct=Decimal("1.0"),
        current_exposure=Decimal("0.00"),
    )

    # Persist operations degrade safely to no-op
    persistence.persist_execution(req, "EXEC-1", "POS-1")
    persistence.update_positions_mtm({})


def test_persist_execution_stores_setup_decision_reason() -> None:
    req = TradeRequestRecord(
        request_id="REQ-REASON",
        requester_user_id=uuid4(),
        requester_name="TestStrategy",
        trader="TestTrader",
        account="ACC-101",
        environment="PAPER",
        venue="Binance",
        symbol="BTCUSDT",
        side="LONG",
        order_type="MARKET",
        quantity=Decimal("0.05"),
        requested_price=Decimal("80000.00"),
        stop_loss=Decimal("78000.00"),
        take_profit=Decimal("84000.00"),
        estimated_notional=Decimal("4000.00"),
        estimated_risk_pct=Decimal("1.0"),
        current_exposure=Decimal("0.00"),
        decision_reason="Closed-bar EMA cross confirmed above trend filter",
    )
    persistence = PostgresStatePersistence(db_url=None)
    engine = _RecordingEngine()
    persistence._engine = engine  # type: ignore[assignment]

    persistence.persist_execution(req, "EXEC-REASON", "POS-REASON")

    order_sql, order_params = next(
        (sql, params)
        for sql, params in engine.connection.calls
        if "INSERT INTO trading.active_orders" in sql
    )
    assert "decision_reason" in order_sql
    assert order_params["decision_reason"] == req.decision_reason


def test_mt5_order_context_is_persisted_by_broker_order_id() -> None:
    persistence = PostgresStatePersistence(db_url=None)
    engine = _RecordingEngine()
    persistence._engine = engine  # type: ignore[assignment]

    persistence.persist_mt5_order_context(
        broker_account="demo:1",
        broker_order_id="mt5_ticket_12345",
        client_order_id="mt5_client_1",
        strategy_id="ema-cross",
        symbol="EURUSD",
        side="SELL",
        decision_reason="Closed-bar EMA cross",
    )

    sql, params = engine.connection.calls[0]
    assert "trading.mt5_order_context" in sql
    assert params == {
        "account": "demo:1",
        "broker_order_id": 12345,
        "client_order_id": "mt5_client_1",
        "strategy_id": "ema-cross",
        "symbol": "EURUSD",
        "side": "SELL",
        "decision_reason": "Closed-bar EMA cross",
    }
