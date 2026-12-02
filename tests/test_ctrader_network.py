"""Comprehensive verification tests for cTrader Open API 2.0 TLS Transport (Priority 2)."""

from __future__ import annotations

import asyncio
import contextlib
import os
import ssl
import subprocess
import tempfile
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from pydantic import SecretStr

from quantara.cerberus.adapters import (
    BrokerOrderState,
    CTraderAdapter,
    CTraderAdapterConfig,
    CTraderTLSTransport,
    ProtoMessage,
)
from quantara.cerberus.adapters.ctrader import (
    PROTO_HEARTBEAT_EVENT,
    PROTO_OA_ACCOUNT_AUTH_REQ,
    PROTO_OA_ACCOUNT_AUTH_RES,
    PROTO_OA_APPLICATION_AUTH_REQ,
    PROTO_OA_APPLICATION_AUTH_RES,
    PROTO_OA_CANCEL_ORDER_REQ,
    PROTO_OA_EXECUTION_EVENT,
    PROTO_OA_NEW_ORDER_REQ,
    PROTO_OA_RECONCILE_REQ,
    PROTO_OA_RECONCILE_RES,
    PROTO_OA_TRADER_REQ,
    PROTO_OA_TRADER_RES,
)
from quantara.cerberus.adapters.ctrader_transport import (
    decode_frame_length,
    decode_proto_message,
    decode_varint,
    deserialize_payload,
    encode_frame,
    encode_proto_message,
    encode_varint,
    serialize_payload,
)
from quantara.fortress.types import (
    ApprovedOrderIntent,
    OrderIntent,
    OrderSide,
    OrderType,
    TimeInForce,
)


def _make_approved_intent(
    side: OrderSide = OrderSide.BUY,
    order_type: OrderType = OrderType.MARKET,
    quantity: Decimal = Decimal("1.0"),
    limit_price: Decimal | None = None,
) -> ApprovedOrderIntent:
    intent = OrderIntent.create(
        intent_id=uuid4(),
        strategy_id=uuid4(),
        strategy_version="v1.0.0",
        account_id=uuid4(),
        instrument_id=uuid4(),
        side=side,
        order_type=order_type,
        quantity=quantity,
        limit_price=limit_price,
        time_in_force=TimeInForce.GTC if order_type == OrderType.LIMIT else TimeInForce.IOC,
        signal_timestamp=datetime.now(UTC),
        market_state_id="ms_test_network",
        feature_context_version="fc_v1",
        bar_start_ns=1_700_000_000_000_000_000,
    )
    return ApprovedOrderIntent.stamp(
        intent=intent,
        evaluation_id=uuid4(),
        policy_version="fortress.v1.0",
    )


# ---------------------------------------------------------------------------
# Unit Tests: Protobuf Codec & Binary Framing
# ---------------------------------------------------------------------------


def test_varint_encode_decode() -> None:
    test_values = [0, 1, 127, 128, 255, 300, 2100, 2106, 65535, 1_000_000]
    for val in test_values:
        encoded = encode_varint(val)
        decoded, offset = decode_varint(encoded)
        assert decoded == val
        assert offset == len(encoded)

    with pytest.raises(ValueError, match="non-negative"):
        encode_varint(-1)

    with pytest.raises(ValueError, match="Truncated varint"):
        decode_varint(b"\x80\x80")


def test_proto_message_roundtrip() -> None:
    # Full message with clientMsgId
    payload = b'{"status":"ok"}'
    encoded = encode_proto_message(
        payload_type=PROTO_OA_APPLICATION_AUTH_REQ,
        payload=payload,
        client_msg_id="req_999",
    )
    msg = decode_proto_message(encoded)
    assert isinstance(msg, ProtoMessage)
    assert msg.payload_type == PROTO_OA_APPLICATION_AUTH_REQ
    assert msg.payload == payload
    assert msg.client_msg_id == "req_999"

    # Minimal message without clientMsgId
    empty_enc = encode_proto_message(payload_type=PROTO_HEARTBEAT_EVENT, payload=b"")
    empty_msg = decode_proto_message(empty_enc)
    assert isinstance(empty_msg, ProtoMessage)
    assert empty_msg.payload_type == PROTO_HEARTBEAT_EVENT
    assert empty_msg.payload == b""
    assert empty_msg.client_msg_id is None


def test_frame_length_codec() -> None:
    data = b"hello_world"
    frame = encode_frame(data)
    assert len(frame) == len(data) + 4
    header = frame[:4]
    decoded_len = decode_frame_length(header)
    assert decoded_len == len(data)

    with pytest.raises(ValueError, match="exactly 4 bytes"):
        decode_frame_length(b"\x00\x00")


def test_payload_serialization_and_deserialization() -> None:
    payload_dict = {"clientOrderId": "ct_001", "volume": 100000}
    serialized = serialize_payload(payload_dict)
    deserialized = deserialize_payload(serialized)
    assert deserialized == payload_dict

    # Raw bytes payload pass-through
    raw = b"raw_data"
    assert serialize_payload(raw) == raw

    # Empty payload
    assert deserialize_payload(b"") == {}


# ---------------------------------------------------------------------------
# In-Memory Mock Socket Server
# ---------------------------------------------------------------------------


class MockSocketServer:
    """Mock asynchronous server simulating cTrader Open API 2.0 network framing."""

    def __init__(self, ssl_context: ssl.SSLContext | None = None) -> None:
        self.ssl_context = ssl_context
        self.server: asyncio.Server | None = None
        self.port: int = 0
        self.orders: dict[str, dict[str, Any]] = {}
        self.received_pings: int = 0
        self.simulate_timeout_on_types: set[int] = set()
        self.active_clients: set[asyncio.StreamWriter] = set()

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        self.active_clients.add(writer)
        try:
            while True:
                header = await reader.readexactly(4)
                length = decode_frame_length(header)
                body = await reader.readexactly(length)
                req_msg = decode_proto_message(body)
                req_payload = deserialize_payload(req_msg.payload)

                if req_msg.payload_type == PROTO_HEARTBEAT_EVENT:
                    self.received_pings += 1

                if req_msg.payload_type in self.simulate_timeout_on_types:
                    # Ignore and do not send response to simulate timeout
                    continue

                resp_type, resp_dict = self._process_request(req_msg.payload_type, req_payload)
                resp_payload = serialize_payload(resp_dict)
                resp_msg = encode_proto_message(
                    payload_type=resp_type,
                    payload=resp_payload,
                    client_msg_id=req_msg.client_msg_id,
                )
                writer.write(encode_frame(resp_msg))
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionResetError):
            pass
        finally:
            self.active_clients.discard(writer)
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    def _process_request(
        self,
        payload_type: int,
        payload: dict[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        if payload_type == PROTO_OA_APPLICATION_AUTH_REQ:
            return PROTO_OA_APPLICATION_AUTH_RES, {}

        if payload_type == PROTO_OA_ACCOUNT_AUTH_REQ:
            return PROTO_OA_ACCOUNT_AUTH_RES, {
                "ctidTraderAccountId": payload.get("ctidTraderAccountId", 12345678)
            }

        if payload_type == PROTO_HEARTBEAT_EVENT:
            return PROTO_HEARTBEAT_EVENT, {}

        if payload_type == PROTO_OA_NEW_ORDER_REQ:
            client_oid = str(payload.get("clientOrderId", "ct_default"))
            order_data = {
                "clientOrderId": client_oid,
                "orderId": f"net_ord_{len(self.orders) + 1}",
                "orderType": payload.get("orderType", "MARKET"),
                "tradeSide": payload.get("tradeSide", "BUY"),
                "volume": payload.get("volume", 100000),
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
            return PROTO_OA_EXECUTION_EVENT, {
                "executionType": order_data["executionType"],
                "order": order_data,
            }

        if payload_type == PROTO_OA_CANCEL_ORDER_REQ:
            client_oid = str(payload.get("clientOrderId", ""))
            if client_oid in self.orders:
                self.orders[client_oid]["orderStatus"] = "CANCELLED"
                self.orders[client_oid]["executionType"] = "ORDER_CANCELLED"
                return PROTO_OA_EXECUTION_EVENT, {
                    "executionType": "ORDER_CANCELLED",
                    "order": self.orders[client_oid],
                }
            return PROTO_OA_EXECUTION_EVENT, {
                "executionType": "ORDER_REJECTED",
                "errorCode": "NOT_FOUND",
            }

        if payload_type == PROTO_OA_RECONCILE_REQ:
            return PROTO_OA_RECONCILE_RES, {
                "order": list(self.orders.values()),
                "position": [
                    {
                        "symbolName": "BTCUSDT",
                        "volume": 100000,
                        "price": "64000.00",
                        "currentPrice": "65200.00",
                        "unrealizedPnl": "1200.00",
                    }
                ],
            }

        if payload_type == PROTO_OA_TRADER_REQ:
            return PROTO_OA_TRADER_RES, {
                "trader": {
                    "balance": 1000000,  # $10,000.00 in cents
                    "equity": 1000000,
                    "freeMargin": 1000000,
                    "depositCurrency": "USD",
                }
            }

        return payload_type, payload

    async def start(self) -> None:
        self.server = await asyncio.start_server(
            self._handle_client,
            host="127.0.0.1",
            port=0,
            ssl=self.ssl_context,
        )
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for client_writer in list(self.active_clients):
            client_writer.close()
        self.active_clients.clear()
        if self.server:
            self.server.close()
            with contextlib.suppress(Exception):
                await self.server.wait_closed()
            self.server = None


@pytest.fixture
async def mock_tcp_server() -> AsyncGenerator[MockSocketServer, None]:
    server = MockSocketServer(ssl_context=None)
    await server.start()
    yield server
    await server.stop()


# ---------------------------------------------------------------------------
# TCP Network Transport Integration Tests
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_tcp_transport_auth_and_heartbeat(mock_tcp_server: MockSocketServer) -> None:
    config = CTraderAdapterConfig(
        host="127.0.0.1",
        port=mock_tcp_server.port,
        timeout_seconds=2.0,
        heartbeat_interval_sec=0.2,
    )
    transport = CTraderTLSTransport(config=config, use_ssl=False, auto_heartbeat=True)

    assert not transport.is_connected()
    await transport.connect()
    assert transport.is_connected()

    # Application auth handshake
    app_res = await transport.send_and_receive(
        PROTO_OA_APPLICATION_AUTH_REQ,
        {"clientId": "test_id", "clientSecret": "test_sec"},
    )
    assert app_res.get("payloadType") == PROTO_OA_APPLICATION_AUTH_RES

    # Account auth handshake
    acc_res = await transport.send_and_receive(
        PROTO_OA_ACCOUNT_AUTH_REQ,
        {"ctidTraderAccountId": 12345678, "accessToken": "test_tok"},
    )
    assert acc_res.get("payloadType") == PROTO_OA_ACCOUNT_AUTH_RES
    assert acc_res.get("ctidTraderAccountId") == 12345678

    # Manual heartbeat ping
    hb_res = await transport.send_and_receive(PROTO_HEARTBEAT_EVENT, {})
    assert hb_res.get("payloadType") == PROTO_HEARTBEAT_EVENT

    # Wait for background heartbeat loop to fire
    await asyncio.sleep(0.5)
    assert mock_tcp_server.received_pings >= 2

    await transport.disconnect()
    assert not transport.is_connected()


@pytest.mark.anyio
async def test_tcp_transport_timeout_handling(mock_tcp_server: MockSocketServer) -> None:
    mock_tcp_server.simulate_timeout_on_types.add(PROTO_OA_NEW_ORDER_REQ)
    config = CTraderAdapterConfig(
        host="127.0.0.1",
        port=mock_tcp_server.port,
        timeout_seconds=0.2,
        heartbeat_interval_sec=0.0,
    )
    transport = CTraderTLSTransport(config=config, use_ssl=False, auto_heartbeat=False)
    await transport.connect()

    with pytest.raises(TimeoutError):
        await transport.send_and_receive(PROTO_OA_NEW_ORDER_REQ, {"volume": 100000})

    await transport.disconnect()


@pytest.mark.anyio
async def test_ctrader_adapter_wired_with_real_tcp_transport(
    mock_tcp_server: MockSocketServer,
) -> None:
    config = CTraderAdapterConfig(
        client_id=SecretStr("client_test"),
        client_secret=SecretStr("secret_test"),
        access_token=SecretStr("token_test"),
        account_id=12345678,
        host="127.0.0.1",
        port=mock_tcp_server.port,
        timeout_seconds=2.0,
        heartbeat_interval_sec=0.0,
    )
    transport = CTraderTLSTransport(config=config, use_ssl=False, auto_heartbeat=False)
    adapter = CTraderAdapter(config=config, transport=transport)

    # 1. Full authentication
    await adapter.ensure_authenticated()
    assert transport.is_connected()

    # 2. Market order submission
    intent_mkt = _make_approved_intent(
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Decimal("1.5"),
    )
    ack_mkt = await adapter.submit_order(intent_mkt)
    assert ack_mkt.state == BrokerOrderState.FILLED
    assert ack_mkt.client_order_id.startswith("ct_")

    # 3. Limit order submission and query
    intent_lmt = _make_approved_intent(
        side=OrderSide.SELL,
        order_type=OrderType.LIMIT,
        quantity=Decimal("0.5"),
        limit_price=Decimal("68000.00"),
    )
    ack_lmt = await adapter.submit_order(intent_lmt)
    assert ack_lmt.state == BrokerOrderState.OPEN

    status = await adapter.query_order(ack_lmt.client_order_id)
    assert status.state == BrokerOrderState.OPEN
    assert status.quantity == Decimal("0.5")

    # 4. Cancel limit order
    cancel_ack = await adapter.cancel_order(ack_lmt.client_order_id)
    assert cancel_ack.cancelled is True

    status_post_cancel = await adapter.query_order(ack_lmt.client_order_id)
    assert status_post_cancel.state == BrokerOrderState.CANCELLED

    # 5. Fetch balances & positions
    balances = await adapter.fetch_account_balances()
    assert len(balances) == 1
    assert balances[0].currency == "USD"
    assert balances[0].total == Decimal("10000.00")

    positions = await adapter.fetch_open_positions()
    assert len(positions) == 1
    assert positions[0].symbol == "BTCUSDT"
    assert positions[0].unrealized_pnl == Decimal("1200.00")

    # 6. Heartbeat
    hb_ok = await adapter.send_heartbeat()
    assert hb_ok is True

    await transport.disconnect()


@pytest.mark.anyio
async def test_ctrader_adapter_fail_closed_unknown_on_abrupt_disconnect(
    mock_tcp_server: MockSocketServer,
) -> None:
    config = CTraderAdapterConfig(
        host="127.0.0.1",
        port=mock_tcp_server.port,
        timeout_seconds=1.0,
        heartbeat_interval_sec=0.0,
    )
    transport = CTraderTLSTransport(config=config, use_ssl=False, auto_heartbeat=False)
    adapter = CTraderAdapter(config=config, transport=transport)

    await adapter.ensure_authenticated()

    # Abruptly stop the server
    await mock_tcp_server.stop()

    intent = _make_approved_intent(side=OrderSide.BUY, order_type=OrderType.MARKET)
    ack = await adapter.submit_order(intent)

    # Indeterminate state strictly maps to UNKNOWN fail-closed
    assert ack.state == BrokerOrderState.UNKNOWN
    assert ack.broker_order_id == "unknown_network_pending"


# ---------------------------------------------------------------------------
# TLS Encrypted Socket Server Tests
# ---------------------------------------------------------------------------


@pytest.fixture
def tls_certificates() -> tuple[str, str]:
    """Generate self-signed certificate and key pair via openssl CLI."""
    temp_dir = tempfile.mkdtemp()
    cert_path = os.path.join(temp_dir, "cert.pem")
    key_path = os.path.join(temp_dir, "key.pem")

    cmd = [
        "openssl",
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-keyout",
        key_path,
        "-out",
        cert_path,
        "-days",
        "1",
        "-nodes",
        "-subj",
        "/CN=127.0.0.1",
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return cert_path, key_path


@pytest.mark.anyio
async def test_tls_transport_encrypted_socket_lifecycle(
    tls_certificates: tuple[str, str],
) -> None:
    cert_path, key_path = tls_certificates

    # Server TLS context
    server_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ssl.load_cert_chain(certfile=cert_path, keyfile=key_path)

    mock_tls_server = MockSocketServer(ssl_context=server_ssl)
    await mock_tls_server.start()

    # Client TLS context trusting self-signed cert
    client_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client_ssl.load_verify_locations(cafile=cert_path)
    client_ssl.check_hostname = False

    config = CTraderAdapterConfig(
        host="127.0.0.1",
        port=mock_tls_server.port,
        timeout_seconds=2.0,
        heartbeat_interval_sec=0.0,
    )
    transport = CTraderTLSTransport(
        config=config,
        ssl_context=client_ssl,
        use_ssl=True,
        auto_heartbeat=False,
    )

    try:
        await transport.connect()
        assert transport.is_connected()

        # Send heartbeat over TLS
        res = await transport.send_and_receive(PROTO_HEARTBEAT_EVENT, {})
        assert res.get("payloadType") == PROTO_HEARTBEAT_EVENT

        # Auth over TLS
        app_res = await transport.send_and_receive(
            PROTO_OA_APPLICATION_AUTH_REQ,
            {"clientId": "tls_client", "clientSecret": "tls_sec"},
        )
        assert app_res.get("payloadType") == PROTO_OA_APPLICATION_AUTH_RES

    finally:
        await transport.disconnect()
        await mock_tls_server.stop()
        os.remove(cert_path)
        os.remove(key_path)
        os.rmdir(os.path.dirname(cert_path))
