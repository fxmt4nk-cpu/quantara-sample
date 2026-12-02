"""Unit tests for Quantara Web REST API, Blotter serialization, and emergency controls (ADR-12)."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from quantara.control.store import AccountProfile, AtlasOperationsStore, PositionRecord
from quantara.control.web import create_app


@pytest.fixture
def store_with_data() -> AtlasOperationsStore:
    store = AtlasOperationsStore()
    store.accounts["ACC-VANTAGE"] = AccountProfile(
        account_id="ACC-VANTAGE",
        name="Vantage Live",
        environment="PRODUCTION",
        balance=Decimal("104850.50"),
        equity=Decimal("105210.12"),
        margin_available=Decimal("92760.12"),
        currency="USD",
    )
    store.positions["pos-btc-1"] = PositionRecord(
        position_id="pos-btc-1",
        symbol="BTCUSDT",
        side="LONG",
        account="ACC-VANTAGE",
        quantity=Decimal("0.25"),
        entry_price=Decimal("71980.00"),
        mark_price=Decimal("72240.25"),
        unrealized_pnl=Decimal("65.06"),
        leverage=Decimal("10.0"),
        risk_status="NORMAL",
    )
    store.enrolled_strategies["ny_silverbullet"] = {
        "strategy_id": "ny_silverbullet",
        "symbol": "BTCUSD",
        "session": "NY_AM",
        "status": "ACTIVE",
    }
    return store


@pytest.fixture
def authenticated_client(store_with_data: AtlasOperationsStore) -> TestClient:
    kill_switch_mock = MagicMock()
    app = create_app(store=store_with_data, kill_switch=kill_switch_mock)
    client = TestClient(app)
    client.headers.update({"X-Quantara-Key": "CHANGE_ME_DEV_DASHBOARD_TOKEN"})
    return client


def test_state_endpoint_adr12_decimal_strings(authenticated_client: TestClient) -> None:
    """Verify all monetary and risk fields are strictly string-encoded Decimals (ADR-12)."""
    response = authenticated_client.get("/api/v1/state")
    assert response.status_code == 200
    data = response.json()

    # Account checks
    account = data["account"]
    assert isinstance(account["balance"], str)
    assert isinstance(account["equity"], str)
    assert isinstance(account["drawdown_pct"], str)
    assert account["balance"] == "104850.50"
    assert account["equity"] == "105210.12"

    # Positions blotter checks
    positions = data["positions"]
    assert len(positions) == 1
    pos = positions[0]
    assert pos["symbol"] == "BTCUSDT"
    assert isinstance(pos["quantity"], str)
    assert isinstance(pos["entry_price"], str)
    assert isinstance(pos["mark_price"], str)
    assert isinstance(pos["unrealized_pnl"], str)
    assert pos["quantity"] == "0.25"
    assert pos["unrealized_pnl"] == "65.06"

    # Fleet checks
    fleet = data["fleet"]
    assert len(fleet) == 1
    assert fleet[0]["strategy_id"] == "ny_silverbullet"


def test_emergency_pause_trading(
    authenticated_client: TestClient,
    store_with_data: AtlasOperationsStore,
) -> None:
    """Founder PAUSE_TRADING with valid confirmation key."""
    payload = {
        "command": "PAUSE_TRADING",
        "confirmation_key": "CONFIRM_PAUSE_TRADING",
        "reason": "Test pause via dashboard",
    }
    response = authenticated_client.post("/api/v1/control/emergency", json=payload)
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert "FOUNDER_WEB_PAUSE" in store_with_data.paused_scopes


def test_emergency_pause_invalid_confirmation_rejected(
    authenticated_client: TestClient,
) -> None:
    """Emergency action with wrong confirmation key must fail with 400."""
    payload = {
        "command": "PAUSE_TRADING",
        "confirmation_key": "WRONG_KEY",
        "reason": "Accidental trigger",
    }
    response = authenticated_client.post("/api/v1/control/emergency", json=payload)
    assert response.status_code == 400
    assert "Invalid confirmation_key" in response.json()["detail"]


def test_emergency_flatten_all(
    authenticated_client: TestClient,
    store_with_data: AtlasOperationsStore,
) -> None:
    """Founder FLATTEN_ALL triggers emergency kill."""
    payload = {
        "command": "FLATTEN_ALL",
        "confirmation_key": "CONFIRM_FLATTEN_ALL",
        "reason": "Circuit breaker hit",
    }
    response = authenticated_client.post("/api/v1/control/emergency", json=payload)
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert store_with_data.emergency_killed is True
