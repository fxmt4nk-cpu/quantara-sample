"""Offline bridge/adapter protection checks. Never initialize a real terminal."""

import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from quantara.cerberus.adapters.mt5 import HttpMT5Transport, MetaTrader5Adapter, MockMT5Transport
from quantara.fortress.stop_manager import atr, initial_risk, propose_stop


def record(**values):
    return SimpleNamespace(**values, _asdict=lambda: values.copy())


@pytest.fixture
def bridge(monkeypatch):
    pos = record(ticket=42, identifier=42, symbol="TEST", type=0, sl=90.0, tp=140.0)
    info = record(
        point=0.01, digits=2, trade_tick_size=0.05, trade_stops_level=10, trade_freeze_level=20
    )
    fake = SimpleNamespace(
        account_info=Mock(return_value=record(login=1)),
        terminal_info=Mock(return_value=record(connected=True)),
        initialize=Mock(return_value=True),
        shutdown=Mock(return_value=True),
        history_deals_get=Mock(return_value=()),
        history_orders_get=Mock(return_value=()),
        positions_get=Mock(return_value=(pos,)),
        symbol_info=Mock(return_value=info),
        symbol_info_tick=Mock(return_value=record(bid=110.0, ask=110.2)),
        order_send=Mock(return_value=record(retcode=10009, comment="Done", order=42)),
        last_error=lambda: (1, "test failure"),
        symbol_select=Mock(),
        copy_rates_from_pos=Mock(return_value=[]),
        TIMEFRAME_M1=1,
        ORDER_TYPE_BUY=0,
        TRADE_ACTION_SLTP=6,
        TRADE_RETCODE_DONE=10009,
        DEAL_ENTRY_IN=0,
        DEAL_ENTRY_INOUT=2,
    )
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake)
    spec = importlib.util.spec_from_file_location(
        "offline_mt5_bridge", Path(__file__).parents[1] / "scripts/mt5_bridge.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # No lifespan context: even the fake terminal's startup is not called.
    client = ASGIClient(module.app)
    yield client, fake


@pytest.mark.anyio
async def test_micro_live_gate_at_order_boundary(bridge, monkeypatch):
    client, fake = bridge
    now = datetime.now(UTC)
    # Explicit test-only process configuration, never a private env file.
    for key, value in {
        "QUANTARA_ALLOW_MICRO_LIVE": "true",
        "QUANTARA_SOAK_REVIEWED": "true",
        "QUANTARA_SOAK_STARTED_AT": (now - timedelta(hours=49)).isoformat(),
        "QUANTARA_SOAK_COMPLETED_AT": now.isoformat(),
        "QUANTARA_LIVE_LOGIN": "1",
        "QUANTARA_LIVE_SERVER": "test-live",
    }.items():
        monkeypatch.setenv(key, value)
    account = record(
        login=1,
        server="test-live",
        trade_mode=2,
        currency="USD",
        balance=75.0,
        equity=75.0,
        margin_free=70.0,
    )
    fake.account_info.return_value = account
    fake.symbol_info.return_value = record(digits=5, filling_mode=2)
    fake.symbol_info_tick.return_value = record(ask=1.1, bid=1.0999)
    fake.positions_get.return_value = ()
    fake.orders_get = Mock(return_value=())
    fake.order_calc_profit = Mock(return_value=-0.5)
    fake.order_calc_margin = Mock(return_value=10.0)
    fake.ORDER_TYPE_SELL = 1
    fake.ORDER_FILLING_FOK, fake.ORDER_FILLING_IOC, fake.ORDER_FILLING_RETURN = 0, 1, 2
    fake.TRADE_ACTION_DEAL, fake.ORDER_TIME_GTC = 1, 0
    fake.order_send.return_value = record(
        retcode=10009, comment="Done", order=42, deal=43, volume=0.01, price=1.1
    )
    payload = dict(
        client_order_id="test",
        symbol="EURUSD",
        action="BUY",
        order_type="MARKET",
        volume=0.01,
        stop_loss=1.0995,
        take_profit=1.102,
    )
    assert (await client.post("/order", json=payload)).status_code == 200
    fake.order_send.reset_mock()
    for changes in (
        {"volume": 0.02},
        {"symbol": "BTCUSD"},
        {"stop_loss": None},
        {"stop_loss": 1.2},
    ):
        assert (await client.post("/order", json=payload | changes)).status_code in (403, 422)
    fake.order_calc_profit.return_value = -0.76
    assert (await client.post("/order", json=payload)).status_code == 403
    fake.order_calc_profit.return_value = -0.5
    fake.positions_get.return_value = (record(ticket=42),)
    assert (await client.post("/order", json=payload)).status_code == 403
    fake.positions_get.return_value = ()
    for key, value in {
        "QUANTARA_ALLOW_MICRO_LIVE": "false",
        "QUANTARA_SOAK_REVIEWED": "false",
        "QUANTARA_LIVE_LOGIN": "2",
        "QUANTARA_LIVE_SERVER": "wrong-server",
        "QUANTARA_SOAK_STARTED_AT": (now - timedelta(hours=24)).isoformat(),
        "QUANTARA_SOAK_COMPLETED_AT": (now + timedelta(hours=1)).isoformat(),
    }.items():
        with monkeypatch.context() as scoped:
            scoped.setenv(key, value)
            assert (await client.post("/order", json=payload)).status_code == 403
    account.trade_mode = 1  # contest/unknown is not a demo account
    assert (await client.post("/order", json=payload)).status_code == 403
    fake.order_send.assert_not_called()
    # Demo operation does not need funded-account approval.
    account.trade_mode = 0
    monkeypatch.delenv("QUANTARA_ALLOW_MICRO_LIVE")
    assert (await client.post("/order", json=payload)).status_code == 200


@pytest.mark.anyio
async def test_bridge_history_raw_empty_failure_and_auth(bridge):
    client, fake = bridge
    deal = {"ticket": 123, "position_id": 42, "entry": 1, "profit": -1.5, "commission": -0.2}
    fake.history_deals_get.return_value = (record(**deal),)
    assert (await client.get("/deals/42")).json() == [deal]
    fake.history_deals_get.assert_called_with(position=42)
    fake.history_deals_get.return_value = ()
    assert (await client.get("/deals/42")).json() == []
    fake.history_deals_get.return_value = None
    assert (await client.get("/deals/42")).status_code == 502
    fake.account_info.return_value = None
    assert (await client.get("/deals/42")).status_code == 401


@pytest.mark.anyio
async def test_bridge_modify_sltp_and_rejections(bridge):
    client, fake = bridge
    payload = {"ticket": 42, "stop_loss": 100.0, "take_profit": 140.0}
    assert (await client.post("/modify", json=payload)).status_code == 200
    assert fake.order_send.call_args.args[0] == {
        "action": 6,
        "position": 42,
        "symbol": "TEST",
        "sl": 100.0,
        "tp": 140.0,
    }
    for changes in (
        {"stop_loss": 89.0},
        {"take_profit": 0.0},
        {"stop_loss": 109.9},
        {"stop_loss": 100.01},
    ):
        fake.order_send.reset_mock()
        assert (await client.post("/modify", json=payload | changes)).status_code == 409
        fake.order_send.assert_not_called()
    fake.order_send.return_value = record(retcode=10016, comment="Invalid stops", order=0)
    assert (await client.post("/modify", json=payload)).status_code == 409
    fake.order_send.return_value = None
    assert (await client.post("/modify", json=payload)).status_code == 502
    fake.positions_get.return_value = ()
    assert (await client.post("/modify", json=payload)).status_code == 404


@pytest.mark.anyio
async def test_bridge_candles_closed_and_history_context(bridge):
    client, fake = bridge
    assert (await client.get("/candles/TEST?count=15")).json() == []
    fake.copy_rates_from_pos.assert_called_with("TEST", 1, 1, 15)
    fake.copy_rates_from_pos.return_value = None
    assert (await client.get("/candles/TEST")).status_code == 502
    order = record(ticket=42, position_id=42, sl=90.0, type=0)
    fake.history_orders_get.return_value = (order,)
    fake.history_deals_get.return_value = (record(order=42, entry=0),)
    assert (await client.get("/protection/42")).json()["orders"] == [order._asdict()]
    fake.history_deals_get.return_value += (record(order=43, entry=0),)
    assert (await client.get("/protection/42")).json()["orders"] == []
    fake.history_orders_get.return_value = None
    assert (await client.get("/protection/42")).status_code == 502


@pytest.mark.anyio
async def test_bridge_short_and_frozen_stop(bridge):
    client, fake = bridge
    fake.positions_get.return_value = (
        record(ticket=42, identifier=42, symbol="TEST", type=1, sl=120.0, tp=80.0),
    )
    payload = {"ticket": 42, "stop_loss": 115.0, "take_profit": 80.0}
    assert (await client.post("/modify", json=payload)).status_code == 200
    assert (await client.post("/modify", json=payload | {"stop_loss": 121.0})).status_code == 409
    fake.positions_get.return_value[0].sl = 110.35
    fake.order_send.reset_mock()
    assert (await client.post("/modify", json=payload | {"stop_loss": 110.3})).status_code == 409
    fake.order_send.assert_not_called()


def setup_adapter(side="BUY"):
    long = side == "BUY"
    pos = dict(
        ticket=42,
        identifier=42,
        symbol="TEST",
        type=side,
        price_open=100.0,
        sl=90.0 if long else 110.0,
        tp=140.0 if long else 60.0,
        magic=101010,
    )
    transport = MockMT5Transport(positions=[pos])
    transport.protection[42] = {
        "orders": [dict(ticket=42, position_id=42, type=0 if long else 1, sl=pos["sl"])],
        "symbol": dict(
            point=0.01, digits=2, trade_tick_size=0.05, trade_stops_level=10, trade_freeze_level=20
        ),
        "tick": dict(bid=110.0 if long else 89.8, ask=110.2 if long else 90.0),
    }
    return MetaTrader5Adapter(transport=transport), transport, pos


@pytest.mark.anyio
async def test_adapter_history_auth_and_failures():
    adapter, transport, _ = setup_adapter()
    transport.deals[42] = [{"ticket": 1, "position_id": 42, "profit": 4.0}]
    assert await adapter.fetch_deals(42) == transport.deals[42]
    assert transport.is_authenticated
    transport.raise_timeout = True
    with pytest.raises(TimeoutError):
        await adapter.fetch_deals(42)
    with pytest.raises(ValueError):
        await adapter.fetch_deals(0)


@pytest.mark.anyio
async def test_account_switch_blocks_close_and_protection():
    adapter, transport, _ = setup_adapter()
    await adapter.ensure_authenticated()
    transport.login += 1
    transport.post_close = AsyncMock()
    with pytest.raises(ConnectionError, match="active account differs"):
        await adapter.close_position(42)
    with pytest.raises(ConnectionError, match="active account differs"):
        await adapter.manage_stops()
    transport.post_close.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize("side", ["BUY", "SELL"])
async def test_break_even_original_r_restart_and_bid_ask(side):
    adapter, transport, pos = setup_adapter(side)
    tick = transport.protection[42]["tick"]
    # Only the liquidation side counts, not the more profitable opposite quote.
    tick["bid" if side == "BUY" else "ask"] = 109.95 if side == "BUY" else 90.05
    assert await adapter.manage_stops() == []
    tick["bid" if side == "BUY" else "ask"] = 110.0 if side == "BUY" else 90.0
    result = await adapter.manage_stops()
    assert result[0]["stop_loss"] == 100.0
    assert pos["tp"] == (140.0 if side == "BUY" else 60.0)
    adapter = MetaTrader5Adapter(transport=transport)
    assert await adapter.manage_stops() == []
    assert pos["sl"] == 100.0
    # Even an already moved SL must never become the denominator for R.
    pos["sl"] = 99.0 if side == "BUY" else 101.0
    tick["bid" if side == "BUY" else "ask"] = 105.0 if side == "BUY" else 95.0
    assert await adapter.manage_stops() == []


@pytest.mark.anyio
@pytest.mark.parametrize("side", ["BUY", "SELL"])
async def test_runner_atr_trail_and_never_loosen(side):
    adapter, transport, pos = setup_adapter(side)
    bars = [[i, 100.0, 101.0, 99.0, 100.0, 1, i + 1] for i in range(15)]
    transport.get_candles = AsyncMock(return_value=bars)
    outcomes = await adapter.manage_stops(trend_runner_tickets={42})
    assert outcomes[0]["stop_loss"] == (106.0 if side == "BUY" else 94.0)
    transport.get_candles.assert_awaited_with("TEST", count=15)
    bars[-1][2] = 120.0  # expanded ATR must not loosen the previous stop
    assert await adapter.manage_stops(trend_runner_tickets={42}) == []
    assert pos["sl"] == (106.0 if side == "BUY" else 94.0)


@pytest.mark.anyio
async def test_unknown_risk_foreign_positions_and_broker_failure():
    adapter, transport, pos = setup_adapter()
    transport.protection[42]["orders"][0]["sl"] = 0.0
    assert await adapter.manage_stops() == []
    transport.protection[42]["orders"][0]["sl"] = 90.0
    pos["magic"] = 123
    assert await adapter.manage_stops() == []
    pos["magic"] = 101010
    transport.post_modify = AsyncMock(return_value={"retcode": 10016})
    outcomes = await adapter.manage_stops()
    assert "error" in outcomes[0]
    assert pos["sl"] == 90.0
    with pytest.raises(RuntimeError):
        await adapter.modify_position(42, 100.0, 140.0)


@pytest.mark.anyio
async def test_candle_failure_still_allows_break_even_and_context_failure_is_reported():
    adapter, transport, pos = setup_adapter()
    transport.get_candles = AsyncMock(side_effect=TimeoutError("candles unavailable"))
    outcomes = await adapter.manage_stops(trend_runner_tickets={42})
    assert outcomes[0]["stop_loss"] == 100.0
    assert pos["sl"] == 100.0
    transport.get_protection = AsyncMock(side_effect=RuntimeError("history unavailable"))
    outcomes = await adapter.manage_stops()
    assert outcomes == [{"ticket": 42, "error": "history unavailable"}]


def test_stop_tick_distance_freeze_and_atr():
    _, transport, pos = setup_adapter()
    context = transport.protection[42]
    symbol, tick = context["symbol"], context["tick"]
    assert propose_stop(pos, symbol, tick, 10.0, trailing_atr=0.01) == 109.75
    pos["sl"] = 109.85
    assert propose_stop(pos, symbol, tick, 10.0, trailing_atr=0.01) is None
    assert atr([]) is None


@pytest.mark.parametrize("order_type", range(8))
def test_original_risk_from_market_and_pending_opening_orders(order_type):
    _, transport, pos = setup_adapter("SELL" if order_type % 2 else "BUY")
    orders = transport.protection[42]["orders"]
    orders[0]["type"] = order_type
    assert initial_risk(pos, orders) == 10.0


@pytest.mark.anyio
async def test_http_transport_history_and_modify_without_network():
    transport = HttpMT5Transport("http://fake.invalid")
    response = AsyncMock()
    response.raise_for_status = Mock()
    response.json.return_value = [{"position_id": 42}]
    request = MagicRequest(response)
    session = SimpleNamespace(get=Mock(return_value=request), post=Mock(return_value=request))
    transport._get_session = AsyncMock(return_value=session)
    assert await transport.get_deals(42) == [{"position_id": 42}]
    session.get.assert_called_with("http://fake.invalid/deals/42")
    response.json.return_value = {"error": "bad history"}
    with pytest.raises(ValueError):
        await transport.get_deals(42)
    response.raise_for_status.side_effect = RuntimeError("HTTP 502")
    with pytest.raises(RuntimeError, match="502"):
        await transport.get_deals(42)
    response.raise_for_status.side_effect = None
    response.json.return_value = {"retcode": 10009}
    payload = {"ticket": 42, "stop_loss": 100.0, "take_profit": 140.0}
    assert await transport.post_modify(payload) == {"retcode": 10009}
    session.post.assert_called_with("http://fake.invalid/modify", json=payload)


class MagicRequest:
    def __init__(self, response):
        self.response = response

    async def __aenter__(self):
        return self.response

    async def __aexit__(self, *args):
        return False


class ASGIClient:
    """Exercise FastAPI routing/validation in-process without an HTTP dependency."""

    def __init__(self, app):
        self.app = app

    async def get(self, url):
        return await self.request("GET", url)

    async def post(self, url, json):
        return await self.request("POST", url, json)

    async def request(self, method, url, payload=None):
        path, _, query = url.partition("?")
        body = json.dumps(payload).encode() if payload is not None else b""
        messages = []

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message):
            messages.append(message)

        await self.app(
            {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": method,
                "scheme": "http",
                "path": path,
                "raw_path": path.encode(),
                "query_string": query.encode(),
                "root_path": "",
                "headers": [(b"content-type", b"application/json")],
                "server": ("test", 80),
                "client": ("test", 1),
            },
            receive,
            send,
        )
        status = next(m["status"] for m in messages if m["type"] == "http.response.start")
        data = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
        return SimpleNamespace(status_code=status, json=lambda: json.loads(data))
