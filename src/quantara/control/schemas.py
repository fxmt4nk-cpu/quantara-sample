"""Pydantic v2 telemetry & control schemas for Quantara Web Dashboard (ADR-12)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "CandleFrame",
    "FVGOverlay",
    "SwingExtreme",
    "AccountSnapshot",
    "PositionBlotterRow",
    "FleetStrategyStatus",
    "SnapshotMessage",
    "BarUpdateMessage",
    "RiskPulseMessage",
    "PositionUpdateMessage",
    "EmergencyCommand",
    "PongMessage",
]


class CandleFrame(BaseModel):
    """OHLCV bar. All price/volume fields are Decimal-stringified (ADR-12).
    ADR-14: is_closed=True for historical bars; False for the single live open bar.
    """

    model_config = ConfigDict(frozen=True)

    time: int
    open: str
    high: str
    low: str
    close: str
    volume: str
    is_closed: bool


class FVGOverlay(BaseModel):
    """Fair Value Gap overlay annotation."""

    model_config = ConfigDict(frozen=True)

    id: str
    top: str
    bottom: str
    start_time: int
    type: Literal["bullish", "bearish"]


class SwingExtreme(BaseModel):
    """Swing high/low overlay annotation."""

    model_config = ConfigDict(frozen=True)

    time: int
    price: str
    type: Literal["swing_high", "swing_low"]


class AccountSnapshot(BaseModel):
    """Full account state snapshot. All monetary fields are Decimal strings (ADR-12)."""

    model_config = ConfigDict(frozen=True)

    balance: str
    equity: str
    peak_balance: str
    drawdown_pct: str
    max_drawdown_limit_pct: str
    margin_used: str
    margin_free: str


class PositionBlotterRow(BaseModel):
    """Single open position entry for the trade blotter."""

    model_config = ConfigDict(frozen=True)

    ticket: int
    strategy_id: str
    symbol: str
    side: Literal["BUY", "SELL"]
    lots: str
    open_price: str
    current_price: str
    sl: str
    tp: str
    be_ratchet_active: bool
    unrealized_pnl: str


class FleetStrategyStatus(BaseModel):
    """Per-strategy performance row for fleet matrix panel."""

    model_config = ConfigDict(frozen=True)

    strategy_id: str
    session: str
    state: str
    pnl_today: str
    win_rate_pct: str


class SnapshotMessage(BaseModel):
    """Initial WebSocket handshake: full state backfill (ADR-14: closed bars + one open)."""

    model_config = ConfigDict(frozen=True)

    type: Literal["snapshot"] = "snapshot"
    timestamp: str
    symbol: str
    timeframe: str
    account: AccountSnapshot
    candles: list[CandleFrame]
    overlays: dict[str, list[FVGOverlay] | list[SwingExtreme]]
    positions: list[PositionBlotterRow]
    fleet_status: list[FleetStrategyStatus]


class BarUpdateMessage(BaseModel):
    """Incremental tick: active bar mutation or bar close + new open (ADR-14)."""

    model_config = ConfigDict(frozen=True)

    type: Literal["bar_update"] = "bar_update"
    timestamp: str
    symbol: str
    candle: CandleFrame


class RiskPulseMessage(BaseModel):
    """High-frequency portfolio & risk state tick. All monetary fields Decimal strings."""

    model_config = ConfigDict(frozen=True)

    type: Literal["risk_pulse"] = "risk_pulse"
    timestamp: str
    balance: str
    equity: str
    drawdown_pct: str
    open_lots_total: str
    floating_pnl_total: str


class PositionUpdateMessage(BaseModel):
    """Single position mutation (blotter event). event: OPENED | MODIFIED | CLOSED."""

    model_config = ConfigDict(frozen=True)

    type: Literal["position_update"] = "position_update"
    timestamp: str
    event: Literal["OPENED", "MODIFIED", "CLOSED"]
    position: dict[str, str | int | bool]


class PongMessage(BaseModel):
    """Ping-pong response for RTT measurement."""

    model_config = ConfigDict(frozen=True)

    type: Literal["pong"] = "pong"
    server_time: int
    client_time: int


class EmergencyCommand(BaseModel):
    """Authenticated emergency control payload for POST /api/v1/control/emergency."""

    model_config = ConfigDict(frozen=True)

    command: Literal["PAUSE_TRADING", "RESUME_FLEET", "FLATTEN_ALL"]
    confirmation_key: str = Field(
        ...,
        description="Must match 'CONFIRM_<COMMAND>' to prevent accidental execution.",
    )
    reason: str
