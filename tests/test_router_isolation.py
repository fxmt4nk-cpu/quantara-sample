"""Unit tests verifying AccountIsolationGuard and UniversalPositionSizer wiring in AtlasRouter (Point 1)."""

from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4
import pytest

from quantara.accounts.models import AccountStatus
from quantara.accounts.registry import PERSONAL_VANTAGE_ID, PROP_5000_ID
from quantara.control.auth import AtlasRBACManager, AtlasRole, AtlasUser
from quantara.control.router import AtlasRouter
from quantara.control.store import AtlasOperationsStore, TradeRequestRecord


@pytest.fixture
def mock_router():
    rbac = MagicMock(spec=AtlasRBACManager)
    perm = MagicMock()
    perm.allowed = True
    perm.reason = "Granted"
    rbac.check_permission.return_value = perm
    audit = MagicMock()
    store = AtlasOperationsStore()
    adapter = MagicMock()
    adapter.submit_order = AsyncMock()
    ack = MagicMock()
    ack.state.value = "FILLED"
    ack.broker_order_id = "mt5_ticket_123456"
    adapter.submit_order.return_value = ack

    router = AtlasRouter(
        rbac=rbac,
        audit_logger=audit,
        store=store,
        environment="PAPER",
        adapter=adapter,
        broker_account="ACC-VANTAGE",
    )
    router.persistence = MagicMock()
    router.sync_broker_state = AsyncMock(return_value=True)
    return router


def _make_test_user():
    return AtlasUser(
        user_id=uuid4(),
        telegram_id="12345",
        username="jay_cio",
        display_name="Jay CIO",
        role=AtlasRole.SUPER_ADMIN,
    )


def _make_trade_request(
    request_id: str,
    symbol: str,
    quantity: Decimal = Decimal("1.0"),
    requested_price: Decimal = Decimal("1.1000"),
    stop_loss: Decimal | None = None,
) -> TradeRequestRecord:
    return TradeRequestRecord(
        request_id=request_id,
        requester_user_id=uuid4(),
        requester_name="AtlasQuant",
        trader="AtlasQuant",
        account="ACC-VANTAGE",
        environment="PAPER",
        venue="VANTAGE",
        symbol=symbol,
        side="LONG",
        order_type="MARKET",
        quantity=quantity,
        requested_price=requested_price,
        stop_loss=stop_loss,
        take_profit=None,
        estimated_notional=quantity * requested_price,
        estimated_risk_pct=Decimal("0.01"),
        current_exposure=Decimal("0.0"),
        status="PENDING",
    )


@pytest.mark.asyncio
async def test_router_sol_ban_rejection(mock_router):
    """Verify that any trade proposal containing SOL/USD is rejected by AtlasRouter."""
    user = _make_test_user()
    req = _make_trade_request(
        request_id="req_sol_test",
        symbol="SOL/USD",
        quantity=Decimal("10.0"),
        requested_price=Decimal("150.0"),
    )
    mock_router.store.trade_requests["req_sol_test"] = req

    resp = await mock_router._execute_approval("12345", user, "req_sol_test", None)
    assert "prohibited" in resp.text.lower()
    assert req.status == "REJECTED"
    # Ensure broker adapter was NEVER invoked
    mock_router.adapter.submit_order.assert_not_called()


@pytest.mark.asyncio
async def test_router_dynamic_position_sizing_wired(mock_router):
    """Verify that UniversalPositionSizer calculates dynamic lot size based on stop loss distance."""
    user = _make_test_user()
    # 50 pip stop on EUR/USD: 1.1050 entry, 1.1000 stop loss (0.0050 = 50 pips)
    # Personal account equity $1,000, 1% risk = $10 risk
    # 50 pips * $10/pip/lot = $500 risk per standard lot.
    # $10 / $500 = 0.02 lots.
    req = _make_trade_request(
        request_id="req_sizing_test",
        symbol="EUR/USD",
        quantity=Decimal("100.0"),  # Grossly oversized request
        requested_price=Decimal("1.1050"),
        stop_loss=Decimal("1.1000"),
    )
    mock_router.store.trade_requests["req_sizing_test"] = req

    resp = await mock_router._execute_approval("12345", user, "req_sizing_test", None)
    assert req.status == "FILLED"
    mock_router.adapter.submit_order.assert_called_once()
    approved_call = mock_router.adapter.submit_order.call_args[0][0]
    # Sizer should have safely clamped 100.0 down to exact risk-calculated lots (0.02)
    assert approved_call.intent.quantity == Decimal("0.02")
    assert approved_call.intent.account_id == PERSONAL_VANTAGE_ID


@pytest.mark.asyncio
async def test_router_isolation_guard_blocks_halted_account(mock_router):
    """Verify that AccountIsolationGuard rejects order if target account is halted."""
    user = _make_test_user()
    # Set personal account status to HALTED
    acc = mock_router.account_registry.get_by_id(PERSONAL_VANTAGE_ID)
    object.__setattr__(acc, "status", AccountStatus.HALTED)

    req = _make_trade_request(
        request_id="req_halted_test",
        symbol="EUR/USD",
        quantity=Decimal("0.01"),
        requested_price=Decimal("1.1050"),
        stop_loss=Decimal("1.1000"),
    )
    mock_router.store.trade_requests["req_halted_test"] = req

    resp = await mock_router._execute_approval("12345", user, "req_halted_test", None)
    assert "account isolation violation" in resp.text.lower()
    assert "non-tradable status" in resp.text.lower()
    assert req.status == "REJECTED"
    mock_router.adapter.submit_order.assert_not_called()
