"""cTrader Open API 2.0 TLS Transport and binary protobuf framing (Phase 7 M2 / ADR-28)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import ssl
import struct
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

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
    CTraderAdapterConfig,
    CTraderTransportProtocol,
)

__all__ = [
    "ProtoMessage",
    "encode_varint",
    "decode_varint",
    "encode_proto_message",
    "decode_proto_message",
    "encode_frame",
    "decode_frame_length",
    "serialize_payload",
    "deserialize_payload",
    "CTraderTLSTransport",
]

logger = logging.getLogger(__name__)

# Request type to expected response type mapping for cTrader Open API
_DEFAULT_RESPONSE_TYPES: dict[int, int] = {
    PROTO_OA_APPLICATION_AUTH_REQ: PROTO_OA_APPLICATION_AUTH_RES,
    PROTO_OA_ACCOUNT_AUTH_REQ: PROTO_OA_ACCOUNT_AUTH_RES,
    PROTO_OA_NEW_ORDER_REQ: PROTO_OA_EXECUTION_EVENT,
    PROTO_OA_CANCEL_ORDER_REQ: PROTO_OA_EXECUTION_EVENT,
    PROTO_OA_RECONCILE_REQ: PROTO_OA_RECONCILE_RES,
    PROTO_OA_TRADER_REQ: PROTO_OA_TRADER_RES,
    PROTO_HEARTBEAT_EVENT: PROTO_HEARTBEAT_EVENT,
}


@dataclass(frozen=True)
class ProtoMessage:
    """cTrader Open API ProtoMessage envelope."""

    payload_type: int
    payload: bytes
    client_msg_id: str | None = None


def encode_varint(value: int) -> bytes:
    """Encode an unsigned integer as a protobuf varint."""
    if value < 0:
        raise ValueError("Varint values must be non-negative")
    bits = value & 0x7F
    value >>= 7
    out = bytearray()
    while value:
        out.append(0x80 | bits)
        bits = value & 0x7F
        value >>= 7
    out.append(bits)
    return bytes(out)


def decode_varint(data: bytes, offset: int = 0) -> tuple[int, int]:
    """Decode a protobuf varint from binary data returning (value, new_offset)."""
    res = 0
    shift = 0
    while offset < len(data):
        b = data[offset]
        offset += 1
        res |= (b & 0x7F) << shift
        if not (b & 0x80):
            return res, offset
        shift += 7
        if shift > 64:
            raise ValueError("Varint overflow (> 64 bits)")
    raise ValueError("Truncated varint stream")


def encode_proto_message(
    payload_type: int,
    payload: bytes,
    client_msg_id: str | None = None,
) -> bytes:
    """Encode ProtoMessage envelope into raw protobuf wire bytes.

    Field 1: uint32 payloadType (tag: 8)
    Field 2: bytes payload (tag: 18)
    Field 3: string clientMsgId (tag: 26)
    """
    buf = bytearray()
    # Field 1: payloadType
    buf.append(8)
    buf.extend(encode_varint(payload_type))

    # Field 2: payload (length-delimited)
    if payload:
        buf.append(18)
        buf.extend(encode_varint(len(payload)))
        buf.extend(payload)

    # Field 3: clientMsgId (length-delimited)
    if client_msg_id:
        msg_id_bytes = client_msg_id.encode("utf-8")
        buf.append(26)
        buf.extend(encode_varint(len(msg_id_bytes)))
        buf.extend(msg_id_bytes)

    return bytes(buf)


def decode_proto_message(data: bytes) -> ProtoMessage:
    """Decode raw protobuf bytes into ProtoMessage envelope."""
    offset = 0
    payload_type = 0
    payload = b""
    client_msg_id: str | None = None

    while offset < len(data):
        tag, offset = decode_varint(data, offset)
        field_num = tag >> 3
        wire_type = tag & 0x07

        if wire_type == 0:  # Varint
            val, offset = decode_varint(data, offset)
            if field_num == 1:
                payload_type = val
        elif wire_type == 2:  # Length-delimited
            length, offset = decode_varint(data, offset)
            if offset + length > len(data):
                raise ValueError("Length-delimited field exceeds payload bounds")
            field_bytes = data[offset : offset + length]
            offset += length
            if field_num == 2:
                payload = field_bytes
            elif field_num == 3:
                client_msg_id = field_bytes.decode("utf-8", errors="replace")
        elif wire_type == 1:  # 64-bit fixed
            offset += 8
        elif wire_type == 5:  # 32-bit fixed
            offset += 4
        else:
            raise ValueError(f"Unsupported protobuf wire type: {wire_type}")

    return ProtoMessage(
        payload_type=payload_type,
        payload=payload,
        client_msg_id=client_msg_id,
    )


def encode_frame(proto_bytes: bytes) -> bytes:
    """Wrap ProtoMessage bytes in 4-byte big-endian length prefix."""
    return struct.pack(">I", len(proto_bytes)) + proto_bytes


def decode_frame_length(header_bytes: bytes) -> int:
    """Decode 4-byte big-endian frame length prefix."""
    if len(header_bytes) != 4:
        raise ValueError(f"Header must be exactly 4 bytes, got {len(header_bytes)}")
    length: int = struct.unpack(">I", header_bytes)[0]
    return length


def serialize_payload(payload: dict[str, Any] | bytes) -> bytes:
    """Serialize payload dictionary or raw bytes for wire transmission."""
    if isinstance(payload, bytes):
        return payload
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def deserialize_payload(payload_bytes: bytes) -> dict[str, Any]:
    """Deserialize payload bytes into dictionary (JSON or protobuf fields)."""
    if not payload_bytes:
        return {}

    # Attempt JSON decoding first
    trimmed = payload_bytes.strip()
    if (trimmed.startswith(b"{") and trimmed.endswith(b"}")) or (
        trimmed.startswith(b"[") and trimmed.endswith(b"]")
    ):
        try:
            parsed = json.loads(payload_bytes.decode("utf-8"))
            if isinstance(parsed, dict):
                return parsed
            return {"data": parsed}
        except (json.JSONDecodeError, UnicodeDecodeError):
            pass

    # Generic protobuf field parser fallback
    result: dict[str, Any] = {}
    offset = 0
    while offset < len(payload_bytes):
        try:
            tag, offset = decode_varint(payload_bytes, offset)
            field_num = tag >> 3
            wire_type = tag & 0x07
            if wire_type == 0:
                val, offset = decode_varint(payload_bytes, offset)
                result[f"field_{field_num}"] = val
            elif wire_type == 2:
                length, offset = decode_varint(payload_bytes, offset)
                val_bytes = payload_bytes[offset : offset + length]
                offset += length
                try:
                    result[f"field_{field_num}"] = val_bytes.decode("utf-8")
                except UnicodeDecodeError:
                    result[f"field_{field_num}"] = val_bytes
            elif wire_type == 1:
                val_fixed64 = struct.unpack("<d", payload_bytes[offset : offset + 8])[0]
                offset += 8
                result[f"field_{field_num}"] = val_fixed64
            elif wire_type == 5:
                val_fixed32 = struct.unpack("<f", payload_bytes[offset : offset + 4])[0]
                offset += 4
                result[f"field_{field_num}"] = val_fixed32
            else:
                break
        except Exception:
            break

    return result


class CTraderTLSTransport(CTraderTransportProtocol):
    """Production asynchronous TLS transport client for cTrader Open API 2.0.

    Handles 4-byte big-endian framing, ProtoMessage envelope encoding/decoding,
    keepalive ping/pong heartbeats, and async request-response multiplexing.
    """

    def __init__(
        self,
        config: CTraderAdapterConfig | None = None,
        ssl_context: ssl.SSLContext | None = None,
        host: str | None = None,
        port: int | None = None,
        use_ssl: bool = True,
        auto_heartbeat: bool = True,
    ) -> None:
        self.config = config or CTraderAdapterConfig()
        self.host = host or self.config.host
        self.port = port or self.config.port
        self.use_ssl = use_ssl
        self.ssl_context = ssl_context
        self.auto_heartbeat = auto_heartbeat

        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._connected = False
        self._write_lock = asyncio.Lock()

        self._reader_task: asyncio.Task[None] | None = None
        self._heartbeat_task: asyncio.Task[None] | None = None

        self._pending_requests: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._pending_by_type: dict[int, list[asyncio.Future[dict[str, Any]]]] = {}
        self._msg_counter = 0

    def is_connected(self) -> bool:
        """Return True if connection is actively established and open."""
        return self._connected and self._writer is not None and not self._writer.is_closing()

    async def connect(self) -> None:
        """Establish TLS or TCP stream connection to cTrader host."""
        if self.is_connected():
            return

        ctx: ssl.SSLContext | None = None
        if self.use_ssl:
            ctx = self.ssl_context if self.ssl_context is not None else ssl.create_default_context()

        logger.info(
            "Connecting to cTrader Open API at %s:%d (ssl=%s)",
            self.host,
            self.port,
            self.use_ssl,
        )
        self._reader, self._writer = await asyncio.open_connection(
            host=self.host,
            port=self.port,
            ssl=ctx,
        )
        self._connected = True

        # Spawn background reader loop
        self._reader_task = asyncio.create_task(self._reader_loop())

        # Spawn keepalive heartbeat loop if enabled
        if self.auto_heartbeat and self.config.heartbeat_interval_sec > 0:
            self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())

    async def disconnect(self) -> None:
        """Gracefully disconnect transport and terminate background tasks."""
        self._connected = False

        if self._heartbeat_task and not self._heartbeat_task.done():
            self._heartbeat_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._heartbeat_task
            self._heartbeat_task = None

        if self._writer is not None:
            try:
                self._writer.close()
                await self._writer.wait_closed()
            except Exception as err:
                logger.debug("Error closing cTrader socket writer: %s", err)
            self._writer = None

        if self._reader_task and not self._reader_task.done():
            self._reader_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reader_task
            self._reader_task = None

        self._reader = None

        # Fail any pending in-flight requests closed
        exc = ConnectionResetError("cTrader transport disconnected")
        for fut in list(self._pending_requests.values()):
            if not fut.done():
                fut.set_exception(exc)
        self._pending_requests.clear()

        for futures in self._pending_by_type.values():
            for fut in futures:
                if not fut.done():
                    fut.set_exception(exc)
        self._pending_by_type.clear()

    async def send_and_receive(
        self,
        payload_type: int,
        payload: dict[str, Any],
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Send framed ProtoMessage and await matching response payload."""
        if not self.is_connected() or self._writer is None:
            raise ConnectionError("cTrader transport is not connected")

        self._msg_counter += 1
        client_msg_id = f"ct_{self._msg_counter}_{uuid4().hex[:8]}"

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending_requests[client_msg_id] = fut

        expected_resp_type = _DEFAULT_RESPONSE_TYPES.get(payload_type)
        if expected_resp_type is not None:
            self._pending_by_type.setdefault(expected_resp_type, []).append(fut)

        try:
            payload_bytes = serialize_payload(payload)
            proto_bytes = encode_proto_message(
                payload_type=payload_type,
                payload=payload_bytes,
                client_msg_id=client_msg_id,
            )
            frame = encode_frame(proto_bytes)

            async with self._write_lock:
                self._writer.write(frame)
                await self._writer.drain()

            wait_timeout = timeout if timeout is not None else self.config.timeout_seconds
            return await asyncio.wait_for(fut, timeout=wait_timeout)

        except TimeoutError:
            logger.warning(
                "cTrader send_and_receive timeout on payloadType %d (clientMsgId: %s)",
                payload_type,
                client_msg_id,
            )
            raise
        except (ConnectionError, OSError) as err:
            logger.error("cTrader socket error during send_and_receive: %s", err)
            raise
        finally:
            self._pending_requests.pop(client_msg_id, None)
            if expected_resp_type is not None and expected_resp_type in self._pending_by_type:
                q = self._pending_by_type[expected_resp_type]
                if fut in q:
                    q.remove(fut)

    async def send_raw_frame(self, frame_bytes: bytes) -> None:
        """Send raw framed bytes directly over wire."""
        if not self.is_connected() or self._writer is None:
            raise ConnectionError("cTrader transport is not connected")
        async with self._write_lock:
            self._writer.write(frame_bytes)
            await self._writer.drain()

    async def _reader_loop(self) -> None:
        """Background coroutine reading and dispatching 4-byte framed messages."""
        reader = self._reader
        if reader is None:
            return

        try:
            while self._connected:
                header = await reader.readexactly(4)
                frame_len = decode_frame_length(header)
                if frame_len <= 0 or frame_len > 16 * 1024 * 1024:
                    raise ValueError(f"Invalid frame length received: {frame_len}")

                body = await reader.readexactly(frame_len)
                proto_msg = decode_proto_message(body)
                payload_dict = deserialize_payload(proto_msg.payload)

                resp: dict[str, Any] = {
                    "payloadType": proto_msg.payload_type,
                    **payload_dict,
                }

                # Server ping keepalive: automatically pong back
                if proto_msg.payload_type == PROTO_HEARTBEAT_EVENT and (
                    not proto_msg.client_msg_id
                    or proto_msg.client_msg_id not in self._pending_requests
                ):
                    try:
                        pong_proto = encode_proto_message(
                            payload_type=PROTO_HEARTBEAT_EVENT,
                            payload=b"",
                            client_msg_id=proto_msg.client_msg_id,
                        )
                        await self.send_raw_frame(encode_frame(pong_proto))
                    except Exception as err:
                        logger.debug("Failed auto-pong response: %s", err)

                # Match by client_msg_id
                matched_fut: asyncio.Future[dict[str, Any]] | None = None
                if proto_msg.client_msg_id and proto_msg.client_msg_id in self._pending_requests:
                    matched_fut = self._pending_requests[proto_msg.client_msg_id]

                # Match by payloadType queue if not matched by ID
                if matched_fut is None:
                    q = self._pending_by_type.get(proto_msg.payload_type)
                    if q:
                        matched_fut = q.pop(0)

                if matched_fut is not None and not matched_fut.done():
                    matched_fut.set_result(resp)

        except (asyncio.IncompleteReadError, ConnectionResetError, OSError) as err:
            logger.warning("cTrader connection dropped in reader loop: %s", err)
        except asyncio.CancelledError:
            pass
        except Exception as err:
            logger.error("Unexpected error in cTrader reader loop: %s", err)
        finally:
            self._connected = False
            drop_exc = ConnectionResetError("cTrader connection dropped in reader loop")
            for fut in list(self._pending_requests.values()):
                if not fut.done():
                    fut.set_exception(drop_exc)
            self._pending_requests.clear()
            for futures in self._pending_by_type.values():
                for fut in futures:
                    if not fut.done():
                        fut.set_exception(drop_exc)
            self._pending_by_type.clear()

    async def _heartbeat_loop(self) -> None:
        """Background coroutine sending periodic heartbeat ping to broker."""
        interval = self.config.heartbeat_interval_sec
        try:
            while self._connected:
                await asyncio.sleep(interval)
                if not self.is_connected():
                    break
                try:
                    await self.send_and_receive(
                        PROTO_HEARTBEAT_EVENT,
                        {},
                        timeout=min(interval, 5.0),
                    )
                except Exception as err:
                    logger.warning("cTrader keepalive heartbeat failed: %s", err)
        except asyncio.CancelledError:
            pass
