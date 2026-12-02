"""Comprehensive tests for Atlas Secure Telegram Trading Operations Admin Panel (Phase 7)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from quantara.control import (
    AtlasAuditLogger,
    AtlasBot,
    AtlasOperationsStore,
    AtlasRBACManager,
    AtlasRole,
    AtlasRouter,
    AtlasUser,
    MockTelegramTransport,
    TradeRequestRecord,
)


@pytest.fixture
def rbac_fixture() -> tuple[AtlasRBACManager, dict[str, AtlasUser]]:
    rbac = AtlasRBACManager()
    users = {
        "super_admin": AtlasUser(
            user_id=uuid4(),
            telegram_id="1000",
            username="super_jay",
            display_name="Jay Founder",
            role=AtlasRole.SUPER_ADMIN,
        ),
        "admin": AtlasUser(
            user_id=uuid4(),
            telegram_id="2000",
            username="admin_alice",
            display_name="Alice Admin",
            role=AtlasRole.ADMIN,
        ),
        "risk_mgr": AtlasUser(
            user_id=uuid4(),
            telegram_id="3000",
            username="risk_bob",
            display_name="Bob Risk",
            role=AtlasRole.RISK_MANAGER,
        ),
        "trader": AtlasUser(
            user_id=uuid4(),
            telegram_id="4000",
            username="trader_charlie",
            display_name="Charlie Trader",
            role=AtlasRole.TRADER,
            allowed_accounts={"ACC-101"},
            allowed_symbols={"BTCUSDT"},
        ),
        "viewer": AtlasUser(
            user_id=uuid4(),
            telegram_id="5000",
            username="viewer_david",
            display_name="David Viewer",
            role=AtlasRole.VIEWER,
        ),
    }
    for u in users.values():
        rbac.register_user(u)
    return rbac, users


@pytest.fixture
def atlas_system(
    rbac_fixture: tuple[AtlasRBACManager, dict[str, AtlasUser]],
) -> tuple[AtlasRouter, AtlasOperationsStore, AtlasAuditLogger, dict[str, AtlasUser]]:
    rbac, users = rbac_fixture
    audit = AtlasAuditLogger()
    store = AtlasOperationsStore()
    router = AtlasRouter(rbac=rbac, audit_logger=audit, store=store, environment="PAPER")
    return router, store, audit, users


def test_unauthorized_user_blocked(
    atlas_system: tuple[AtlasRouter, AtlasOperationsStore, AtlasAuditLogger, dict[str, AtlasUser]],
) -> None:
    """Unregistered Telegram user receives access denied."""

    async def _test() -> None:
        router, _, audit, _ = atlas_system
        resp = await router.handle_message(telegram_user_id="9999", text="/status")
        assert "Access Denied" in resp.text
        assert "Required role" in resp.text

        # Verify audit log entry
        entries = audit.get_entries(user_id="9999")
        assert len(entries) == 1
        assert entries[0].result == "BLOCKED"

    asyncio.run(_test())


def test_revoked_user_blocked(
    atlas_system: tuple[AtlasRouter, AtlasOperationsStore, AtlasAuditLogger, dict[str, AtlasUser]],
) -> None:
    """Revoking an operator takes effect immediately."""

    async def _test() -> None:
        router, _, audit, users = atlas_system
        rbac = router.rbac
        assert rbac.revoke_user("2000") is True

        resp = await router.handle_message(telegram_user_id="2000", text="/status")
        assert "Access Denied" in resp.text

        entries = audit.get_entries(user_id="2000")
        assert len(entries) >= 1
        assert entries[0].result == "BLOCKED"

    asyncio.run(_test())


def test_role_boundaries_viewer(
    atlas_system: tuple[AtlasRouter, AtlasOperationsStore, AtlasAuditLogger, dict[str, AtlasUser]],
) -> None:
    """Viewer can view status and positions, but cannot access risk or emergency ops."""

    async def _test() -> None:
        router, _, _, users = atlas_system
        viewer_id = users["viewer"].telegram_id

        # Viewer can view status
        resp_status = await router.handle_message(telegram_user_id=viewer_id, text="/status")
        assert "System Status" in resp_status.text

        # Viewer is blocked from risk
        resp_risk = await router.handle_message(telegram_user_id=viewer_id, text="/risk")
        assert "Access Denied" in resp_risk.text

        # Viewer is blocked from emergency pause
        resp_pause = await router.handle_message(telegram_user_id=viewer_id, text="/pause")
        assert "Access Denied" in resp_pause.text

    asyncio.run(_test())


def test_trader_cannot_kill_or_pause(
    atlas_system: tuple[AtlasRouter, AtlasOperationsStore, AtlasAuditLogger, dict[str, AtlasUser]],
) -> None:
    """Trader cannot trigger pause or kill switch."""

    async def _test() -> None:
        router, _, _, users = atlas_system
        trader_id = users["trader"].telegram_id

        resp_pause = await router.handle_message(telegram_user_id=trader_id, text="/pause")
        assert "Access Denied" in resp_pause.text

        resp_kill = await router.handle_message(telegram_user_id=trader_id, text="/kill")
        assert "Access Denied" in resp_kill.text

    asyncio.run(_test())


def test_self_approval_prohibited(
    atlas_system: tuple[AtlasRouter, AtlasOperationsStore, AtlasAuditLogger, dict[str, AtlasUser]],
) -> None:
    """Requester is strictly blocked from approving their own trade request."""

    async def _test() -> None:
        router, store, audit, users = atlas_system
        admin = users["admin"]

        # Seed trade request requested by Admin
        req = TradeRequestRecord(
            request_id="REQ-101",
            requester_user_id=admin.user_id,
            requester_name=admin.display_name,
            trader="Alice",
            account="ACC-101",
            environment="PAPER",
            venue="InternalPaper",
            symbol="BTCUSDT",
            side="LONG",
            order_type="LIMIT",
            quantity=Decimal("0.5"),
            requested_price=Decimal("65000.00"),
            stop_loss=Decimal("64000.00"),
            take_profit=Decimal("67000.00"),
            estimated_notional=Decimal("32500.00"),
            estimated_risk_pct=Decimal("1.5"),
            current_exposure=Decimal("15000.00"),
            status="PENDING",
        )
        store.trade_requests[req.request_id] = req

        # Admin tries to approve own request
        resp = await router.handle_message(
            telegram_user_id=admin.telegram_id, text="/approve REQ-101"
        )
        assert "Approval Blocked" in resp.text
        assert "Self-approval is strictly forbidden" in resp.text

        # Request status must remain PENDING
        assert store.trade_requests["REQ-101"].status == "PENDING"

    asyncio.run(_test())


def test_valid_approval_workflow(
    atlas_system: tuple[AtlasRouter, AtlasOperationsStore, AtlasAuditLogger, dict[str, AtlasUser]],
) -> None:
    """Risk Manager approves trade requested by Trader."""

    async def _test() -> None:
        router, store, audit, users = atlas_system
        trader = users["trader"]
        risk_mgr = users["risk_mgr"]

        req = TradeRequestRecord(
            request_id="REQ-102",
            requester_user_id=trader.user_id,
            requester_name=trader.display_name,
            trader="Charlie",
            account="ACC-101",
            environment="PAPER",
            venue="InternalPaper",
            symbol="BTCUSDT",
            side="LONG",
            order_type="LIMIT",
            quantity=Decimal("0.2"),
            requested_price=Decimal("65000.00"),
            stop_loss=Decimal("64000.00"),
            take_profit=Decimal("67000.00"),
            estimated_notional=Decimal("13000.00"),
            estimated_risk_pct=Decimal("1.2"),
            current_exposure=Decimal("10000.00"),
            status="PENDING",
        )
        store.trade_requests[req.request_id] = req

        # Risk manager approves
        resp = await router.handle_message(
            telegram_user_id=risk_mgr.telegram_id, text="/approve REQ-102"
        )
        assert "Approval Recorded" in resp.text
        assert "Action ID" in resp.text

        assert store.trade_requests["REQ-102"].status == "APPROVED"
        assert store.trade_requests["REQ-102"].admin_approval == "APPROVED"

        # Position added to store
        assert any(
            p.symbol == "BTCUSDT" and p.quantity == Decimal("0.2") for p in store.positions.values()
        )

    asyncio.run(_test())


def test_expired_trade_request_blocked(
    atlas_system: tuple[AtlasRouter, AtlasOperationsStore, AtlasAuditLogger, dict[str, AtlasUser]],
) -> None:
    """Approval of an expired request fails closed."""

    async def _test() -> None:
        router, store, _, users = atlas_system
        risk_mgr = users["risk_mgr"]

        req = TradeRequestRecord(
            request_id="REQ-103",
            requester_user_id=uuid4(),
            requester_name="Algo",
            trader="Algo",
            account="ACC-101",
            environment="PAPER",
            venue="InternalPaper",
            symbol="ETHUSDT",
            side="LONG",
            order_type="MARKET",
            quantity=Decimal("1.0"),
            requested_price=Decimal("2600.00"),
            stop_loss=None,
            take_profit=None,
            estimated_notional=Decimal("2600.00"),
            estimated_risk_pct=Decimal("0.5"),
            current_exposure=Decimal("5000.00"),
            status="PENDING",
            expires_at=datetime.now(UTC) - timedelta(seconds=10),  # expired
        )
        store.trade_requests[req.request_id] = req

        resp = await router.handle_message(
            telegram_user_id=risk_mgr.telegram_id, text="/approve REQ-103"
        )
        assert "Approval Blocked" in resp.text
        assert "expired" in resp.text.lower()

    asyncio.run(_test())


def test_duplicate_approval_blocked(
    atlas_system: tuple[AtlasRouter, AtlasOperationsStore, AtlasAuditLogger, dict[str, AtlasUser]],
) -> None:
    """Approving an already approved trade fails closed."""

    async def _test() -> None:
        router, store, _, users = atlas_system
        risk_mgr = users["risk_mgr"]

        req = TradeRequestRecord(
            request_id="REQ-104",
            requester_user_id=uuid4(),
            requester_name="Algo",
            trader="Algo",
            account="ACC-101",
            environment="PAPER",
            venue="InternalPaper",
            symbol="BTCUSDT",
            side="LONG",
            order_type="LIMIT",
            quantity=Decimal("0.1"),
            requested_price=Decimal("65000.00"),
            stop_loss=None,
            take_profit=None,
            estimated_notional=Decimal("6500.00"),
            estimated_risk_pct=Decimal("0.5"),
            current_exposure=Decimal("0.00"),
            status="APPROVED",  # already approved
        )
        store.trade_requests[req.request_id] = req

        resp = await router.handle_message(
            telegram_user_id=risk_mgr.telegram_id, text="/approve REQ-104"
        )
        assert "Approval Blocked" in resp.text
        assert "Already processed" in resp.text

    asyncio.run(_test())


def test_emergency_pause_and_resume_flow(
    atlas_system: tuple[AtlasRouter, AtlasOperationsStore, AtlasAuditLogger, dict[str, AtlasUser]],
) -> None:
    """Admin triggers pause with confirmation, blocks new trades, then resumes."""

    async def _test() -> None:
        router, store, audit, users = atlas_system
        admin = users["admin"]

        # 1. Initiate pause
        resp_init = await router.handle_message(
            telegram_user_id=admin.telegram_id, text="/pause system"
        )
        assert "Confirm Trading Pause" in resp_init.text
        assert resp_init.reply_markup is not None

        # 2. Confirm pause via callback
        resp_conf = await router.handle_callback(
            telegram_user_id=admin.telegram_id,
            callback_data="cmd:do_pause:system",
            callback_id="cb_pause_1",
        )
        assert "Trading Paused" in resp_conf.text
        assert "system" in store.paused_scopes

        # 3. New approvals blocked while paused
        req = TradeRequestRecord(
            request_id="REQ-105",
            requester_user_id=uuid4(),
            requester_name="Algo",
            trader="Algo",
            account="ACC-101",
            environment="PAPER",
            venue="InternalPaper",
            symbol="BTCUSDT",
            side="LONG",
            order_type="LIMIT",
            quantity=Decimal("0.1"),
            requested_price=Decimal("65000.00"),
            stop_loss=None,
            take_profit=None,
            estimated_notional=Decimal("6500.00"),
            estimated_risk_pct=Decimal("0.5"),
            current_exposure=Decimal("0.00"),
            status="PENDING",
        )
        store.trade_requests[req.request_id] = req
        resp_appr = await router.handle_message(
            telegram_user_id=admin.telegram_id, text="/approve REQ-105"
        )
        assert "Approval Blocked" in resp_appr.text
        assert "paused" in resp_appr.text.lower()

        # 4. Resume system
        resp_res = await router.handle_callback(
            telegram_user_id=admin.telegram_id,
            callback_data="cmd:do_resume:system",
            callback_id="cb_res_1",
        )
        assert "Trading Resumed" in resp_res.text
        assert "system" not in store.paused_scopes

    asyncio.run(_test())


def test_emergency_kill_switch_critical_action(
    atlas_system: tuple[AtlasRouter, AtlasOperationsStore, AtlasAuditLogger, dict[str, AtlasUser]],
) -> None:
    """Only Super Admin can execute EMERGENCY STOP."""

    async def _test() -> None:
        router, store, audit, users = atlas_system
        admin = users["admin"]
        super_admin = users["super_admin"]

        # Admin tries to kill -> Denied
        resp_deny = await router.handle_callback(
            telegram_user_id=admin.telegram_id,
            callback_data="cmd:do_kill:system",
            callback_id="cb_kill_admin",
        )
        assert "Access Denied" in resp_deny.text
        assert store.emergency_killed is False

        # Super Admin kills -> Confirmed
        resp_kill = await router.handle_callback(
            telegram_user_id=super_admin.telegram_id,
            callback_data="cmd:do_kill:system",
            callback_id="cb_kill_super",
        )
        assert "Emergency Stop Activated" in resp_kill.text
        assert store.emergency_killed is True

        # Audit log recorded incident
        entries = audit.get_entries(action="EMERGENCY_KILL")
        assert len(entries) == 1
        assert entries[0].result == "SUCCESS"
        assert entries[0].incident_id is not None

    asyncio.run(_test())


def test_pagination_and_audit_export(
    atlas_system: tuple[AtlasRouter, AtlasOperationsStore, AtlasAuditLogger, dict[str, AtlasUser]],
) -> None:
    """Audit log pagination works cleanly."""

    async def _test() -> None:
        router, _, audit, users = atlas_system
        admin = users["admin"]

        # Log 10 actions
        for i in range(10):
            audit.log(
                telegram_user_id=admin.telegram_id,
                role=admin.role.value,
                action=f"ACTION_{i}",
                target="test",
                result="SUCCESS",
            )

        # Page 1
        resp_p1 = await router.handle_callback(
            telegram_user_id=admin.telegram_id,
            callback_data="cmd:audit_page:1",
            callback_id="cb_p1",
        )
        assert "Audit Log" in resp_p1.text
        assert resp_p1.reply_markup is not None

        # Page 2
        resp_p2 = await router.handle_callback(
            telegram_user_id=admin.telegram_id,
            callback_data="cmd:audit_page:2",
            callback_id="cb_p2",
        )
        assert "Audit Log" in resp_p2.text

    asyncio.run(_test())


def test_bot_long_polling_mock_dispatch(
    atlas_system: tuple[AtlasRouter, AtlasOperationsStore, AtlasAuditLogger, dict[str, AtlasUser]],
) -> None:
    """AtlasBot pulls update from mock transport and executes router."""

    async def _test() -> None:
        router, _, _, users = atlas_system
        transport = MockTelegramTransport()
        bot = AtlasBot(transport=transport, router=router)

        # Prepare an update in transport
        transport.mock_updates = [
            {
                "update_id": 100,
                "message": {
                    "message_id": 1,
                    "chat": {"id": 1000},
                    "from": {"id": 1000, "username": "super_jay"},
                    "text": "/status",
                },
            }
        ]

        # Process single update
        await bot._process_update(transport.mock_updates[0])

        # Verify response sent back to mock transport
        assert len(transport.sent_messages) == 1
        assert "System Status" in transport.sent_messages[0].text
        assert transport.sent_messages[0].chat_id == "1000"

    asyncio.run(_test())


def test_home_and_help_commands(
    atlas_system: tuple[AtlasRouter, AtlasOperationsStore, AtlasAuditLogger, dict[str, AtlasUser]],
) -> None:
    """Verify /home, /help, and nav:home navigation routing and inline keyboards."""

    async def _test() -> None:
        router, _, _, users = atlas_system
        super_jay = users["super_admin"]

        # 1. /home command returns dashboard start view with buttons
        resp_home = await router.handle_message(
            telegram_user_id=super_jay.telegram_id,
            text="/home",
        )
        assert "Atlas Trading Operations" in resp_home.text
        assert resp_home.reply_markup is not None
        assert "inline_keyboard" in resp_home.reply_markup

        # 2. /help command returns command reference and navigation buttons
        resp_help = await router.handle_message(
            telegram_user_id=super_jay.telegram_id,
            text="/help",
        )
        assert "Atlas Command Reference" in resp_help.text
        assert "• /home" in resp_help.text
        assert resp_help.reply_markup is not None
        assert "inline_keyboard" in resp_help.reply_markup
        buttons = resp_help.reply_markup["inline_keyboard"][0]
        assert any(b["callback_data"] == "nav:home" for b in buttons)

        # 3. nav:home callback routes to /home
        resp_cb = await router.handle_callback(
            telegram_user_id=super_jay.telegram_id,
            callback_data="nav:home",
            callback_id="cb_home_1",
        )
        assert "Atlas Trading Operations" in resp_cb.text
        assert resp_cb.reply_markup is not None

    asyncio.run(_test())


def test_auto_command_and_toggles(
    atlas_system: tuple[AtlasRouter, AtlasOperationsStore, AtlasAuditLogger, dict[str, AtlasUser]],
) -> None:
    """Verify /auto warning, status display, ON/OFF buttons, and RBAC restriction."""

    async def _test() -> None:
        router, store, audit, users = atlas_system
        super_jay = users["super_admin"]
        viewer = users["viewer"]

        # 1. Viewer is blocked from /auto
        resp_viewer = await router.handle_message(
            telegram_user_id=viewer.telegram_id,
            text="/auto",
        )
        assert "Access Denied" in resp_viewer.text

        # 2. Super Admin views /auto with financial risk warning and initial Idle status
        assert store.auto_accept_mode is False
        resp_auto = await router.handle_message(
            telegram_user_id=super_jay.telegram_id,
            text="/auto",
        )
        assert "FINANCIAL RISK WARNING" in resp_auto.text
        assert "Auto-Pilot" in resp_auto.text
        assert "Current status: Idle" in resp_auto.text
        assert resp_auto.reply_markup is not None
        assert "inline_keyboard" in resp_auto.reply_markup

        # Check buttons: ON and OFF
        kb_buttons = resp_auto.reply_markup["inline_keyboard"][0]
        assert any(
            b["text"] == "ON" and b["callback_data"] == "cmd:auto_mode:on" for b in kb_buttons
        )
        assert any(
            b["text"] == "OFF" and b["callback_data"] == "cmd:auto_mode:off" for b in kb_buttons
        )

        # 3. Toggle ON via callback
        resp_on = await router.handle_callback(
            telegram_user_id=super_jay.telegram_id,
            callback_data="cmd:auto_mode:on",
            callback_id="cb_auto_on",
        )
        assert store.auto_accept_mode is True
        assert "Current status: Enforced" in resp_on.text

        # 4. Toggle OFF via callback
        resp_off = await router.handle_callback(
            telegram_user_id=super_jay.telegram_id,
            callback_data="cmd:auto_mode:off",
            callback_id="cb_auto_off",
        )
        assert store.auto_accept_mode is False
        assert "Current status: Idle" in resp_off.text

        # 5. nav:auto callback routes to /auto
        resp_nav = await router.handle_callback(
            telegram_user_id=super_jay.telegram_id,
            callback_data="nav:auto",
            callback_id="cb_auto_nav",
        )
        assert "FINANCIAL RISK WARNING" in resp_nav.text
        assert "Current status: Idle" in resp_nav.text

    asyncio.run(_test())


def test_atlas_router_approval_with_mt5_adapter(
    rbac_fixture: tuple[AtlasRBACManager, dict[str, AtlasUser]],
) -> None:
    rbac, users = rbac_fixture
    audit = AtlasAuditLogger()
    store = AtlasOperationsStore()
    super_jay = users["super_admin"]

    from quantara.cerberus.adapters.mt5 import MetaTrader5Adapter, MockMT5Transport

    mock_transport = MockMT5Transport()
    adapter = MetaTrader5Adapter(transport=mock_transport)

    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    persist_context = Mock()
    persistence = SimpleNamespace(
        reconcile_mt5_positions=AsyncMock(return_value=[]),
        persist_mt5_order_context=persist_context,
    )

    router = AtlasRouter(
        rbac=rbac,
        audit_logger=audit,
        store=store,
        environment="VANTAGE_MT5",
        adapter=adapter,
        persistence=persistence,
    )

    async def _test() -> None:
        req = TradeRequestRecord(
            request_id="REQ-999",
            requester_user_id=uuid4(),
            requester_name="Vantage MT5 Strategy",
            trader="Jay",
            account="ACC-101",
            environment="VANTAGE_MT5",
            venue="Vantage Markets",
            symbol="BTCUSDT",
            side="BUY",
            order_type="MARKET",
            quantity=Decimal("0.01"),
            requested_price=Decimal("65000.00"),
            stop_loss=Decimal("64000.00"),
            take_profit=Decimal("67000.00"),
            estimated_notional=Decimal("650.00"),
            estimated_risk_pct=Decimal("0.5"),
            current_exposure=Decimal("0.00"),
            risk_check_result="PASSED",
            status="PENDING",
            decision_reason="Closed-bar EMA rule confirmed",
            requested_at=datetime.now(UTC),
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )
        store.trade_requests["REQ-999"] = req

        # Approve trade via Telegram callback
        resp = await router.handle_callback(
            telegram_user_id=super_jay.telegram_id,
            callback_data="cmd:do_approve:REQ-999",
            callback_id="cb_mt5_approve",
        )

        assert req.status == "FILLED"
        assert req.execution_id.startswith("MT5-")
        assert "MT5-" in resp.text
        assert len(mock_transport.orders) == 1
        persist_context.assert_called_once()
        assert persist_context.call_args.kwargs["strategy_id"] == req.requester_name
        assert (
            persist_context.call_args.kwargs["decision_reason"] == "Closed-bar EMA rule confirmed"
        )
        assert not any(p.startswith("POS-") for p in store.positions)

    asyncio.run(_test())


def test_accounts_view_and_navigation(
    rbac_fixture: tuple[AtlasRBACManager, dict[str, AtlasUser]],
) -> None:
    rbac, users = rbac_fixture
    audit = AtlasAuditLogger()
    store = AtlasOperationsStore()
    super_jay = users["super_admin"]

    router = AtlasRouter(
        rbac=rbac,
        audit_logger=audit,
        store=store,
        environment="PAPER",
    )

    async def _test() -> None:
        # 1. Text command /accounts
        resp = await router.handle_message(
            telegram_user_id=super_jay.telegram_id,
            text="/accounts",
        )
        assert "💼 Accounts & Balances" in resp.text
        assert "Vantage Markets MT5" in resp.text
        assert f"Balance: ${store.accounts['ACC-VANTAGE'].balance:,.2f} USD" in resp.text
        assert "Floating P&L: $0.00 USD" in resp.text
        assert "ACC-101" not in resp.text
        assert resp.reply_markup is not None

        # 2. Inline callback nav:accounts
        resp_cb = await router.handle_callback(
            telegram_user_id=super_jay.telegram_id,
            callback_data="nav:accounts",
            callback_id="cb_acc_nav",
        )
        assert "💼 Accounts & Balances" in resp_cb.text
        assert f"Balance: ${store.accounts['ACC-VANTAGE'].balance:,.2f} USD" in resp_cb.text
        assert "ACC-101" not in resp_cb.text

    asyncio.run(_test())
