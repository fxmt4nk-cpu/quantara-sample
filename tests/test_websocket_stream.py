"""Unit tests for Quantara WebSocket Telemetry Hub and PubSub broadcaster (ADR-14)."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from quantara.control.store import AccountProfile, AtlasOperationsStore, PositionRecord
from quantara.control.web import create_app


@pytest.fixture
def mock_store() -> AtlasOperationsStore:
    store = AtlasOperationsStore()
    store.accounts["ACC-VANTAGE"] = AccountProfile(
        account_id="ACC-VANTAGE",
        name="Vantage Live",
        environment="PRODUCTION",
        balance=Decimal("100000.00"),
        equity=Decimal("101250.00"),
        margin_available=Decimal("90000.00"),
        currency="USD",
    )
    store.positions["pos-1"] = PositionRecord(
        position_id="pos-1",
        symbol="BTCUSDT",
        side="LONG",
        account="ACC-VANTAGE",
        quantity=Decimal("0.50"),
        entry_price=Decimal("70000.00"),
        mark_price=Decimal("71000.00"),
        unrealized_pnl=Decimal("500.00"),
        leverage=Decimal("10.0"),
        risk_status="NORMAL",
    )
    return store


def test_ws_unauthorized_token_rejected() -> None:
    """WS connection without valid token closes with 4401."""
    app = create_app()
    client = TestClient(app)
    with (
        pytest.raises(WebSocketDisconnect) as exc_info,
        client.websocket_connect("/ws/stream?token=invalid_token"),
    ):
        pass
    assert exc_info.value.code == 4401


def test_ws_connect_receives_initial_snapshot(mock_store: AtlasOperationsStore) -> None:
    """WS connection receives initial full snapshot upon authorization."""
    app = create_app(store=mock_store)
    client = TestClient(app)
    with client.websocket_connect("/ws/stream?token=CHANGE_ME_DEV_DASHBOARD_TOKEN") as ws:
        raw = ws.receive_text()
        data = json.loads(raw)
        assert data["type"] == "snapshot"
        assert "symbol" in data
        assert "account" in data
        assert data["account"]["balance"] == "100000.00"
        assert data["account"]["equity"] == "101250.00"
        assert "positions" in data
        assert len(data["positions"]) == 1
        assert data["positions"][0]["symbol"] == "BTCUSDT"
        assert "fleet_status" in data


def test_ws_ping_pong_latency_measurement(mock_store: AtlasOperationsStore) -> None:
    """WS ping action replies with pong and echoes client_time for RTT calculation."""
    app = create_app(store=mock_store)
    client = TestClient(app)
    with client.websocket_connect("/ws/stream?token=CHANGE_ME_DEV_DASHBOARD_TOKEN") as ws:
        # Drain initial snapshot
        ws.receive_text()

        # Send ping
        ws.send_text(json.dumps({"action": "ping", "client_time": 1793469243120}))
        pong_raw = ws.receive_text()
        pong = json.loads(pong_raw)
        assert pong["type"] == "pong"
        assert pong["client_time"] == 1793469243120
        assert "server_time" in pong


def test_ws_subscribe_new_symbol(mock_store: AtlasOperationsStore) -> None:
    """WS subscribe action triggers a fresh snapshot for the requested symbol/timeframe."""
    app = create_app(store=mock_store)
    client = TestClient(app)
    with client.websocket_connect("/ws/stream?token=CHANGE_ME_DEV_DASHBOARD_TOKEN") as ws:
        # Drain initial snapshot
        ws.receive_text()

        # Switch to XAUUSD M15
        ws.send_text(json.dumps({"action": "subscribe", "symbol": "XAUUSD", "timeframe": "M15"}))
        sub_raw = ws.receive_text()
        sub_snap = json.loads(sub_raw)
        assert sub_snap["type"] == "snapshot"
        assert sub_snap["symbol"] == "XAUUSD"
        assert sub_snap["timeframe"] == "M15"
