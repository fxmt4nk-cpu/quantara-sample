"""cTrader Open API broker adapter (Phase 7 M2 / ADR-28)."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable

from pydantic import SecretStr

from quantara.cerberus.adapters.protocol import (
    BrokerBalance,
    BrokerCancelAck,
    BrokerOrderAck,
    BrokerOrderState,
    BrokerOrderStatus,
    BrokerPosition,
)
from quantara.fortress.types import ApprovedOrderIntent, OrderSide, OrderType

__all__ = [
    "CTraderTransportProtocol",
    "MockCTraderTransport",
    "CTraderAdapterConfig",
    "CTraderAdapter",
]

logger = logging.getLogger(__name__)

# cTrader Open API payload types
PROTO_OA_APPLICATION_AUTH_REQ = 2100
PROTO_OA_APPLICATION_AUTH_RES = 2101
PROTO_OA_ACCOUNT_AUTH_REQ = 2102
PROTO_OA_ACCOUNT_AUTH_RES = 2103
PROTO_OA_NEW_ORDER_REQ = 2106
PROTO_OA_EXECUTION_EVENT = 2126
PROTO_OA_CANCEL_ORDER_REQ = 2108
PROTO_OA_TRADER_REQ = 2121
PROTO_OA_TRADER_RES = 2122
PROTO_OA_RECONCILE_REQ = 2124
PROTO_OA_RECONCILE_RES = 2125
PROTO_HEARTBEAT_EVENT = 51


@runtime_checkable
class CTraderTransportProtocol(Protocol):
    """Protocol for asynchronous cTrader persistent transport."""

    async def connect(self) -> None: ...

    async def disconnect(self) -> None: ...

    def is_connected(self) -> bool: ...

    async def send_and_receive(
        self, payload_type: int, payload: dict[str, Any]
    ) -> dict[str, Any]: ...


@dataclass
class MockCTraderTransport(CTraderTransportProtocol):
    """In-memory mock transport for deterministic testing of cTrader Open API."""

    is_active: bool = False
    is_app_authenticated: bool = False
    is_account_authenticated: bool = False
    raise_timeout_on_types: set[int] = field(default_factory=set)
    raise_connection_error_on_types: set[int] = field(default_factory=set)
    orders: dict[str, dict[str, Any]] = field(default_factory=dict)
    positions: list[dict[str, Any]] = field(default_factory=list)
    balance_usd: Decimal = Decimal("10000.00")

    async def connect(self) -> None:
        self.is_active = True

    async def disconnect(self) -> None:
        self.is_active = False
        self.is_app_authenticated = False
        self.is_account_authenticated = False

    def is_connected(self) -> bool:
        return self.is_active

    async def send_and_receive(self, payload_type: int, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.is_active:
            raise ConnectionError("Transport not connected")

        if payload_type in self.raise_timeout_on_types:
            raise TimeoutError(f"Simulated timeout on payload_type {payload_type}")

        if payload_type in self.raise_connection_error_on_types:
            raise ConnectionResetError(f"Simulated connection reset on payload_type {payload_type}")

        if payload_type == PROTO_OA_APPLICATION_AUTH_REQ:
            self.is_app_authenticated = True
            return {"payloadType": PROTO_OA_APPLICATION_AUTH_RES}

        if payload_type == PROTO_OA_ACCOUNT_AUTH_REQ:
            self.is_account_authenticated = True
            return {
                "payloadType": PROTO_OA_ACCOUNT_AUTH_RES,
                "ctidTraderAccountId": payload.get("ctidTraderAccountId", 12345),
            }

        if payload_type == PROTO_HEARTBEAT_EVENT:
            return {"payloadType": PROTO_HEARTBEAT_EVENT}

        if payload_type == PROTO_OA_NEW_ORDER_REQ:
            client_oid = payload.get("clientOrderId", f"ct_{len(self.orders) + 1}")
            broker_order_id = f"ct_ord_{len(self.orders) + 1000}"
            order_data = {
                "clientOrderId": client_oid,
                "orderId": broker_order_id,
                "orderType": payload.get("orderType", "MARKET"),
                "tradeSide": payload.get("tradeSide", "BUY"),
                "volume": payload.get("volume", 100000),
                "limitPrice": payload.get("limitPrice"),
                "executionPrice": payload.get("limitPrice") or "65000.00",
                "executionType": (
                    "ORDER_FILLED" if payload.get("orderType") == "MARKET" else "ORDER_ACCEPTED"
                ),
                "orderStatus": "FILLED" if payload.get("orderType") == "MARKET" else "ACCEPTED",
                "filledVolume": (
                    payload.get("volume", 100000) if payload.get("orderType") == "MARKET" else 0
                ),
                "fee": "1.50",
            }
            self.orders[client_oid] = order_data
            return {
                "payloadType": PROTO_OA_EXECUTION_EVENT,
                "executionType": order_data["executionType"],
                "order": order_data,
            }

        if payload_type == PROTO_OA_CANCEL_ORDER_REQ:
            client_oid = payload.get("clientOrderId", "")
            if client_oid in self.orders:
                self.orders[client_oid]["orderStatus"] = "CANCELLED"
                self.orders[client_oid]["executionType"] = "ORDER_CANCELLED"
                return {
                    "payloadType": PROTO_OA_EXECUTION_EVENT,
                    "executionType": "ORDER_CANCELLED",
                    "order": self.orders[client_oid],
                }
            return {
                "payloadType": PROTO_OA_EXECUTION_EVENT,
                "executionType": "ORDER_REJECTED",
                "errorCode": "ORDER_NOT_FOUND",
            }

        if payload_type == PROTO_OA_RECONCILE_REQ:
            return {
                "payloadType": PROTO_OA_RECONCILE_RES,
                "order": list(self.orders.values()),
                "position": self.positions,
            }

        if payload_type == PROTO_OA_TRADER_REQ:
            return {
                "payloadType": PROTO_OA_TRADER_RES,
                "trader": {
                    "balance": int(self.balance_usd * 100),  # cTrader cents
                    "equity": int(self.balance_usd * 100),
                    "freeMargin": int(self.balance_usd * 100),
                    "depositCurrency": "USD",
                },
            }

        return {"payloadType": payload_type}


@dataclass(frozen=True)
class CTraderAdapterConfig:
    """Configuration for cTrader Open API broker adapter."""

    client_id: SecretStr = field(default_factory=lambda: SecretStr("mock_client_id"))
    client_secret: SecretStr = field(default_factory=lambda: SecretStr("mock_client_secret"))
    access_token: SecretStr = field(default_factory=lambda: SecretStr("mock_access_token"))
    account_id: int = 12345678
    host: str = "live.ctraderapi.com"
    port: int = 5035
    is_live: bool = True
    timeout_seconds: float = 3.0
    heartbeat_interval_sec: float = 10.0


class CTraderAdapter:
    """cTrader Open API live execution adapter implementing BrokerAdapter Protocol."""

    def __init__(
        self,
        config: CTraderAdapterConfig | None = None,
        transport: CTraderTransportProtocol | None = None,
    ) -> None:
        self.config = config or CTraderAdapterConfig()
        self.transport = transport or MockCTraderTransport()
        self._authenticated = False

    async def ensure_authenticated(self) -> None:
        """Establish persistent connection and complete App + Account authentication."""
        if not self.transport.is_connected():
            await self.transport.connect()

        if not self._authenticated:
            # 1. Application Authentication
            app_req = {
                "clientId": self.config.client_id.get_secret_value(),
                "clientSecret": self.config.client_secret.get_secret_value(),
            }
            app_res = await self.transport.send_and_receive(PROTO_OA_APPLICATION_AUTH_REQ, app_req)
            if app_res.get("payloadType") != PROTO_OA_APPLICATION_AUTH_RES:
                raise ConnectionError("cTrader Application Authentication failed")

            # 2. Account Authentication
            acc_req = {
                "ctidTraderAccountId": self.config.account_id,
                "accessToken": self.config.access_token.get_secret_value(),
            }
            acc_res = await self.transport.send_and_receive(PROTO_OA_ACCOUNT_AUTH_REQ, acc_req)
            if acc_res.get("payloadType") != PROTO_OA_ACCOUNT_AUTH_RES:
                raise ConnectionError("cTrader Account Authentication failed")

            self._authenticated = True
            logger.info("cTrader Open API authenticated for account %s", self.config.account_id)

    async def send_heartbeat(self) -> bool:
        """Send keep-alive heartbeat to maintain warm persistent connection."""
        try:
            if not self.transport.is_connected():
                return False
            res = await self.transport.send_and_receive(PROTO_HEARTBEAT_EVENT, {})
            return res.get("payloadType") == PROTO_HEARTBEAT_EVENT
        except Exception:
            return False

    async def submit_order(self, intent: ApprovedOrderIntent) -> BrokerOrderAck:
        """Submit approved order intent to cTrader Open API."""
        client_oid = f"ct_{intent.intent.idempotency_key[:24]}"
        submitted_at = datetime.now(UTC)

        try:
            await self.ensure_authenticated()

            side = "BUY" if intent.intent.side == OrderSide.BUY else "SELL"
            order_type = "LIMIT" if intent.intent.order_type == OrderType.LIMIT else "MARKET"

            # Convert quantity (e.g. 1.0 lots = 100,000 units in cTrader volume)
            volume_cents = int(intent.intent.quantity * Decimal("100000"))

            payload: dict[str, Any] = {
                "ctidTraderAccountId": self.config.account_id,
                "clientOrderId": client_oid,
                "orderType": order_type,
                "tradeSide": side,
                "volume": volume_cents,
            }
            if (
                intent.intent.order_type == OrderType.LIMIT
                and intent.intent.limit_price is not None
            ):
                payload["limitPrice"] = str(intent.intent.limit_price)

            res = await self.transport.send_and_receive(PROTO_OA_NEW_ORDER_REQ, payload)
            exec_event = res.get("order", {})
            exec_type = res.get("executionType", "")
            broker_oid = exec_event.get("orderId", f"ct_ack_{int(submitted_at.timestamp())}")

            state = self._map_execution_state(exec_type)

            return BrokerOrderAck(
                client_order_id=client_oid,
                broker_order_id=broker_oid,
                state=state,
                submitted_at=submitted_at,
                message=f"cTrader execution event: {exec_type}",
            )

        except (TimeoutError, ConnectionError, OSError) as err:
            logger.error("cTrader submit_order indeterminate network state: %s", err)
            # Indeterminate response maps strictly to UNKNOWN fail-closed state
            return BrokerOrderAck(
                client_order_id=client_oid,
                broker_order_id="unknown_network_pending",
                state=BrokerOrderState.UNKNOWN,
                submitted_at=submitted_at,
                message=f"Network error during dispatch: {err}",
            )

    async def cancel_order(self, client_order_id: str) -> BrokerCancelAck:
        """Cancel an open order on cTrader."""
        now = datetime.now(UTC)
        try:
            await self.ensure_authenticated()
            payload = {
                "ctidTraderAccountId": self.config.account_id,
                "clientOrderId": client_order_id,
            }
            res = await self.transport.send_and_receive(PROTO_OA_CANCEL_ORDER_REQ, payload)
            exec_type = res.get("executionType", "")
            cancelled = exec_type == "ORDER_CANCELLED"
            order_data = res.get("order", {})
            broker_oid = order_data.get("orderId")

            return BrokerCancelAck(
                client_order_id=client_order_id,
                broker_order_id=broker_oid,
                cancelled=cancelled,
                timestamp=now,
                message=f"cTrader cancel response: {exec_type}",
            )
        except Exception as err:
            return BrokerCancelAck(
                client_order_id=client_order_id,
                broker_order_id=None,
                cancelled=False,
                timestamp=now,
                message=f"Cancel failed: {err}",
            )

    async def query_order(self, client_order_id: str) -> BrokerOrderStatus:
        """Query authoritative order status via cTrader reconcile."""
        now = datetime.now(UTC)
        try:
            await self.ensure_authenticated()
            payload = {
                "ctidTraderAccountId": self.config.account_id,
                "clientOrderId": client_order_id,
            }
            res = await self.transport.send_and_receive(PROTO_OA_RECONCILE_REQ, payload)
            orders = res.get("order", [])
            target = next((o for o in orders if o.get("clientOrderId") == client_order_id), None)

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

            exec_type = target.get("executionType", target.get("orderStatus", ""))
            state = self._map_execution_state(exec_type)

            volume_lots = Decimal(str(target.get("volume", 0))) / Decimal("100000")
            filled_lots = Decimal(str(target.get("filledVolume", 0))) / Decimal("100000")
            rem_lots = max(Decimal("0"), volume_lots - filled_lots)

            avg_price = (
                Decimal(str(target.get("executionPrice")))
                if target.get("executionPrice") is not None
                else None
            )
            fees = Decimal(str(target.get("fee", "0.0")))

            return BrokerOrderStatus(
                client_order_id=client_order_id,
                broker_order_id=str(target.get("orderId", "")),
                state=state,
                order_side=str(target.get("tradeSide", "BUY")).lower(),
                order_type=str(target.get("orderType", "MARKET")).lower(),
                quantity=volume_lots,
                filled_qty=filled_lots,
                remaining_qty=rem_lots,
                avg_fill_price=avg_price,
                fees=fees,
                fee_currency="USD",
                updated_at=now,
            )
        except Exception as err:
            logger.error("cTrader query_order failed: %s", err)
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
        """Fetch all open positions from cTrader account."""
        now = datetime.now(UTC)
        try:
            await self.ensure_authenticated()
            res = await self.transport.send_and_receive(
                PROTO_OA_RECONCILE_REQ, {"ctidTraderAccountId": self.config.account_id}
            )
            raw_positions = res.get("position", [])
            positions: list[BrokerPosition] = []

            for p in raw_positions:
                symbol = p.get("symbolName", "UNKNOWN")
                qty = Decimal(str(p.get("volume", 0))) / Decimal("100000")
                entry_px = Decimal(str(p.get("price", "0.0")))
                curr_px = Decimal(str(p.get("currentPrice", entry_px)))
                unrealized = Decimal(str(p.get("unrealizedPnl", "0.0")))

                positions.append(
                    BrokerPosition(
                        symbol=symbol,
                        quantity=qty,
                        entry_price=entry_px,
                        current_price=curr_px,
                        unrealized_pnl=unrealized,
                        updated_at=now,
                    )
                )
            return positions
        except Exception as err:
            logger.error("cTrader fetch_open_positions error: %s", err)
            return []

    async def fetch_account_balances(self) -> Sequence[BrokerBalance]:
        """Fetch balance and equity details from cTrader account."""
        now = datetime.now(UTC)
        try:
            await self.ensure_authenticated()
            res = await self.transport.send_and_receive(
                PROTO_OA_TRADER_REQ, {"ctidTraderAccountId": self.config.account_id}
            )
            trader = res.get("trader", {})
            currency = trader.get("depositCurrency", "USD")

            balance = Decimal(str(trader.get("balance", 0))) / Decimal("100")
            equity = Decimal(str(trader.get("equity", 0))) / Decimal("100")
            free_margin = Decimal(str(trader.get("freeMargin", 0))) / Decimal("100")
            locked = max(Decimal("0"), equity - free_margin)

            return [
                BrokerBalance(
                    currency=currency,
                    total=balance,
                    available=free_margin,
                    locked=locked,
                    updated_at=now,
                )
            ]
        except Exception as err:
            logger.error("cTrader fetch_account_balances error: %s", err)
            return []

    @staticmethod
    def _map_execution_state(exec_type: str) -> BrokerOrderState:
        """Map cTrader execution types deterministically to BrokerOrderState."""
        mapping = {
            "ORDER_ACCEPTED": BrokerOrderState.OPEN,
            "ACCEPTED": BrokerOrderState.OPEN,
            "ORDER_FILLED": BrokerOrderState.FILLED,
            "FILLED": BrokerOrderState.FILLED,
            "ORDER_PARTIALLY_FILLED": BrokerOrderState.PARTIALLY_FILLED,
            "PARTIALLY_FILLED": BrokerOrderState.PARTIALLY_FILLED,
            "ORDER_CANCELLED": BrokerOrderState.CANCELLED,
            "CANCELLED": BrokerOrderState.CANCELLED,
            "ORDER_REJECTED": BrokerOrderState.REJECTED,
            "REJECTED": BrokerOrderState.REJECTED,
            "ORDER_EXPIRED": BrokerOrderState.EXPIRED,
            "EXPIRED": BrokerOrderState.EXPIRED,
        }
        return mapping.get(exec_type.upper(), BrokerOrderState.UNKNOWN)
