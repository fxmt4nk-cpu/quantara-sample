"""Offline daemon integration checks, without constructing the private vault."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from quantara.control import AtlasOperationsStore, TradeRequestRecord
from quantara.trading.daemon import QuantaraDaemon


@pytest.mark.parametrize(
    "paused,killed,synced", [(True, False, True), (False, True, True), (False, False, False)]
)
def test_protection_and_reconciliation_continue_when_entries_blocked(
    monkeypatch, paused, killed, synced
):
    daemon = QuantaraDaemon.__new__(QuantaraDaemon)
    daemon.vault = SimpleNamespace(
        authorized_founder_tg_id=SimpleNamespace(get_secret_value=lambda: "test-user")
    )
    daemon.symbols = ["XAUUSD"]
    daemon.store = AtlasOperationsStore()
    daemon.store.paused_scopes = {"system"} if paused else set()
    daemon.store.emergency_killed = killed
    daemon.router = SimpleNamespace(sync_broker_state=AsyncMock(return_value=synced))
    daemon.adapter = SimpleNamespace(manage_stops=AsyncMock(return_value=[]))
    daemon.running = True

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    async def sleep(seconds):
        if seconds != 5:
            daemon.running = False

    monkeypatch.setattr("quantara.trading.daemon.aiohttp.ClientSession", Session)
    monkeypatch.setattr("quantara.trading.daemon.asyncio.sleep", sleep)
    asyncio.run(daemon.run_strategy_feed())
    assert daemon.router.sync_broker_state.await_count == 2
    daemon.adapter.manage_stops.assert_awaited_once()


def trade_request():
    return TradeRequestRecord(
        request_id="REQ-test",
        requester_user_id=uuid4(),
        requester_name="Trend",
        trader="test",
        account="ACC-VANTAGE",
        environment="MT5",
        venue="test",
        symbol="EURUSD",
        side="BUY",
        order_type="MARKET",
        quantity=Decimal("0.02"),
        requested_price=Decimal("1.1"),
        stop_loss=Decimal("1.0995"),
        take_profit=Decimal("1.102"),
        estimated_notional=Decimal("2200"),
        estimated_risk_pct=Decimal("1"),
        current_exposure=Decimal("0"),
        risk_check_result="PASSED",
        status="PENDING",
        requested_at=datetime.now(UTC),
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )


def test_daemon_evaluates_closed_m5_and_m15_from_mt5(monkeypatch):
    daemon = QuantaraDaemon.__new__(QuantaraDaemon)
    daemon.vault = SimpleNamespace(
        authorized_founder_tg_id=SimpleNamespace(get_secret_value=lambda: "test-user")
    )
    daemon.symbols, daemon.timeframes = ["XAUUSD"], (5, 15)
    daemon.evaluators = {
        (s, m): SimpleNamespace(evaluate=Mock(return_value=[]))
        for s in daemon.symbols
        for m in daemon.timeframes
    }
    daemon.store = AtlasOperationsStore()
    daemon.router = SimpleNamespace(sync_broker_state=AsyncMock(return_value=True))
    minute = int(datetime.now(UTC).timestamp() * 1000) // 60_000 * 60_000
    candles = [
        [minute - i * 60_000, "2000", "2001", "1999", "2000", "1", minute - i * 60_000 + 59_999]
        for i in range(750, 0, -1)
    ]
    daemon.adapter = SimpleNamespace(
        manage_stops=AsyncMock(return_value=[]), fetch_candles=AsyncMock(return_value=candles)
    )
    daemon._broker_calibrated = True
    daemon.mtm_engine = SimpleNamespace(
        update_mark_price=Mock(),
        mark_positions=Mock(
            return_value=SimpleNamespace(
                equity=100, peak_equity=100, drawdown_pct=Decimal(0), is_drawdown_breached=False
            )
        ),
    )
    daemon.fortress_config = SimpleNamespace(max_drawdown_pct=Decimal(".1"))
    daemon.persistence = SimpleNamespace(update_positions_mtm=Mock())
    daemon.running = True
    daemon._realized_vols = {}
    daemon.news_guard = SimpleNamespace(is_blackout=lambda sym, dt=None: (False, None))
    daemon.risk_parity = None
    daemon.sentiment_engine = SimpleNamespace(
        get_position_multiplier=lambda sym, side: Decimal("1.0")
    )

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    async def sleep(seconds):
        if seconds != 5:
            daemon.running = False

    monkeypatch.setattr("quantara.trading.daemon.aiohttp.ClientSession", Session)
    monkeypatch.setattr("quantara.trading.daemon.asyncio.sleep", sleep)
    asyncio.run(daemon.run_strategy_feed())
    daemon.adapter.fetch_candles.assert_awaited_once_with("XAUUSD", count=750)
    for minutes in daemon.timeframes:
        evaluator = daemon.evaluators["XAUUSD", minutes].evaluate
        evaluator.assert_called_once()
        bars = evaluator.call_args.args[0]
        assert len(bars) >= 49
        assert all(b[6] - b[0] == minutes * 60_000 - 1 for b in bars)
        assert bars[-1][6] < minute


@pytest.mark.parametrize("outcome", ["rejected", "unknown", "exception", "filled"])
def test_broker_approval_never_fabricates_paper_fills(outcome):
    from quantara.cerberus.adapters.protocol import BrokerOrderState
    from quantara.control import AtlasAuditLogger, AtlasRBACManager, AtlasRole, AtlasUser
    from quantara.control.router import AtlasRouter

    rbac = AtlasRBACManager()
    user = AtlasUser(uuid4(), "operator", "operator", "Operator", AtlasRole.SUPER_ADMIN)
    rbac.register_user(user)
    store = AtlasOperationsStore()
    req = trade_request()
    store.trade_requests[req.request_id] = req
    adapter = SimpleNamespace(submit_order=AsyncMock())
    if outcome == "exception":
        adapter.submit_order.side_effect = TimeoutError("test")
    else:
        adapter.submit_order.return_value = SimpleNamespace(
            state=BrokerOrderState(outcome),
            broker_order_id="mt5_ticket_42",
            client_order_id="mt5-client-42",
        )
    persistence = SimpleNamespace(
        persist_execution=Mock(),
        persist_mt5_order_context=Mock(),
    )
    router = AtlasRouter(rbac, AtlasAuditLogger(), store, adapter=adapter, persistence=persistence)
    router.sync_broker_state = AsyncMock(return_value=True)
    router._micro_live = True
    response = asyncio.run(router._process_approval("operator", user, req.request_id, None))
    assert req.status == ("UNKNOWN" if outcome == "exception" else outcome.upper())
    assert req.quantity == Decimal("0.01")
    assert "Paper" not in response.text
    persistence.persist_execution.assert_not_called()
    assert bool(store.paused_scopes) == (outcome in {"unknown", "exception"})
    count = adapter.submit_order.await_count
    asyncio.run(router._process_approval("operator", user, req.request_id, None))
    assert adapter.submit_order.await_count == count


def test_position_exit_event_and_view():
    from quantara.control import AtlasAuditLogger, AtlasRBACManager
    from quantara.control.router import AtlasRouter
    from quantara.control.views import AtlasViewFormatter

    rbac = AtlasRBACManager()
    store = AtlasOperationsStore()
    adapter = SimpleNamespace(
        fetch_positions_raw=AsyncMock(),
        fetch_deals=AsyncMock(),
    )
    persistence = SimpleNamespace(
        reconcile_mt5_positions=AsyncMock(side_effect=lambda a, p, *args, **kw: p)
    )
    router = AtlasRouter(rbac, AtlasAuditLogger(), store, adapter=adapter, persistence=persistence)

    # Initial sync establishes baseline (ticket 100 open)
    adapter.fetch_positions_raw.return_value = [
        {
            "ticket": 100,
            "symbol": "BTCUSD",
            "type": "BUY",
            "volume": 0.05,
            "price_open": 80000.0,
            "price_current": 81000.0,
            "profit": 50.0,
        }
    ]
    asyncio.run(router.sync_broker_state())
    assert "MT5-100" in store.positions
    assert router.pop_exit_events() == []

    # Second sync: position 100 is closed!
    adapter.fetch_positions_raw.return_value = []
    adapter.fetch_deals.return_value = [
        {"position_id": 100, "ticket": 501, "entry": 0, "price": 80000.0, "volume": 0.05},
        {
            "position_id": 100,
            "ticket": 502,
            "entry": 1,
            "price": 81200.0,
            "volume": 0.05,
            "profit": 60.0,
            "commission": -1.5,
            "swap": -0.5,
            "fee": 0.0,
            "comment": "[tp] take profit hit",
            "time_msc": 1729780000000,
        },
    ]

    asyncio.run(router.sync_broker_state())
    assert "MT5-100" not in store.positions
    exits = router.pop_exit_events()
    assert len(exits) == 1
    ev = exits[0]
    assert ev.ticket == 100
    assert ev.symbol == "BTCUSD"
    assert ev.exit_price == Decimal("81200.0")
    assert ev.gross_pnl == Decimal("60.0")
    assert ev.net_pnl == Decimal("58.0")
    assert "Take Profit" in ev.trigger_reason

    # Verify view card format
    card = AtlasViewFormatter.position_closed_view(ev, balance=Decimal("1058.00"))
    assert "POSITION CLOSED" in card
    assert "MT5 #100" in card
    assert "$58.00" in card
    assert "$1,058.00" in card


def test_daemon_run_position_monitor():
    from quantara.control.store import PositionExitEvent

    daemon = QuantaraDaemon.__new__(QuantaraDaemon)
    daemon.vault = SimpleNamespace(
        authorized_founder_tg_id=SimpleNamespace(get_secret_value=lambda: "999888")
    )
    daemon.store = AtlasOperationsStore()
    daemon.admin_transport = SimpleNamespace(send_message=AsyncMock())

    exit_ev = PositionExitEvent(
        ticket=200,
        symbol="EURUSD",
        side="SHORT",
        quantity=Decimal("0.10"),
        entry_price=Decimal("1.10000"),
        exit_price=Decimal("1.09500"),
        gross_pnl=Decimal("50.00"),
        net_pnl=Decimal("49.00"),
        fee_total=Decimal("1.00"),
        trigger_reason="🎯 Take Profit Hit",
        closed_at=datetime.now(UTC),
    )
    daemon.router = SimpleNamespace(
        sync_broker_state=AsyncMock(return_value=True),
        pop_exit_events=Mock(side_effect=[[exit_ev], []]),
    )
    daemon.adapter = SimpleNamespace(
        manage_stops=AsyncMock(
            return_value=[{"ticket": 300, "stop_loss": 1.10000, "result": {"retcode": 10009}}]
        )
    )
    daemon.running = True

    async def fake_sleep(seconds):
        daemon.running = False

    import unittest.mock

    mock_discord = Mock()
    with unittest.mock.patch("asyncio.sleep", fake_sleep), unittest.mock.patch(
        "quantara.trading.daemon.get_discord_transport", return_value=mock_discord
    ):
        asyncio.run(daemon.run_position_monitor())

    assert daemon.admin_transport.send_message.await_count == 2
    calls = daemon.admin_transport.send_message.call_args_list
    assert calls[0].kwargs["chat_id"] == "999888"
    assert "POSITION CLOSED" in calls[0].kwargs["text"]
    assert "PROTECTION UPDATED" in calls[1].kwargs["text"]

    # Verify routing to dedicated alerts channel when configured
    daemon.alerts_channel_id = "-1003597554842"
    daemon.running = True
    daemon.router.pop_exit_events = Mock(side_effect=[[exit_ev], []])
    with unittest.mock.patch("asyncio.sleep", fake_sleep), unittest.mock.patch(
        "quantara.trading.daemon.get_discord_transport", return_value=mock_discord
    ):
        asyncio.run(daemon.run_position_monitor())
    new_calls = daemon.admin_transport.send_message.call_args_list
    assert new_calls[-2].kwargs["chat_id"] == "-1003597554842"
    assert "POSITION CLOSED" in new_calls[-2].kwargs["text"]


def test_trade_executed_view_formatting() -> None:
    from uuid import uuid4

    from quantara.control.store import TradeRequestRecord
    from quantara.control.views import AtlasViewFormatter

    req = TradeRequestRecord(
        request_id="REQ-TEST1234",
        requester_user_id=uuid4(),
        requester_name="Bollinger Band Re-entry [M5]",
        trader="Quantara Algo Engine",
        account="ACC-VANTAGE",
        environment="PRODUCTION",
        venue="Vantage Markets",
        symbol="SOLUSD",
        side="BUY",
        order_type="MARKET",
        quantity=Decimal("0.2"),
        requested_price=Decimal("100.00"),
        stop_loss=Decimal("99.50"),
        take_profit=Decimal("101.50"),
        estimated_notional=Decimal("200.00"),
        estimated_risk_pct=Decimal("0.1"),
        current_exposure=Decimal("200.00"),
        execution_id="MT5-2237256343",
        status="FILLED",
    )

    card = AtlasViewFormatter.trade_executed_view(req, balance=Decimal("865.52"), is_auto=True)
    assert "AUTO-PILOT EXECUTED TRADE" in card
    assert "MT5-2237256343" in card
    assert "SOLUSD" in card
    assert "BUY" in card
    assert "0.2" in card
    assert "$100.00" in card
    assert "$101.50" in card
    assert "$99.50" in card
    assert "1 : 3.00" in card
    # Expected profit: (101.50 - 100.00) * 10 * 0.2 = $3.00
    assert "+$3.00" in card
    # Expected loss: (100.00 - 99.50) * 10 * 0.2 = $1.00
    assert "-$1.00" in card
    assert "$865.52" in card


def test_daemon_broadcasts_executed_trades_to_channel() -> None:
    import unittest.mock
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from uuid import uuid4

    from quantara.control.store import AtlasOperationsStore, TradeRequestRecord
    from quantara.trading.daemon import QuantaraDaemon

    daemon = QuantaraDaemon.__new__(QuantaraDaemon)
    daemon.vault = SimpleNamespace(
        authorized_founder_tg_id=SimpleNamespace(get_secret_value=lambda: "100000000")
    )
    daemon.alerts_channel_id = "-1003597554842"
    daemon.store = AtlasOperationsStore()
    daemon.admin_transport = SimpleNamespace(send_message=AsyncMock())

    exec_req = TradeRequestRecord(
        request_id="REQ-EXEC1",
        requester_user_id=uuid4(),
        requester_name="Trend Donchian [M15]",
        trader="Operator",
        account="ACC-VANTAGE",
        environment="PRODUCTION",
        venue="Vantage Markets",
        symbol="BTCUSD",
        side="BUY",
        order_type="MARKET",
        quantity=Decimal("0.02"),
        requested_price=Decimal("80000.00"),
        stop_loss=Decimal("79500.00"),
        take_profit=Decimal("81500.00"),
        estimated_notional=Decimal("1600.00"),
        estimated_risk_pct=Decimal("1.0"),
        current_exposure=Decimal("1600.00"),
        execution_id="MT5-998877",
        status="FILLED",
    )

    daemon.router = SimpleNamespace(
        sync_broker_state=AsyncMock(return_value=True),
        pop_exit_events=Mock(return_value=[]),
        pop_execution_events=Mock(side_effect=[[exec_req], []]),
    )
    daemon.adapter = SimpleNamespace(manage_stops=AsyncMock(return_value=[]))
    daemon.running = True

    async def fake_sleep(seconds):
        daemon.running = False

    with unittest.mock.patch("asyncio.sleep", fake_sleep), unittest.mock.patch(
        "quantara.trading.daemon.get_discord_transport", return_value=Mock()
    ):
        asyncio.run(daemon.run_position_monitor())

    # Should send to both alerts channel (-1003597554842) and founder DM (100000000)
    chat_ids = [
        call.kwargs["chat_id"] for call in daemon.admin_transport.send_message.call_args_list
    ]
    assert "-1003597554842" in chat_ids
    assert "100000000" in chat_ids

    sent_text = daemon.admin_transport.send_message.call_args_list[0].kwargs["text"]
    assert "TRADE EXECUTED" in sent_text
    assert "BTCUSD" in sent_text
    assert "1 : 3.00" in sent_text
    # sl_dist = 500, contract = 1, qty = 0.02 -> expected loss = $10.00
    assert "-$10.00" in sent_text
    # tp_dist = 1500, contract = 1, qty = 0.02 -> expected profit = $30.00
    assert "+$30.00" in sent_text


def test_performance_analytics_and_view_periods() -> None:
    from datetime import UTC, datetime, timedelta
    from decimal import Decimal

    from quantara.control.store import AccountProfile, AtlasOperationsStore
    from quantara.control.views import AtlasViewFormatter

    store = AtlasOperationsStore()
    store.accounts["ACC-VANTAGE"] = AccountProfile(
        account_id="ACC-VANTAGE",
        name="Vantage Markets MT5 (10000000)",
        environment="LIVE_DEMO",
        balance=Decimal("866.67"),
        equity=Decimal("866.67"),
        margin_available=Decimal("866.67"),
    )
    store.starting_equity = Decimal("889.25")
    store.peak_equity = Decimal("889.25")

    now = datetime.now(UTC)
    yesterday = now - timedelta(days=1)

    # 1 trade yesterday (-$11.66) and 2 trades today (+$4.83, +$0.86)
    store.closed_trades = [
        {
            "ticket": 101,
            "symbol": "SOLUSD",
            "volume": "2.2",
            "realized_pnl": "-11.66",
            "closed_at": yesterday,
        },
        {
            "ticket": 102,
            "symbol": "SOLUSD",
            "volume": "2.1",
            "realized_pnl": "4.83",
            "closed_at": now,
        },
        {
            "ticket": 103,
            "symbol": "ETHUSD",
            "volume": "0.09",
            "realized_pnl": "0.86",
            "closed_at": now,
        },
    ]

    # Test "today" filter
    perf_today = store.get_performance("today")
    assert perf_today.trades_count == 2
    assert perf_today.realized_pnl == Decimal("5.69")
    assert perf_today.win_rate_pct == Decimal("100.0")
    assert perf_today.starting_equity == Decimal("860.98")  # 866.67 - 5.69
    assert perf_today.return_pct == Decimal("0.66")  # (5.69 / 860.98) * 100

    # View formatting
    text_today, buttons_today = AtlasViewFormatter.performance_view(perf_today)
    assert "<b>TODAY</b>" in text_today
    assert "+$5.69" in text_today
    assert "100.0%" in text_today
    assert "Closed Trades</b>: 2" in text_today

    # Test "week" / "all" filter
    perf_all = store.get_performance("all")
    assert perf_all.trades_count == 3
    assert perf_all.realized_pnl == Decimal("-5.97")  # -11.66 + 4.83 + 0.86
    assert perf_all.win_rate_pct == Decimal("66.7")
    assert perf_all.starting_equity == Decimal("889.25")

    text_all, _ = AtlasViewFormatter.performance_view(perf_all)
    assert "-$5.97" in text_all
    assert "66.7%" in text_all
    assert "Closed Trades</b>: 3" in text_all


def test_symbol_price_step_forex_and_crypto():
    from quantara.trading.daemon import get_symbol_price_step

    assert get_symbol_price_step("EURUSD") == Decimal("0.00001")
    assert get_symbol_price_step("GBPUSD") == Decimal("0.00001")
    assert get_symbol_price_step("USDJPY") == Decimal("0.001")
    assert get_symbol_price_step("BTCUSDT") == Decimal("0.01")
    assert get_symbol_price_step("ETHUSD") == Decimal("0.01")
    assert get_symbol_price_step("XAUUSD") == Decimal("0.01")

    # Verify pip calculation retains 5 decimal places for EURUSD
    entry = Decimal("1.12134")
    sl_dist = Decimal("0.00060")
    tp_dist = Decimal("0.00120")
    step = get_symbol_price_step("EURUSD")
    anchored_sl = (entry - sl_dist).quantize(step)
    anchored_tp = (entry + tp_dist).quantize(step)
    assert anchored_sl == Decimal("1.12074")
    assert anchored_tp == Decimal("1.12254")
    assert anchored_sl < entry < anchored_tp
