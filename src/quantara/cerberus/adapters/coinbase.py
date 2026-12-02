"""Coinbase Advanced Sandbox broker adapter (Phase 6 M5 / ADR-25)."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable

from quantara.cerberus.adapters.protocol import (
    BrokerAdapter,
    BrokerBalance,
    BrokerCancelAck,
    BrokerOrderAck,
    BrokerOrderState,
    BrokerOrderStatus,
    BrokerPosition,
)
from quantara.fortress.types import ApprovedOrderIntent, OrderSide, OrderType
from quantara.market_data import _as_decimal

__all__ = [
    "HttpTransportProtocol",
    "MockHttpTransport",
    "CoinbaseSandboxConfig",
    "CoinbaseSandboxAdapter",
]


@runtime_checkable
class HttpTransportProtocol(Protocol):
    """Protocol for asynchronous HTTP client transport."""

    async def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None = None,
    ) -> tuple[int, dict[str, Any]]: ...


@dataclass
class MockHttpTransport(HttpTransportProtocol):
    """In-memory mock HTTP transport for deterministic testing and sandbox simulation."""

    responses: dict[str, tuple[int, dict[str, Any]]] = field(default_factory=dict)
    calls: list[tuple[str, str, dict[str, str], bytes | None]] = field(default_factory=list)
    raise_timeout_on_paths: set[str] = field(default_factory=set)

    def set_response(self, method: str, path: str, status_code: int, data: dict[str, Any]) -> None:
        key = f"{method.upper()}:{path}"
        self.responses[key] = (status_code, data)

    async def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None = None,
    ) -> tuple[int, dict[str, Any]]:
        self.calls.append((method, url, headers, body))
        path = url.split(".com")[-1] if ".com" in url else url

        if any(p in path for p in self.raise_timeout_on_paths):
            raise TimeoutError(f"Simulated network timeout on {path}")

        key = f"{method.upper()}:{path}"
        if key in self.responses:
            return self.responses[key]

        # Default fallback responses for sandbox simulation
        if method.upper() == "POST" and "/orders" in path:
            body_dict = json.loads(body.decode()) if body else {}
            client_oid = body_dict.get("client_order_id", "sim_client_oid")
            return 200, {
                "success": True,
                "success_response": {
                    "order_id": f"cb_{int(time.time() * 1000)}",
                    "product_id": body_dict.get("product_id", "BTC-USD"),
                    "side": body_dict.get("side", "BUY"),
                    "client_order_id": client_oid,
                },
            }
        elif method.upper() == "GET" and "/orders/historical" in path:
            return 200, {
                "order": {
                    "order_id": "cb_mock_order_123",
                    "client_order_id": path.split("/")[-1],
                    "status": "OPEN",
                    "side": "BUY",
                    "order_type": "MARKET",
                    "filled_size": "0.0",
                    "total_fees": "0.0",
                    "average_filled_price": "0.0",
                }
            }
        elif method.upper() == "GET" and "/accounts" in path:
            return 200, {
                "accounts": [
                    {
                        "currency": "USD",
                        "available_balance": {"value": "50000.00"},
                        "hold": {"value": "0.00"},
                    },
                    {
                        "currency": "BTC",
                        "available_balance": {"value": "1.50"},
                        "hold": {"value": "0.00"},
                    },
                ]
            }

        return 404, {"error": "Not found in mock transport"}


@dataclass(frozen=True)
class CoinbaseSandboxConfig:
    """Configuration for Coinbase Advanced Sandbox adapter."""

    api_key: str = "sandbox_key_default"
    api_secret: str = "sandbox_secret_default"
    base_url: str = "https://api-public.sandbox.exchange.coinbase.com"
    default_product_id: str = "BTC-USD"
    timeout_seconds: float = 5.0


class CoinbaseSandboxAdapter(BrokerAdapter):
    """Adapter for Coinbase Advanced Trade Sandbox endpoints (ADR-25)."""

    def __init__(
        self,
        config: CoinbaseSandboxConfig | None = None,
        transport: HttpTransportProtocol | None = None,
    ) -> None:
        self.config = config or CoinbaseSandboxConfig()
        self.transport = transport or MockHttpTransport()
        self._order_mappings: dict[str, str] = {}  # client_order_id -> broker_order_id

    def _sign_request(self, timestamp: str, method: str, path: str, body: str = "") -> str:
        """Compute HMAC-SHA256 signature for Coinbase Advanced API authentication."""
        message = f"{timestamp}{method.upper()}{path}{body}"
        secret_bytes = self.config.api_secret.encode("utf-8")
        sig = hmac.new(secret_bytes, message.encode("utf-8"), hashlib.sha256).hexdigest()
        return sig

    def _build_headers(self, method: str, path: str, body_str: str = "") -> dict[str, str]:
        """Build required Coinbase API headers."""
        ts = str(int(time.time()))
        sig = self._sign_request(ts, method, path, body_str)
        return {
            "Content-Type": "application/json",
            "CB-ACCESS-KEY": self.config.api_key,
            "CB-ACCESS-SIGN": sig,
            "CB-ACCESS-TIMESTAMP": ts,
        }

    async def submit_order(self, intent: ApprovedOrderIntent) -> BrokerOrderAck:
        """Format and transmit order request to Coinbase Advanced Sandbox."""
        client_order_id = f"ord_{intent.intent.idempotency_key[:24]}"
        path = "/api/v3/brokerage/orders"
        url = f"{self.config.base_url}{path}"

        side_str = "BUY" if intent.intent.side == OrderSide.BUY else "SELL"
        order_config: dict[str, Any] = {}
        if intent.intent.order_type == OrderType.MARKET:
            order_config["market_market_ioc"] = {"base_size": str(intent.intent.quantity)}
        else:
            assert intent.intent.limit_price is not None
            order_config["limit_limit_gtc"] = {
                "base_size": str(intent.intent.quantity),
                "limit_price": str(intent.intent.limit_price),
                "post_only": False,
            }

        payload = {
            "client_order_id": client_order_id,
            "product_id": self.config.default_product_id,
            "side": side_str,
            "order_configuration": order_config,
        }
        body_str = json.dumps(payload)
        headers = self._build_headers("POST", path, body_str)

        try:
            status_code, resp_data = await self.transport.request(
                "POST", url, headers, body_str.encode("utf-8")
            )
        except TimeoutError:
            # Network timeout flags UNKNOWN state immediately
            return BrokerOrderAck(
                client_order_id=client_order_id,
                broker_order_id="unknown",
                state=BrokerOrderState.UNKNOWN,
                submitted_at=datetime.now(UTC),
                message="Network timeout during order submission",
            )
        except Exception as ex:
            return BrokerOrderAck(
                client_order_id=client_order_id,
                broker_order_id="unknown",
                state=BrokerOrderState.UNKNOWN,
                submitted_at=datetime.now(UTC),
                message=f"Transport error: {ex}",
            )

        if status_code in (200, 201) and resp_data.get("success", False):
            success_info = resp_data.get("success_response", {})
            broker_order_id = str(success_info.get("order_id", f"cb_{client_order_id}"))
            self._order_mappings[client_order_id] = broker_order_id
            return BrokerOrderAck(
                client_order_id=client_order_id,
                broker_order_id=broker_order_id,
                state=BrokerOrderState.OPEN,
                submitted_at=datetime.now(UTC),
            )

        # Rejection or failure response
        err_msg = str(
            resp_data.get("error_response", {}).get("message", resp_data.get("message", "Rejected"))
        )
        return BrokerOrderAck(
            client_order_id=client_order_id,
            broker_order_id="rejected",
            state=BrokerOrderState.REJECTED,
            submitted_at=datetime.now(UTC),
            message=err_msg,
        )

    async def cancel_order(self, client_order_id: str) -> BrokerCancelAck:
        """Cancel order via Coinbase Sandbox API."""
        broker_order_id = self._order_mappings.get(client_order_id)
        path = "/api/v3/brokerage/orders/batch_cancel"
        url = f"{self.config.base_url}{path}"

        order_ids = [broker_order_id] if broker_order_id else []
        payload = {"order_ids": order_ids}
        body_str = json.dumps(payload)
        headers = self._build_headers("POST", path, body_str)

        try:
            status_code, resp_data = await self.transport.request(
                "POST", url, headers, body_str.encode("utf-8")
            )
        except Exception as ex:
            return BrokerCancelAck(
                client_order_id=client_order_id,
                broker_order_id=broker_order_id,
                cancelled=False,
                timestamp=datetime.now(UTC),
                message=f"Transport error during cancellation: {ex}",
            )

        cancelled = status_code == 200 and resp_data.get("success", True)
        return BrokerCancelAck(
            client_order_id=client_order_id,
            broker_order_id=broker_order_id,
            cancelled=cancelled,
            timestamp=datetime.now(UTC),
        )

    async def query_order(self, client_order_id: str) -> BrokerOrderStatus:
        """Fetch authoritative order details from Coinbase Sandbox API."""
        broker_order_id = self._order_mappings.get(client_order_id, client_order_id)
        path = f"/api/v3/brokerage/orders/historical/{broker_order_id}"
        url = f"{self.config.base_url}{path}"
        headers = self._build_headers("GET", path)

        try:
            status_code, resp_data = await self.transport.request("GET", url, headers)
        except TimeoutError:
            # Query timeout returns UNKNOWN status
            return BrokerOrderStatus(
                client_order_id=client_order_id,
                broker_order_id=broker_order_id,
                state=BrokerOrderState.UNKNOWN,
                order_side="unknown",
                order_type="unknown",
                quantity=Decimal("0"),
                filled_qty=Decimal("0"),
                remaining_qty=Decimal("0"),
                avg_fill_price=None,
                fees=Decimal("0"),
                fee_currency="USD",
                updated_at=datetime.now(UTC),
            )

        if status_code != 200 or "order" not in resp_data:
            return BrokerOrderStatus(
                client_order_id=client_order_id,
                broker_order_id=broker_order_id,
                state=BrokerOrderState.UNKNOWN,
                order_side="unknown",
                order_type="unknown",
                quantity=Decimal("0"),
                filled_qty=Decimal("0"),
                remaining_qty=Decimal("0"),
                avg_fill_price=None,
                fees=Decimal("0"),
                fee_currency="USD",
                updated_at=datetime.now(UTC),
            )

        order_data = resp_data["order"]
        raw_status = str(order_data.get("status", "UNKNOWN")).upper()
        state_map = {
            "OPEN": BrokerOrderState.OPEN,
            "FILLED": BrokerOrderState.FILLED,
            "CANCELLED": BrokerOrderState.CANCELLED,
            "EXPIRED": BrokerOrderState.EXPIRED,
            "FAILED": BrokerOrderState.REJECTED,
        }
        state = state_map.get(raw_status, BrokerOrderState.UNKNOWN)

        filled_size = _as_decimal(order_data.get("filled_size", "0.0"), field_name="cb_filled_size")
        total_fees = _as_decimal(order_data.get("total_fees", "0.0"), field_name="cb_total_fees")
        avg_price_raw = order_data.get("average_filled_price")
        avg_price = (
            _as_decimal(avg_price_raw, field_name="cb_avg_price")
            if avg_price_raw and Decimal(str(avg_price_raw)) > Decimal("0")
            else None
        )

        return BrokerOrderStatus(
            client_order_id=client_order_id,
            broker_order_id=broker_order_id,
            state=state,
            order_side=str(order_data.get("side", "BUY")).lower(),
            order_type=str(order_data.get("order_type", "MARKET")).lower(),
            quantity=filled_size,
            filled_qty=filled_size,
            remaining_qty=Decimal("0"),
            avg_fill_price=avg_price,
            fees=total_fees,
            fee_currency="USD",
            updated_at=datetime.now(UTC),
        )

    async def fetch_open_positions(self) -> Sequence[BrokerPosition]:
        """Fetch open positions from Coinbase Sandbox API."""
        # For spot exchanges, positions map to asset balances against USD base
        balances = await self.fetch_account_balances()
        positions: list[BrokerPosition] = []
        now = datetime.now(UTC)
        for b in balances:
            if b.currency != "USD" and b.total > Decimal("0"):
                positions.append(
                    BrokerPosition(
                        symbol=b.currency,
                        quantity=b.total,
                        entry_price=Decimal("0.0"),
                        current_price=Decimal("0.0"),
                        unrealized_pnl=Decimal("0.0"),
                        updated_at=now,
                    )
                )
        return positions

    async def fetch_account_balances(self) -> Sequence[BrokerBalance]:
        """Fetch currency account balances from Coinbase Sandbox API."""
        path = "/api/v3/brokerage/accounts"
        url = f"{self.config.base_url}{path}"
        headers = self._build_headers("GET", path)

        status_code, resp_data = await self.transport.request("GET", url, headers)
        if status_code != 200 or "accounts" not in resp_data:
            return []

        now = datetime.now(UTC)
        results: list[BrokerBalance] = []
        for item in resp_data["accounts"]:
            curr = str(item.get("currency", "USD"))
            avail = _as_decimal(
                item.get("available_balance", {}).get("value", "0.0"), field_name=f"avail_{curr}"
            )
            hold = _as_decimal(item.get("hold", {}).get("value", "0.0"), field_name=f"hold_{curr}")
            total = avail + hold
            results.append(
                BrokerBalance(
                    currency=curr,
                    total=total,
                    available=avail,
                    locked=hold,
                    updated_at=now,
                )
            )

        return results
