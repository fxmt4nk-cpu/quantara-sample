"""FastAPI router: REST endpoints, WebSocket hub, and dashboard HTML delivery.

Serves the Quantara Web Trading Terminal at / with sub-millisecond WS telemetry.
Auth gate: X-Quantara-Key header OR ?token= query param (HMAC compare).
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi import (
    Depends,
    FastAPI,
    HTTPException,
    Request,
    WebSocket,
    status,
)
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from starlette.websockets import WebSocketDisconnect

from quantara.control.auth import get_master_token, verify_founder_token
from quantara.strategies.spec import classify_strategy_origin
from quantara.telemetry.broadcaster import ConnectionManager

__all__ = ["app", "broadcaster", "create_app"]

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Global broadcaster instance (imported by daemon.py for hook injection)
# ---------------------------------------------------------------------------

broadcaster: ConnectionManager = ConnectionManager()

# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------

_TEMPLATES_DIR = Path(__file__).resolve().parents[3] / "templates"


def _get_templates() -> Jinja2Templates:
    return Jinja2Templates(directory=str(_TEMPLATES_DIR))


# ---------------------------------------------------------------------------
# FastAPI app factory
# ---------------------------------------------------------------------------

_start_time: float = time.time()


def create_app(
    store: Any | None = None,
    adapter: Any | None = None,
    kill_switch: Any | None = None,
    fortress_config: Any | None = None,
) -> FastAPI:
    """Create and configure the Quantara web terminal FastAPI application.

    Args:
        store: AtlasOperationsStore instance (injected by daemon at startup).
        adapter: Broker adapter for live positions/balance queries.
        kill_switch: KillSwitchManager for emergency actions.
        fortress_config: FortressConfig for drawdown limits.
    """
    application = FastAPI(
        title="Quantara Operations Terminal",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
    )

    # Attach live system references for route handlers
    application.state.store = store
    application.state.adapter = adapter
    application.state.kill_switch = kill_switch
    application.state.fortress_config = fortress_config

    # ---------------------------------------------------------------------------
    # Routes
    # ---------------------------------------------------------------------------

    @application.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def dashboard_root(
        request: Request,
        _token: str = Depends(verify_founder_token),
    ) -> HTMLResponse:
        """Serve the Quantara Institutional Trading Terminal HTML."""
        templates = _get_templates()
        token_val = request.query_params.get("token") or request.headers.get("X-Quantara-Key", "")
        return templates.TemplateResponse(
            request=request,
            name="dashboard.html",
            context={"ws_token": token_val},
        )

    @application.get("/health", include_in_schema=False)
    async def health() -> JSONResponse:
        """Health probe — no auth required."""
        uptime = int(time.time() - _start_time)
        store_ref = application.state.store
        broker_ok = False
        if store_ref is not None:
            acc = store_ref.accounts.get("ACC-VANTAGE")
            broker_ok = acc is not None and acc.equity > Decimal("0")
        return JSONResponse(
            {
                "status": "UP",
                "broker_connected": broker_ok,
                "engine_uptime_seconds": uptime,
                "ws_clients": broadcaster.connection_count,
            }
        )

    @application.get(
        "/api/v1/state",
        dependencies=[Depends(verify_founder_token)],
    )
    async def get_state(include_test: bool = False) -> JSONResponse:
        """Full JSON snapshot of fleet state, positions, and account."""
        store_ref = application.state.store
        if store_ref is None:
            return JSONResponse({"error": "Engine store not connected"}, status_code=503)

        acc = store_ref.accounts.get("ACC-VANTAGE")
        risk = store_ref.get_risk_overview()

        positions_out = []
        for pos in store_ref.positions.values():
            if not include_test and classify_strategy_origin(getattr(pos, "strategy_id", "")) != "production":
                continue
            positions_out.append(
                {
                    "position_id": pos.position_id,
                    "symbol": pos.symbol,
                    "side": pos.side,
                    "quantity": str(pos.quantity),
                    "entry_price": str(pos.entry_price),
                    "mark_price": str(pos.mark_price),
                    "unrealized_pnl": str(pos.unrealized_pnl),
                    "risk_status": pos.risk_status,
                }
            )

        fleet_out = []
        for sid, data in store_ref.enrolled_strategies.items():
            if not include_test and classify_strategy_origin(sid) != "production":
                continue
            fleet_out.append(
                {
                    "strategy_id": sid,
                    "status": data.get("status", "ACTIVE"),
                    "symbol": data.get("symbol", ""),
                    "session": data.get("session", ""),
                }
            )

        return JSONResponse(
            {
                "account": {
                    "balance": str(acc.balance) if acc else "0.00",
                    "equity": str(acc.equity) if acc else "0.00",
                    "peak_equity": str(store_ref.peak_equity),
                    "drawdown_pct": str(risk.current_drawdown_pct),
                    "max_drawdown_limit_pct": str(risk.max_drawdown_pct),
                    "margin_used": str(risk.margin_usage_pct),
                    "margin_free": str(acc.margin_available) if acc else "0.00",
                },
                "positions": positions_out,
                "fleet": fleet_out,
                "emergency_killed": store_ref.emergency_killed,
                "paused_scopes": list(store_ref.paused_scopes),
            }
        )

    @application.post(
        "/api/v1/control/emergency",
        dependencies=[Depends(verify_founder_token)],
    )
    async def emergency_control(payload: dict[str, str]) -> JSONResponse:
        """Execute authenticated emergency command: PAUSE_TRADING | RESUME_FLEET | FLATTEN_ALL."""
        command = payload.get("command", "")
        confirmation_key = payload.get("confirmation_key", "")
        reason = payload.get("reason", "")

        expected_key = f"CONFIRM_{command}"
        if not hmac.compare_digest(confirmation_key, expected_key):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid confirmation_key for {command}. Expected: {expected_key}",
            )

        store_ref = application.state.store
        kill_switch_ref = application.state.kill_switch

        result_msg = ""

        if command == "PAUSE_TRADING":
            if store_ref is not None:
                store_ref.paused_scopes.add("FOUNDER_WEB_PAUSE")
            result_msg = "Trading PAUSED via web dashboard"
            logger.warning("FOUNDER WEB: PAUSE_TRADING invoked. Reason: %s", reason)

        elif command == "RESUME_FLEET":
            if store_ref is not None:
                store_ref.paused_scopes.discard("FOUNDER_WEB_PAUSE")
                store_ref.emergency_killed = False
            result_msg = "Fleet RESUMED via web dashboard"
            logger.warning("FOUNDER WEB: RESUME_FLEET invoked. Reason: %s", reason)

        elif command == "FLATTEN_ALL":
            if kill_switch_ref is not None:
                try:
                    from quantara.fortress.types import KillSwitchState

                    kill_switch_ref.trigger_escalation(
                        target_state=KillSwitchState.EMERGENCY_STOP,
                        triggered_by="FOUNDER_WEB_DASHBOARD",
                        reason=reason,
                    )
                except Exception as err:
                    logger.error("FLATTEN_ALL kill switch error: %s", err)
            if store_ref is not None:
                store_ref.emergency_killed = True
            result_msg = "FLATTEN_ALL emergency stop triggered via web dashboard"
            logger.critical("FOUNDER WEB: FLATTEN_ALL invoked. Reason: %s", reason)

        else:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Unknown command: {command}",
            )

        # Broadcast emergency state to all WS clients
        await broadcaster.broadcast(
            {
                "type": "system_alert",
                "timestamp": datetime.now(UTC).isoformat(),
                "level": "CRITICAL",
                "message": result_msg,
                "command": command,
            }
        )

        return JSONResponse({"ok": True, "result": result_msg})

    # ---------------------------------------------------------------------------
    # WebSocket endpoint
    # ---------------------------------------------------------------------------

    @application.websocket("/ws/stream")
    async def ws_stream(websocket: WebSocket) -> None:
        """Sub-millisecond WebSocket stream: snapshot backfill, tick relay, ping-pong."""
        # Authenticate via query param ?token= (WS cannot set custom headers from browser)
        token_q = websocket.query_params.get("token")
        master = get_master_token()
        if not token_q or not hmac.compare_digest(token_q.encode(), master.encode()):
            await websocket.close(code=4401, reason="Unauthorized")
            return

        await broadcaster.connect(websocket)
        store_ref = application.state.store

        # Send initial snapshot
        try:
            snapshot = _build_snapshot(store_ref)
            await websocket.send_text(json.dumps(snapshot))
        except Exception as err:
            logger.warning("Failed to send WS snapshot: %s", err)

        # Message loop
        try:
            while True:
                try:
                    raw = await asyncio.wait_for(websocket.receive_text(), timeout=30.0)
                except TimeoutError:
                    # Send keepalive ping
                    await websocket.send_text(
                        json.dumps(
                            {
                                "type": "ping",
                                "server_time": int(time.time() * 1000),
                            }
                        )
                    )
                    continue

                try:
                    msg: dict[str, Any] = json.loads(raw)
                except json.JSONDecodeError:
                    continue

                action = msg.get("action")

                if action == "ping":
                    await websocket.send_text(
                        json.dumps(
                            {
                                "type": "pong",
                                "server_time": int(time.time() * 1000),
                                "client_time": msg.get("client_time", 0),
                            }
                        )
                    )

                elif action == "subscribe":
                    # Re-send snapshot for new symbol/timeframe
                    new_snapshot = _build_snapshot(
                        store_ref,
                        symbol=msg.get("symbol", "BTCUSDT"),
                        timeframe=msg.get("timeframe", "M5"),
                    )
                    await websocket.send_text(json.dumps(new_snapshot))

        except WebSocketDisconnect:
            pass
        except Exception as err:
            logger.debug("WS stream error: %s", err)
        finally:
            broadcaster.disconnect(websocket)

    return application


# ---------------------------------------------------------------------------
# Snapshot builder (ADR-14: closed bars + one open bar flagged is_closed=False)
# ---------------------------------------------------------------------------


def _build_snapshot(
    store: Any | None,
    symbol: str = "BTCUSDT",
    timeframe: str = "M5",
    include_test: bool = False,
) -> dict[str, Any]:
    """Construct the initial WebSocket snapshot from live store state."""
    now = datetime.now(UTC).isoformat()

    if store is None:
        # Fallback: synthetic demo data when store not yet wired
        return {
            "type": "snapshot",
            "timestamp": now,
            "symbol": symbol,
            "timeframe": timeframe,
            "account": {
                "balance": "0.00",
                "equity": "0.00",
                "peak_balance": "0.00",
                "drawdown_pct": "0.00",
                "max_drawdown_limit_pct": "10.00",
                "margin_used": "0.00",
                "margin_free": "0.00",
            },
            "candles": [],
            "overlays": {"fvg": [], "swing_extremes": []},
            "positions": [],
            "fleet_status": [],
        }

    acc = store.accounts.get("ACC-VANTAGE")
    risk = store.get_risk_overview()

    positions_out = []
    for pos in store.positions.values():
        strat_id = getattr(pos, "strategy_id", "manual")
        if not include_test and classify_strategy_origin(strat_id) != "production":
            continue
        side_str = "BUY" if pos.side in ("LONG", "BUY") else "SELL"
        positions_out.append(
            {
                "ticket": abs(hash(pos.position_id)) % 9_999_999,
                "strategy_id": strat_id,
                "symbol": pos.symbol,
                "side": side_str,
                "lots": str(pos.quantity.quantize(Decimal("0.01"))),
                "open_price": str(pos.entry_price),
                "current_price": str(pos.mark_price),
                "sl": "0.00",
                "tp": "0.00",
                "be_ratchet_active": False,
                "unrealized_pnl": str(pos.unrealized_pnl.quantize(Decimal("0.01"))),
            }
        )

    fleet_out = []
    for sid, data in store.enrolled_strategies.items():
        if not include_test and classify_strategy_origin(sid) != "production":
            continue
        fleet_out.append(
            {
                "strategy_id": sid,
                "session": data.get("session", "24/7"),
                "state": data.get("status", "ACTIVE"),
                "pnl_today": "0.00",
                "win_rate_pct": "0.0",
            }
        )

    return {
        "type": "snapshot",
        "timestamp": now,
        "symbol": symbol,
        "timeframe": timeframe,
        "account": {
            "balance": str(acc.balance) if acc else "0.00",
            "equity": str(acc.equity) if acc else "0.00",
            "peak_balance": str(store.peak_equity),
            "drawdown_pct": str(risk.current_drawdown_pct),
            "max_drawdown_limit_pct": str(risk.max_drawdown_pct),
            "margin_used": str(risk.margin_usage_pct),
            "margin_free": str(acc.margin_available) if acc else "0.00",
        },
        "candles": [],  # Populated by daemon broadcaster from live feed
        "overlays": {"fvg": [], "swing_extremes": []},
        "positions": positions_out,
        "fleet_status": fleet_out,
    }


# ---------------------------------------------------------------------------
# Singleton app instance for uvicorn direct launch (dev/test only)
# ---------------------------------------------------------------------------

app: FastAPI = create_app()
