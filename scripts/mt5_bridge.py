"""Quantara MetaTrader 5 Headless REST Bridge (Phase 7 / Vantage MT5).

Runs under Wine Python on Linux VPS or Windows host to expose native MetaTrader5
C-extensions over local HTTP/REST endpoints for Quantara's MetaTrader5Adapter.
"""

from __future__ import annotations

import logging
import math
import os
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

import MetaTrader5 as mt5  # type: ignore[import-not-found]
import uvicorn
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("mt5_bridge")

app = FastAPI(title="Quantara MT5 Bridge", version="1.0.0")
_entry_lock = threading.Lock()


class LoginRequest(BaseModel):
    login: int
    password: str
    server: str
    path: str | None = "C:/Program Files/MetaTrader 5/terminal64.exe"


class OrderRequest(BaseModel):
    client_order_id: str
    symbol: str
    action: str  # "BUY" or "SELL"
    order_type: str  # "MARKET" or "LIMIT"
    volume: float  # in lots (e.g. 0.01)
    price: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    sl: float | None = None
    tp: float | None = None
    magic: int = 101010
    comment: str | None = None


class CancelRequest(BaseModel):
    ticket: int


class CloseRequest(BaseModel):
    ticket: int


class ModifyRequest(BaseModel):
    ticket: int = Field(gt=0)
    stop_loss: float = Field(gt=0, allow_inf_nan=False)
    take_profit: float = Field(ge=0, allow_inf_nan=False)


def ensure_initialized() -> None:
    if mt5.terminal_info() is None:
        path = "C:/Program Files/MetaTrader 5/terminal64.exe"
        ok = mt5.initialize(path=path)
        if not ok:
            logger.warning("MT5 auto-initialize failed: %s", mt5.last_error())


def require_account() -> None:
    ensure_initialized()
    if mt5.account_info() is None:
        raise HTTPException(status_code=401, detail="MT5 account is not authenticated")


@app.get("/deals/{position_id}")
def get_deals(position_id: int) -> list[dict[str, Any]]:
    require_account()
    if position_id <= 0:
        raise HTTPException(status_code=422, detail="position_id must be positive")
    deals = mt5.history_deals_get(position=position_id)
    if deals is None:
        raise HTTPException(status_code=502, detail=f"Deal history failed: {mt5.last_error()}")
    return [d._asdict() for d in deals]


@app.get("/protection/{ticket}")
def get_protection(ticket: int) -> dict[str, Any]:
    require_account()
    positions = mt5.positions_get(ticket=ticket)
    if positions is None:
        raise HTTPException(status_code=502, detail="Position query failed")
    if not positions:
        raise HTTPException(status_code=404, detail="Position not found")
    pos = positions[0]
    info, tick = mt5.symbol_info(pos.symbol), mt5.symbol_info_tick(pos.symbol)
    orders = mt5.history_orders_get(position=pos.identifier)
    deals = mt5.history_deals_get(position=pos.identifier)
    if info is None or tick is None or orders is None or deals is None:
        raise HTTPException(status_code=502, detail="Protection history/quote unavailable")
    # Multiple opening fills/orders and reversals make original risk ambiguous.
    opening_orders = {d.order for d in deals if d.entry == mt5.DEAL_ENTRY_IN}
    simple = len(opening_orders) == 1 and not any(d.entry == mt5.DEAL_ENTRY_INOUT for d in deals)
    return {
        "symbol": info._asdict(),
        "tick": tick._asdict(),
        "orders": [o._asdict() for o in orders] if simple else [],
    }


@app.post("/modify")
def modify_position(req: ModifyRequest) -> dict[str, Any]:
    require_account()
    positions = mt5.positions_get(ticket=req.ticket)
    if positions is None:
        raise HTTPException(status_code=502, detail="Position query failed")
    if not positions:
        raise HTTPException(status_code=404, detail="Position not found")
    pos = positions[0]
    # Preserve TP and reject stale/loosening requests at the last possible moment.
    if req.take_profit != pos.tp or (
        pos.sl > 0
        and (req.stop_loss < pos.sl if pos.type == mt5.ORDER_TYPE_BUY else req.stop_loss > pos.sl)
    ):
        raise HTTPException(status_code=409, detail="Stale TP or loosening stop")
    info, tick = mt5.symbol_info(pos.symbol), mt5.symbol_info_tick(pos.symbol)
    if info is None or tick is None:
        raise HTTPException(status_code=502, detail="Symbol quote unavailable")
    long = pos.type == mt5.ORDER_TYPE_BUY
    market = tick.bid if long else tick.ask
    step = info.trade_tick_size or info.point
    distance = max(info.trade_stops_level, info.trade_freeze_level) * info.point
    gap = market - req.stop_loss if long else req.stop_loss - market
    old_gap = market - pos.sl if long else pos.sl - market
    if (
        step <= 0
        or not math.isfinite(market)
        or market <= 0
        or gap <= distance
        or not math.isclose(
            req.stop_loss / step, round(req.stop_loss / step), abs_tol=1e-7, rel_tol=0
        )
        or req.stop_loss != round(req.stop_loss, info.digits)
        or (pos.sl > 0 and old_gap <= info.trade_freeze_level * info.point)
    ):
        raise HTTPException(status_code=409, detail="Invalid tick, stops or freeze distance")
    result = mt5.order_send(
        {
            "action": mt5.TRADE_ACTION_SLTP,
            "position": pos.ticket,
            "symbol": pos.symbol,
            "sl": req.stop_loss,
            "tp": pos.tp,
        }
    )
    if result is None:
        raise HTTPException(status_code=502, detail=f"Modification failed: {mt5.last_error()}")
    if result.retcode != mt5.TRADE_RETCODE_DONE:
        raise HTTPException(
            status_code=409,
            detail=f"Modification rejected: {result.retcode} {result.comment}",
        )
    return {"retcode": result.retcode, "comment": result.comment, "order": result.order}


@app.get("/symbols")
def get_symbols() -> list[str]:
    symbols = mt5.symbols_get()
    return [s.name for s in symbols] if symbols else []


@app.get("/tick/{symbol}")
def get_tick(symbol: str) -> dict[str, Any]:
    mt5.symbol_select(symbol, True)
    tick = mt5.symbol_info_tick(symbol)
    if not tick:
        raise HTTPException(status_code=404, detail=f"Tick not found for {symbol}")
    return {
        "symbol": symbol,
        "time": tick.time,
        "bid": tick.bid,
        "ask": tick.ask,
        "last": tick.last,
        "volume": tick.volume,
    }


_TF_MAP: dict[str, tuple[Any, int]] = {
    "1": (getattr(mt5, "TIMEFRAME_M1", 1), 60),
    "M1": (getattr(mt5, "TIMEFRAME_M1", 1), 60),
    "5": (getattr(mt5, "TIMEFRAME_M5", 5), 300),
    "M5": (getattr(mt5, "TIMEFRAME_M5", 5), 300),
    "15": (getattr(mt5, "TIMEFRAME_M15", 15), 900),
    "M15": (getattr(mt5, "TIMEFRAME_M15", 15), 900),
    "30": (getattr(mt5, "TIMEFRAME_M30", 30), 1800),
    "M30": (getattr(mt5, "TIMEFRAME_M30", 30), 1800),
    "60": (getattr(mt5, "TIMEFRAME_H1", 60), 3600),
    "H1": (getattr(mt5, "TIMEFRAME_H1", 60), 3600),
    "H4": (getattr(mt5, "TIMEFRAME_H4", 240), 14400),
    "D1": (getattr(mt5, "TIMEFRAME_D1", 1440), 86400),
}


@app.get("/candles/{symbol}")
def get_candles(
    symbol: str,
    timeframe: str = Query(default="M1"),
    count: int = Query(default=50, ge=1, le=200000),
) -> list[list[Any]]:
    ensure_initialized()
    mt5.symbol_select(symbol, True)
    tf_entry = _TF_MAP.get(str(timeframe).upper())
    if not tf_entry:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported timeframe '{timeframe}'. Use M1, M5, M15, M30, H1, H4, D1.",
        )
    mt5_tf, step_sec = tf_entry

    # MT5 limits single copy_rates_from_pos to ~50,000 bars.
    # Timeframe-aware chunking: D1 and H4 have far fewer total bars in broker history.
    # Starting with realistic chunk bounds avoids repeated remote-server timeout stalls.
    _tf_upper = str(timeframe).upper()
    _tf_chunks = {
        "D1": 1000,
        "H4": 5000,
        "H1": 25000,
    }
    chunk_size = _tf_chunks.get(_tf_upper, 50000)
    all_rates: list[Any] = []
    current_pos = 1
    remaining = count
    had_error = False

    while remaining > 0 and chunk_size >= 50:
        fetch_len = min(remaining, chunk_size)
        chunk = mt5.copy_rates_from_pos(symbol, mt5_tf, current_pos, fetch_len)
        if chunk is None:
            had_error = True
            if all_rates:
                # Reached earliest available historical bar on broker
                break
            chunk_size = chunk_size // 2
            continue
        had_error = False
        if len(chunk) == 0:
            break
        all_rates.extend(chunk)
        current_pos += len(chunk)
        remaining -= len(chunk)
        if len(chunk) < fetch_len:
            break

    if not all_rates:
        if had_error:
            raise HTTPException(
                status_code=502, detail=f"Candle query failed: {mt5.last_error()}"
            )
        return []

    # Sort ascending by time (copy_rates_from_pos returns ascending per chunk, older chunks first)
    all_rates.sort(key=lambda r: int(r["time"]))

    step_ms = step_sec * 1000
    result: list[list[Any]] = []
    for r in all_rates:
        t_ms = int(r["time"]) * 1000
        result.append(
            [
                t_ms,
                str(r["open"]),
                str(r["high"]),
                str(r["low"]),
                str(r["close"]),
                str(r["tick_volume"]),
                t_ms + step_ms - 1,
            ]
        )
    return result


@app.on_event("startup")
def startup() -> None:
    import threading
    import time

    def _init() -> None:
        path = "C:/Program Files/MetaTrader 5/terminal64.exe"
        logger.info("Checking MetaTrader 5 in background...")
        for attempt in range(1, 15):
            if mt5.terminal_info() is not None:
                logger.info("MT5 already connected")
                return
            ok = mt5.initialize(path=path)
            if ok:
                logger.info("MT5 initialized successfully on attempt %d", attempt)
                return
            logger.warning(
                "MT5 init attempt %d failed (err: %s), retrying in 3s...",
                attempt,
                mt5.last_error(),
            )
            time.sleep(3)

    threading.Thread(target=_init, daemon=True).start()


@app.on_event("shutdown")
def shutdown() -> None:
    logger.info("Shutting down MT5 bridge...")
    mt5.shutdown()


@app.get("/health")
def health() -> dict[str, Any]:
    ensure_initialized()
    terminal_info = mt5.terminal_info()
    account_info = mt5.account_info()
    return {
        "connected": terminal_info.connected if terminal_info else False,
        "terminal_version": mt5.version(),
        "account": account_info.login if account_info else None,
        "server": account_info.server if account_info else None,
    }


@app.post("/login")
def login(req: LoginRequest) -> dict[str, Any]:
    path = req.path or "C:/Program Files/MetaTrader 5/terminal64.exe"
    ok = mt5.initialize(
        path=path,
        login=req.login,
        password=req.password,
        server=req.server,
    )
    if not ok:
        # Try direct login if terminal was already initialized
        authorized = mt5.login(login=req.login, password=req.password, server=req.server)
        if not authorized:
            raise HTTPException(
                status_code=401,
                detail=f"MT5 login failed: {mt5.last_error()}",
            )
    return {"status": "AUTHORIZED", "login": req.login, "server": req.server}


@app.get("/account")
def get_account() -> dict[str, Any]:
    ensure_initialized()
    info = mt5.account_info()
    if not info:
        raise HTTPException(status_code=500, detail="Failed to fetch account info")
    return {
        "login": info.login,
        "server": info.server,
        "trade_mode": info.trade_mode,
        "currency": info.currency,
        "balance": info.balance,
        "equity": info.equity,
        "margin": info.margin,
        "free_margin": info.margin_free,
        "margin_level": info.margin_level,
    }


@app.get("/positions")
def get_positions() -> list[dict[str, Any]]:
    ensure_initialized()
    positions = mt5.positions_get()
    if positions is None:
        raise HTTPException(status_code=502, detail="Position query failed")
    res: list[dict[str, Any]] = []
    for p in positions:
        res.append(
            {
                "ticket": p.ticket,
                "identifier": p.identifier,
                "symbol": p.symbol,
                "type": "BUY" if p.type == mt5.ORDER_TYPE_BUY else "SELL",
                "volume": p.volume,
                "price_open": p.price_open,
                "price_current": p.price_current,
                "sl": p.sl,
                "tp": p.tp,
                "profit": p.profit,
                "comment": p.comment,
                "magic": p.magic,
            }
        )
    return res


@app.post("/order")
def send_order(req: OrderRequest) -> dict[str, Any]:
    with _entry_lock:
        return _send_order(req)


def check_entry_permission(req: OrderRequest, price: float, stop: float | None) -> None:
    """Default-deny funded accounts. Soak approval is an operator attestation.

    Closing and SL protection do not use this entry gate.
    """
    account = mt5.account_info()
    if account is None:
        raise HTTPException(status_code=503, detail="Account unavailable")
    mode = getattr(account, "trade_mode", None)
    if mode == 0:  # MT5 ACCOUNT_TRADE_MODE_DEMO, not a server-name heuristic.
        return
    if mode != 2 or os.environ.get("QUANTARA_ALLOW_MICRO_LIVE") != "true":
        raise HTTPException(status_code=403, detail="Funded trading is disabled")
    try:
        started = datetime.fromisoformat(os.environ["QUANTARA_SOAK_STARTED_AT"])
        completed = datetime.fromisoformat(os.environ["QUANTARA_SOAK_COMPLETED_AT"])
        now = datetime.now(UTC)
        valid = (
            started.tzinfo is not None
            and completed.tzinfo is not None
            and completed - started >= timedelta(hours=48)
            and completed <= now
            and now - completed <= timedelta(days=7)
            and os.environ.get("QUANTARA_SOAK_REVIEWED") == "true"
            and int(os.environ["QUANTARA_LIVE_LOGIN"]) == account.login
            and os.environ["QUANTARA_LIVE_SERVER"] == account.server
        )
    except (KeyError, ValueError, TypeError):
        valid = False
    if not valid:
        raise HTTPException(status_code=403, detail="Reviewed 48h soak/account approval required")
    if (
        account.currency != "USD"
        or not 50 <= account.balance <= 100
        or req.volume != 0.01
        or req.order_type != "MARKET"
        or req.symbol not in {"EURUSD", "GBPUSD", "USDJPY", "XAUUSD"}
        or stop is None
        or not math.isfinite(stop)
        or stop <= 0
        or (stop >= price if req.action == "BUY" else stop <= price)
    ):
        raise HTTPException(status_code=403, detail="Outside micro-live capital/lot/stop policy")
    positions, orders = mt5.positions_get(), mt5.orders_get()
    if positions is None or orders is None or positions or orders:
        raise HTTPException(status_code=403, detail="Micro-live requires no existing exposure")
    side = mt5.ORDER_TYPE_BUY if req.action == "BUY" else mt5.ORDER_TYPE_SELL
    loss = mt5.order_calc_profit(side, req.symbol, req.volume, price, stop)
    margin = mt5.order_calc_margin(side, req.symbol, req.volume, price)
    if (
        loss is None
        or margin is None
        or not math.isfinite(loss)
        or not math.isfinite(margin)
        or loss >= 0
        or -loss > min(account.balance, account.equity) * 0.01
        or margin <= 0
        or margin > account.margin_free
    ):
        raise HTTPException(
            status_code=403, detail="Broker risk or margin exceeds micro-live limit"
        )


def _send_order(req: OrderRequest) -> dict[str, Any]:
    if (
        req.action not in {"BUY", "SELL"}
        or req.order_type not in {"MARKET", "LIMIT"}
        or not math.isfinite(req.volume)
        or req.volume <= 0
    ):
        raise HTTPException(status_code=422, detail="Invalid order side/type/volume")
    mt5.symbol_select(req.symbol, True)
    symbol_info = mt5.symbol_info(req.symbol)
    if not symbol_info:
        raise HTTPException(status_code=400, detail=f"Symbol not found: {req.symbol}")

    filling = mt5.ORDER_FILLING_IOC
    if symbol_info.filling_mode & 1:
        filling = mt5.ORDER_FILLING_FOK
    elif symbol_info.filling_mode & 2:
        filling = mt5.ORDER_FILLING_IOC
    else:
        filling = mt5.ORDER_FILLING_RETURN

    if req.order_type == "MARKET":
        trade_type = mt5.ORDER_TYPE_BUY if req.action == "BUY" else mt5.ORDER_TYPE_SELL
        action_type = mt5.TRADE_ACTION_DEAL
        tick = mt5.symbol_info_tick(req.symbol)
        if not tick:
            raise HTTPException(status_code=400, detail=f"Failed to get tick for {req.symbol}")
        price = tick.ask if req.action == "BUY" else tick.bid
    else:
        # LIMIT
        trade_type = mt5.ORDER_TYPE_BUY_LIMIT if req.action == "BUY" else mt5.ORDER_TYPE_SELL_LIMIT
        action_type = mt5.TRADE_ACTION_PENDING
        price = req.price or 0.0

    request: dict[str, Any] = {
        "action": action_type,
        "symbol": req.symbol,
        "volume": float(req.volume),
        "type": trade_type,
        "price": float(price),
        "deviation": 20,
        "magic": req.magic,
        "comment": req.comment or req.client_order_id,
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": filling,
    }
    sl_val = req.stop_loss if req.stop_loss is not None else req.sl
    tp_val = req.take_profit if req.take_profit is not None else req.tp
    digits = getattr(symbol_info, "digits", 5)
    if sl_val is not None and float(sl_val) > 0.0:
        request["sl"] = round(float(sl_val), digits)
    if tp_val is not None and float(tp_val) > 0.0:
        request["tp"] = round(float(tp_val), digits)

    # Execution sanity guards: never submit inverted stops/profits that trigger immediately
    if req.action == "BUY":
        if request.get("tp") is not None and request["tp"] <= price:
            raise HTTPException(
                status_code=422,
                detail=f"Inverted BUY TP: take-profit ({request['tp']}) <= current price ({price})",
            )
        if request.get("sl") is not None and request["sl"] >= price:
            raise HTTPException(
                status_code=422,
                detail=f"Inverted BUY SL: stop-loss ({request['sl']}) >= current price ({price})",
            )
    elif req.action == "SELL":
        if request.get("tp") is not None and request["tp"] >= price:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Inverted SELL TP: take-profit ({request['tp']}) >= current price ({price})"
                ),
            )
        if request.get("sl") is not None and request["sl"] <= price:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Inverted SELL SL: stop-loss ({request['sl']}) <= current price ({price})"
                ),
            )

    check_entry_permission(req, price, request.get("sl"))
    logger.info("Sending MT5 trade request: %s", request)
    result = mt5.order_send(request)
    if not result:
        raise HTTPException(status_code=500, detail=f"Order send error: {mt5.last_error()}")

    return {
        "retcode": result.retcode,
        "comment": result.comment,
        "order": result.order,
        "deal": result.deal,
        "volume": result.volume,
        "price": result.price,
    }


@app.post("/cancel")
def cancel_order(req: CancelRequest) -> dict[str, Any]:
    request: dict[str, Any] = {
        "action": mt5.TRADE_ACTION_REMOVE,
        "order": req.ticket,
    }
    result = mt5.order_send(request)
    if not result:
        raise HTTPException(status_code=500, detail=f"Order cancel error: {mt5.last_error()}")
    return {
        "retcode": result.retcode,
        "comment": result.comment,
        "order": result.order,
    }


@app.post("/close")
def close_position(req: CloseRequest) -> dict[str, Any]:
    positions = mt5.positions_get(ticket=req.ticket)
    if not positions:
        raise HTTPException(status_code=404, detail=f"Position ticket {req.ticket} not found")
    pos = positions[0]

    mt5.symbol_select(pos.symbol, True)
    symbol_info = mt5.symbol_info(pos.symbol)
    filling = mt5.ORDER_FILLING_IOC
    if symbol_info:
        if symbol_info.filling_mode & 1:
            filling = mt5.ORDER_FILLING_FOK
        elif symbol_info.filling_mode & 2:
            filling = mt5.ORDER_FILLING_IOC
        else:
            filling = mt5.ORDER_FILLING_RETURN

    tick = mt5.symbol_info_tick(pos.symbol)
    if not tick:
        raise HTTPException(status_code=400, detail=f"Tick not found for {pos.symbol}")

    order_type = mt5.ORDER_TYPE_SELL if pos.type == mt5.ORDER_TYPE_BUY else mt5.ORDER_TYPE_BUY
    price = tick.bid if pos.type == mt5.ORDER_TYPE_BUY else tick.ask

    request: dict[str, Any] = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": pos.symbol,
        "volume": float(pos.volume),
        "type": order_type,
        "position": pos.ticket,
        "price": float(price),
        "deviation": 20,
        "magic": pos.magic,
        "comment": f"close {pos.ticket}",
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": filling,
    }
    result = mt5.order_send(request)
    if not result:
        raise HTTPException(status_code=500, detail=f"Position close error: {mt5.last_error()}")
    return {
        "retcode": result.retcode,
        "comment": result.comment,
        "order": result.order,
        "deal": result.deal,
        "volume": result.volume,
        "price": result.price,
    }


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8001, log_level="info")
