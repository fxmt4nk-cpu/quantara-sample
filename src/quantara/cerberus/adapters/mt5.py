"""MetaTrader 5 broker adapter (Phase 7 / Vantage MT5 Integration)."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable

import aiohttp
from pydantic import SecretStr

from quantara.cerberus.adapters.protocol import (
    BrokerBalance,
    BrokerCancelAck,
    BrokerOrderAck,
    BrokerOrderState,
    BrokerOrderStatus,
    BrokerPosition,
)
from quantara.fortress.stop_manager import atr, initial_risk, propose_stop
from quantara.fortress.types import ApprovedOrderIntent, OrderSide, OrderType

__all__ = [
    "MT5TransportProtocol",
    "MockMT5Transport",
    "HttpMT5Transport",
    "MetaTrader5AdapterConfig",
    "MetaTrader5Adapter",
]

logger = logging.getLogger(__name__)


@runtime_checkable
class MT5TransportProtocol(Protocol):
    """Protocol for communicating with local or remote MetaTrader 5 REST bridge."""

    async def post_login(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    async def post_order(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    async def post_cancel(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    async def post_close(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    async def post_modify(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    async def get_deals(self, position_id: int) -> list[dict[str, Any]]: ...

    async def get_protection(self, ticket: int) -> dict[str, Any]: ...

    async def get_positions(self) -> list[dict[str, Any]]: ...

    async def get_account(self) -> dict[str, Any]: ...

    async def get_health(self) -> dict[str, Any]: ...

    async def get_candles(self, symbol: str, count: int = 50) -> list[list[Any]]: ...

    def is_connected(self) -> bool: ...


@dataclass
class MockMT5Transport(MT5TransportProtocol):
    """In-memory mock transport for deterministic testing of MetaTrader 5."""

    is_active: bool = True
    is_authenticated: bool = False
    raise_timeout: bool = False
    raise_connection_error: bool = False
    orders: dict[str, dict[str, Any]] = field(default_factory=dict)
    positions: list[dict[str, Any]] = field(default_factory=list)
    balance_usd: Decimal = Decimal("10000.00")
    deals: dict[int, list[dict[str, Any]]] = field(default_factory=dict)
    protection: dict[int, dict[str, Any]] = field(default_factory=dict)
    login: int = 123456
    server: str = "VantageInternational-Live"

    def _check_read(self) -> None:
        if not self.is_active or self.raise_connection_error:
            raise ConnectionError("Mock transport unavailable")
        if self.raise_timeout:
            raise TimeoutError("Mock transport timeout")

    async def get_deals(self, position_id: int) -> list[dict[str, Any]]:
        self._check_read()
        return [dict(d) for d in self.deals.get(position_id, [])]

    async def get_protection(self, ticket: int) -> dict[str, Any]:
        self._check_read()
        return self.protection[ticket]

    async def post_modify(self, payload: dict[str, Any]) -> dict[str, Any]:
        self._check_read()
        for pos in self.positions:
            if pos["ticket"] == payload["ticket"]:
                old, new = float(pos.get("sl", 0)), float(payload["stop_loss"])
                if payload["take_profit"] != pos.get("tp", 0) or (
                    old > 0 and (new < old if pos["type"] == "BUY" else new > old)
                ):
                    return {"retcode": 10016, "comment": "Stale or loosening stop"}
                pos["sl"] = new
                return {"retcode": 10009, "comment": "Modified", "order": pos["ticket"]}
        return {"retcode": 10013, "comment": "Position not found"}

    async def post_login(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.raise_connection_error:
            raise ConnectionError("Mock connection error during login")
        self.is_authenticated = True
        self.login = int(payload["login"])
        self.server = str(payload["server"])
        return {"status": "AUTHORIZED", "login": payload.get("login", 123456)}

    async def post_order(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.is_active:
            raise ConnectionError("Transport inactive")
        if self.raise_timeout:
            raise TimeoutError("Simulated MT5 order timeout")
        if self.raise_connection_error:
            raise ConnectionResetError("Simulated MT5 socket reset")

        client_oid = str(payload.get("client_order_id", f"mt5_{len(self.orders) + 1}"))
        ticket = len(self.orders) + 5000000
        order_data = {
            "ticket": ticket,
            "order": ticket,
            "deal": ticket + 1000,
            "client_order_id": client_oid,
            "symbol": payload.get("symbol", "BTCUSD"),
            "action": payload.get("action", "BUY"),
            "volume": payload.get("volume", 0.01),
            "price": payload.get("price") or 65000.00,
            "retcode": 10008 if payload.get("order_type") == "LIMIT" else 10009,
            "comment": "Request executed",
            "order_type": payload.get("order_type", "MARKET"),
        }
        self.orders[client_oid] = order_data
        return order_data

    async def post_cancel(self, payload: dict[str, Any]) -> dict[str, Any]:
        ticket = payload.get("ticket")
        for _oid, order in self.orders.items():
            if order.get("ticket") == ticket:
                order["retcode"] = 10009
                order["comment"] = "Cancelled"
                return {"retcode": 10009, "comment": "Order cancelled", "order": ticket}
        return {"retcode": 10013, "comment": "Order not found"}

    async def post_close(self, payload: dict[str, Any]) -> dict[str, Any]:
        ticket = int(payload.get("ticket", 0))
        for i, pos in enumerate(self.positions):
            if pos.get("ticket") == ticket:
                self.positions.pop(i)
                return {
                    "retcode": 10009,
                    "comment": "Closed",
                    "order": ticket,
                    "deal": ticket + 2000,
                }
        return {"retcode": 10013, "comment": "Position not found"}

    async def get_positions(self) -> list[dict[str, Any]]:
        return self.positions

    async def get_account(self) -> dict[str, Any]:
        return {
            "login": self.login,
            "server": self.server,
            "trade_mode": 0,
            "currency": "USD",
            "balance": float(self.balance_usd),
            "equity": float(self.balance_usd),
            "margin": 0.0,
            "free_margin": float(self.balance_usd),
            "margin_level": 0.0,
        }

    async def get_health(self) -> dict[str, Any]:
        return {"connected": self.is_active, "terminal_version": "5.0.6231"}

    async def get_candles(self, symbol: str, count: int = 50) -> list[list[Any]]:
        res: list[list[Any]] = []
        price = (
            1.0850
            if "EUR" in symbol
            else (1.2700 if "GBP" in symbol else (150.00 if "JPY" in symbol else 65000.00))
        )
        for i in range(count):
            t = i * 60000
            res.append(
                [
                    t,
                    str(price),
                    str(price + 0.0005),
                    str(price - 0.0005),
                    str(price),
                    "100",
                    t + 59999,
                ]
            )
        return res

    def is_connected(self) -> bool:
        return self.is_active


class HttpMT5Transport(MT5TransportProtocol):
    """Production aiohttp async transport communicating with local MT5 REST bridge."""

    def __init__(self, base_url: str = "http://127.0.0.1:8001", timeout: float = 3.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = aiohttp.ClientTimeout(total=timeout)
        self._session: aiohttp.ClientSession | None = None
        self._connected = True

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=self.timeout)
        return self._session

    async def post_login(self, payload: dict[str, Any]) -> dict[str, Any]:
        session = await self._get_session()
        async with session.post(f"{self.base_url}/login", json=payload) as resp:
            resp.raise_for_status()
            res = await resp.json()
            return dict(res) if isinstance(res, dict) else {}

    async def post_order(self, payload: dict[str, Any]) -> dict[str, Any]:
        session = await self._get_session()
        async with session.post(f"{self.base_url}/order", json=payload) as resp:
            resp.raise_for_status()
            res = await resp.json()
            return dict(res) if isinstance(res, dict) else {}

    async def post_cancel(self, payload: dict[str, Any]) -> dict[str, Any]:
        session = await self._get_session()
        async with session.post(f"{self.base_url}/cancel", json=payload) as resp:
            resp.raise_for_status()
            res = await resp.json()
            return dict(res) if isinstance(res, dict) else {}

    async def post_close(self, payload: dict[str, Any]) -> dict[str, Any]:
        session = await self._get_session()
        async with session.post(f"{self.base_url}/close", json=payload) as resp:
            resp.raise_for_status()
            res = await resp.json()
            return dict(res) if isinstance(res, dict) else {}

    async def get_deals(self, position_id: int) -> list[dict[str, Any]]:
        session = await self._get_session()
        async with session.get(f"{self.base_url}/deals/{position_id}") as resp:
            resp.raise_for_status()
            res = await resp.json()
            if not isinstance(res, list) or any(not isinstance(d, dict) for d in res):
                raise ValueError("Malformed MT5 deal history")
            return res

    async def get_protection(self, ticket: int) -> dict[str, Any]:
        session = await self._get_session()
        async with session.get(f"{self.base_url}/protection/{ticket}") as resp:
            resp.raise_for_status()
            res = await resp.json()
            if not isinstance(res, dict):
                raise ValueError("Malformed MT5 protection context")
            return res

    async def post_modify(self, payload: dict[str, Any]) -> dict[str, Any]:
        session = await self._get_session()
        async with session.post(f"{self.base_url}/modify", json=payload) as resp:
            resp.raise_for_status()
            res = await resp.json()
            if not isinstance(res, dict):
                raise ValueError("Malformed MT5 modification result")
            return res

    async def get_positions(self) -> list[dict[str, Any]]:
        session = await self._get_session()
        async with session.get(f"{self.base_url}/positions") as resp:
            resp.raise_for_status()
            res = await resp.json()
            return list(res) if isinstance(res, list) else []

    async def get_account(self) -> dict[str, Any]:
        session = await self._get_session()
        async with session.get(f"{self.base_url}/account") as resp:
            resp.raise_for_status()
            res = await resp.json()
            return dict(res) if isinstance(res, dict) else {}

    async def get_health(self) -> dict[str, Any]:
        session = await self._get_session()
        async with session.get(f"{self.base_url}/health") as resp:
            resp.raise_for_status()
            res = await resp.json()
            return dict(res) if isinstance(res, dict) else {}

    async def get_candles(self, symbol: str, count: int = 50) -> list[list[Any]]:
        session = await self._get_session()
        async with session.get(f"{self.base_url}/candles/{symbol}?count={count}") as resp:
            resp.raise_for_status()
            res = await resp.json()
            if not isinstance(res, list):
                raise ValueError("Malformed MT5 candle history")
            return res

    def is_connected(self) -> bool:
        return self._connected

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()


@dataclass(frozen=True)
class MetaTrader5AdapterConfig:
    """Configuration for MetaTrader 5 broker adapter (Vantage Markets)."""

    bridge_url: str = "http://127.0.0.1:8001"
    account_id: int = 123456
    password: SecretStr = field(default_factory=lambda: SecretStr("mock_pwd"))
    server: str = "VantageInternational-Live"
    timeout_seconds: float = 3.0
    magic_number: int = 101010


class MetaTrader5Adapter:
    """MetaTrader 5 broker adapter implementing runtime BrokerAdapter protocol."""

    def __init__(
        self,
        config: MetaTrader5AdapterConfig | None = None,
        transport: MT5TransportProtocol | None = None,
    ) -> None:
        self.config = config or MetaTrader5AdapterConfig()
        self.transport = transport or MockMT5Transport()
        self._authenticated = False

    async def ensure_authenticated(self) -> None:
        """Log into MT5 terminal with Vantage credentials if not already authorized."""
        if not self._authenticated:
            payload = {
                "login": self.config.account_id,
                "password": self.config.password.get_secret_value(),
                "server": self.config.server,
            }
            res = await self.transport.post_login(payload)
            if res.get("status") != "AUTHORIZED":
                raise ConnectionError(f"MT5 authorization failed: {res}")
            self._authenticated = True
            logger.info(
                "MT5 logged in to account %d on %s",
                self.config.account_id,
                self.config.server,
            )
        account = await self.transport.get_account()
        if (
            account.get("login") != self.config.account_id
            or account.get("server") != self.config.server
        ):
            raise ConnectionError("MT5 active account differs from configured account; blocked")

    async def submit_order(self, intent: ApprovedOrderIntent) -> BrokerOrderAck:
        """Submit approved order intent to MT5 bridge."""
        client_oid = f"mt5_{intent.intent.idempotency_key[:24]}"
        submitted_at = datetime.now(UTC)

        try:
            await self.ensure_authenticated()

            action_side = "BUY" if intent.intent.side == OrderSide.BUY else "SELL"
            order_type_str = "LIMIT" if intent.intent.order_type == OrderType.LIMIT else "MARKET"

            sym = getattr(intent.intent, "symbol", "BTCUSD")
            if sym.endswith("USDT"):
                sym = sym[:-1]

            payload: dict[str, Any] = {
                "client_order_id": client_oid,
                "symbol": sym,
                "action": action_side,
                "order_type": order_type_str,
                "volume": float(intent.intent.quantity),
                "magic": self.config.magic_number,
                "comment": (
                    f"trend_runner:{client_oid[-16:]}"
                    if getattr(intent.intent, "trend_runner", False)
                    else client_oid
                ),
            }
            if intent.intent.limit_price is not None:
                payload["price"] = float(intent.intent.limit_price)

            sl = getattr(intent.intent, "stop_loss", None)
            tp = getattr(intent.intent, "take_profit", None)
            if sl is not None and float(sl) > 0.0:
                payload["stop_loss"] = float(sl)
                payload["sl"] = float(sl)
            if tp is not None and float(tp) > 0.0:
                payload["take_profit"] = float(tp)
                payload["tp"] = float(tp)

            logger.info("MT5 submit_order payload: %s", payload)
            res = await self.transport.post_order(payload)
            retcode = res.get("retcode", 0)
            ticket = str(res.get("order") or res.get("ticket") or "")

            # MT5 10009: TRADE_RETCODE_DONE, 10008: TRADE_RETCODE_PLACED
            if retcode == 10009:
                state = BrokerOrderState.FILLED
            elif retcode == 10008:
                state = BrokerOrderState.OPEN
            elif retcode in (10010, 10012, 10031):
                state = BrokerOrderState.UNKNOWN  # Partial fill/timeout/connection loss.
            else:
                state = BrokerOrderState.REJECTED

            return BrokerOrderAck(
                client_order_id=client_oid,
                broker_order_id=f"mt5_ticket_{ticket}",
                state=state,
                submitted_at=submitted_at,
                message=f"MT5 retcode: {retcode} ({res.get('comment', '')})",
            )

        except aiohttp.ClientResponseError as http_err:
            is_client_error = http_err.status in (400, 403, 422)
            logger.error(
                "MT5 bridge HTTP error: %s (status=%s, client_error=%s)",
                http_err,
                http_err.status,
                is_client_error,
            )
            broker_oid = "client_rejection" if is_client_error else "unknown_network_pending"
            order_state = BrokerOrderState.REJECTED if is_client_error else BrokerOrderState.UNKNOWN
            return BrokerOrderAck(
                client_order_id=client_oid,
                broker_order_id=broker_oid,
                state=order_state,
                submitted_at=submitted_at,
                message=f"Bridge HTTP {http_err.status}: {http_err.message}",
            )

        except (TimeoutError, ConnectionError, OSError) as err:
            logger.error("MT5 submit_order indeterminate state: %s", err)
            # Indeterminate network error maps strictly to fail-closed UNKNOWN
            return BrokerOrderAck(
                client_order_id=client_oid,
                broker_order_id="unknown_network_pending",
                state=BrokerOrderState.UNKNOWN,
                submitted_at=submitted_at,
                message=f"Network error during MT5 order dispatch: {err}",
            )

    async def cancel_order(self, client_order_id: str) -> BrokerCancelAck:
        """Cancel an open pending order on MT5."""
        now = datetime.now(UTC)
        try:
            await self.ensure_authenticated()
            ticket_num = int(client_order_id.replace("mt5_ticket_", "").replace("mt5_", "0"))
            payload = {"ticket": ticket_num}
            res = await self.transport.post_cancel(payload)
            retcode = res.get("retcode", 0)
            cancelled = retcode == 10009
            return BrokerCancelAck(
                client_order_id=client_order_id,
                broker_order_id=str(ticket_num),
                cancelled=cancelled,
                timestamp=now,
                message=res.get("comment", ""),
            )
        except Exception as err:
            return BrokerCancelAck(
                client_order_id=client_order_id,
                broker_order_id=None,
                cancelled=False,
                timestamp=now,
                message=f"MT5 cancel failed: {err}",
            )

    async def query_order(self, client_order_id: str) -> BrokerOrderStatus:
        """Query authoritative order status via MT5 positions/orders check."""
        now = datetime.now(UTC)
        try:
            await self.ensure_authenticated()
            positions = await self.transport.get_positions()
            target = next((p for p in positions if p.get("comment") == client_order_id), None)

            if not target:
                return BrokerOrderStatus(
                    client_order_id=client_order_id,
                    broker_order_id="not_found",
                    state=BrokerOrderState.UNKNOWN,
                    order_side="buy",
                    order_type="market",
                    quantity=Decimal("0"),
                    filled_qty=Decimal("0"),
                    remaining_qty=Decimal("0"),
                    avg_fill_price=None,
                    fees=Decimal("0"),
                    fee_currency="USD",
                    updated_at=now,
                )

            vol = Decimal(str(target.get("volume", "0.0")))
            price = Decimal(str(target.get("price_open", "0.0")))
            side = str(target.get("type", "BUY")).lower()

            return BrokerOrderStatus(
                client_order_id=client_order_id,
                broker_order_id=str(target.get("ticket", "")),
                state=BrokerOrderState.FILLED,
                order_side=side,
                order_type="market",
                quantity=vol,
                filled_qty=vol,
                remaining_qty=Decimal("0"),
                avg_fill_price=price,
                fees=Decimal("0"),
                fee_currency="USD",
                updated_at=now,
            )
        except Exception as err:
            logger.error("MT5 query_order error: %s", err)
            return BrokerOrderStatus(
                client_order_id=client_order_id,
                broker_order_id="unknown_on_error",
                state=BrokerOrderState.UNKNOWN,
                order_side="buy",
                order_type="market",
                quantity=Decimal("0"),
                filled_qty=Decimal("0"),
                remaining_qty=Decimal("0"),
                avg_fill_price=None,
                fees=Decimal("0"),
                fee_currency="USD",
                updated_at=now,
            )

    async def fetch_open_positions(self) -> Sequence[BrokerPosition]:
        """Fetch all open positions from MT5."""
        now = datetime.now(UTC)
        try:
            await self.ensure_authenticated()
            raw_pos = await self.transport.get_positions()
            positions: list[BrokerPosition] = []
            for p in raw_pos:
                positions.append(
                    BrokerPosition(
                        symbol=str(p.get("symbol", "UNKNOWN")),
                        quantity=Decimal(str(p.get("volume", "0.0"))),
                        entry_price=Decimal(str(p.get("price_open", "0.0"))),
                        current_price=Decimal(str(p.get("price_current", "0.0"))),
                        unrealized_pnl=Decimal(str(p.get("profit", "0.0"))),
                        updated_at=now,
                    )
                )
            return positions
        except Exception as err:
            logger.error("MT5 fetch_open_positions error: %s", err)
            return []

    async def fetch_account_balances(self) -> Sequence[BrokerBalance]:
        """Fetch account balance, equity, and margin from MT5."""
        now = datetime.now(UTC)
        try:
            await self.ensure_authenticated()
            acc = await self.transport.get_account()
            curr = str(acc.get("currency", "USD"))
            bal = Decimal(str(acc.get("balance", "0.0")))
            free = Decimal(str(acc.get("free_margin", "0.0")))
            locked = Decimal(str(acc.get("margin", "0.0")))

            return [
                BrokerBalance(
                    currency=curr,
                    total=bal,
                    available=free,
                    locked=locked,
                    updated_at=now,
                )
            ]
        except Exception as err:
            logger.error("MT5 fetch_account_balances error: %s", err)
            return []

    async def close_position(self, ticket: int) -> dict[str, Any]:
        """Close an open position on MT5 by ticket."""
        await self.ensure_authenticated()
        payload = {"ticket": ticket}
        return await self.transport.post_close(payload)

    async def fetch_candles(self, symbol: str, count: int = 50) -> list[list[Any]]:
        """Fetch closed candles for symbol from MT5."""
        try:
            await self.ensure_authenticated()
            return await self.transport.get_candles(symbol, count=count)
        except Exception as err:
            logger.error("MT5 fetch_candles error: %s", err)
            return []

    async def fetch_account_summary(self) -> dict[str, Decimal]:
        """Fetch live balance, equity, margin, free_margin, and profit from MT5."""
        await self.ensure_authenticated()
        acc = await self.transport.get_account()
        bal = Decimal(str(acc.get("balance", "0.0")))
        eq = Decimal(str(acc.get("equity", "0.0")))
        margin = Decimal(str(acc.get("margin", "0.0")))
        free = Decimal(str(acc.get("free_margin", "0.0")))
        return {
            "balance": bal,
            "equity": eq,
            "margin": margin,
            "free_margin": free,
            "profit": eq - bal,
            "trade_mode": Decimal(str(acc.get("trade_mode", -1))),
        }

    async def fetch_positions_raw(self) -> list[dict[str, Any]]:
        """Fetch raw live positions from MT5 bridge."""
        await self.ensure_authenticated()
        return await self.transport.get_positions()

    async def fetch_deals(self, position_id: int) -> list[dict[str, Any]]:
        """Raw broker deals by stable POSITION_IDENTIFIER. Failures always propagate."""
        if isinstance(position_id, bool) or not isinstance(position_id, int) or position_id <= 0:
            raise ValueError("position_id must be a positive integer")
        await self.ensure_authenticated()
        return await self.transport.get_deals(position_id)

    async def modify_position(
        self, ticket: int, stop_loss: float, take_profit: float
    ) -> dict[str, Any]:
        """Modify protection on an actual position, accepting only broker DONE."""
        await self.ensure_authenticated()
        res = await self.transport.post_modify(
            {"ticket": ticket, "stop_loss": stop_loss, "take_profit": take_profit}
        )
        if res.get("retcode") != 10009:
            raise RuntimeError(f"MT5 stop modification rejected: {res}")
        return res

    async def manage_stops(
        self, *, trend_runner_tickets: set[int] | None = None
    ) -> list[dict[str, Any]]:
        """Protect owned positions even when entry execution is paused.

        R is reconstructed from completed opening-order history on every call,
        including after restarts. Explicit runner tickets or a ``trend_runner``
        position comment enable the 2-ATR trail. No guessed risk is used.
        """
        positions = await self.fetch_positions_raw()
        outcomes: list[dict[str, Any]] = []
        for pos in positions:
            if pos.get("magic") != self.config.magic_number:
                continue
            ticket = int(pos["ticket"])
            try:
                context = await self.transport.get_protection(ticket)
                risk = initial_risk(pos, context["orders"])
                if risk is None:
                    continue
                runner = (
                    ticket in (trend_runner_tickets or set())
                    or "trend_runner" in str(pos.get("comment", "")).lower()
                )
                trailing = (
                    atr(await self.fetch_candles(pos["symbol"], count=15)) if runner else None
                )
                stop = propose_stop(
                    pos, context["symbol"], context["tick"], risk, trailing_atr=trailing
                )
                if stop is not None:
                    result = await self.modify_position(ticket, stop, float(pos.get("tp", 0)))
                    outcomes.append({"ticket": ticket, "stop_loss": stop, "result": result})
            except Exception as err:
                logger.warning("MT5 protection failed for position %s: %s", ticket, err)
                outcomes.append({"ticket": ticket, "error": str(err)})
        return outcomes
