"""Market data refresh service and closed-bar synchronization for Alpha Factory.

Fetches closed institutional bars from the read-only MT5 Bridge or designated feeds,
appends and deduplicates against local Parquet archives, validates closed-bar causality (ADR-14),
detects calendar-aware market gaps, enforces the absolute SOL ban, and computes SHA-256 digests.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]

from quantara.backtesting.calendar import MarketSessionType, SessionSchedule
from quantara.market_data import Timeframe
from quantara.market_data.broker_time import broker_time_to_utc

logger = logging.getLogger("quantara.factory.data_refresh")

PARQUET_SCHEMA = pa.schema([
    ("bar_start_ns", pa.int64()),
    ("bar_end_ns", pa.int64()),
    ("open", pa.string()),
    ("high", pa.string()),
    ("low", pa.string()),
    ("close", pa.string()),
    ("volume", pa.string()),
])

TIMEFRAME_DURATION_MAP: dict[str, int] = {
    "1m": 60,
    "m1": 60,
    "5m": 300,
    "m5": 300,
    "15m": 900,
    "m15": 900,
    "30m": 1800,
    "m30": 1800,
    "1h": 3600,
    "h1": 3600,
    "4h": 14400,
    "h4": 14400,
    "1d": 86400,
    "d1": 86400,
}

TIMEFRAME_PARAM_MAP: dict[str, str] = {
    "1m": "M1",
    "m1": "M1",
    "5m": "M5",
    "m5": "M5",
    "15m": "M15",
    "m15": "M15",
    "30m": "M30",
    "m30": "M30",
    "1h": "H1",
    "h1": "H1",
    "4h": "H4",
    "h4": "H4",
    "1d": "D1",
    "d1": "D1",
}


class BridgeUnavailableError(Exception):
    """Raised when the read-only bridge is unreachable or returns an error."""


class DataIntegrityError(Exception):
    """Raised when incoming market data fails integrity or schema verification."""


@dataclass(frozen=True, slots=True)
class DataRefreshResult:
    """Summary record of a completed data refresh execution."""

    symbol: str
    timeframe: str
    output_path: Path
    checksum: str
    total_bars: int
    new_bars_appended: int
    start_time: datetime
    end_time: datetime
    gaps_detected: list[dict[str, Any]] = field(default_factory=list)
    is_fresh: bool = True


def compute_file_sha256(path: Path) -> str:
    """Compute SHA-256 digest of a file in streaming chunks."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def normalize_symbol_name(symbol: str) -> tuple[str, str]:
    """Normalize symbol to MT5 bridge format and clean file prefix.

    Returns:
        (bridge_symbol, file_prefix) e.g. ("EURUSD", "eur_usd")
    Raises:
        ValueError if symbol is banned (e.g. SOL).
    """
    cleaned = symbol.upper().replace("/", "").replace("_", "").replace("-", "")
    if cleaned in ("SOL", "SOLUSD", "SOLUSDT"):
        raise ValueError(f"Symbol '{symbol}' is unconditionally banned by Quantara trading rules.")

    if "/" in symbol:
        base, quote = symbol.split("/", 1)
        file_prefix = f"{base.lower()}_{quote.lower()}"
    elif "_" in symbol:
        base, quote = symbol.split("_", 1)
        file_prefix = f"{base.lower()}_{quote.lower()}"
    elif len(cleaned) == 6:
        file_prefix = f"{cleaned[:3].lower()}_{cleaned[3:].lower()}"
    else:
        file_prefix = cleaned.lower()

    return cleaned, file_prefix


def fetch_bridge_candles(
    base_url: str,
    symbol: str,
    timeframe_str: str,
    count: int = 100000,
    timeout: int = 30,
) -> list[list[Any]]:
    """Fetch raw candle array from read-only MT5 Bridge endpoint.

    Fails closed if the bridge is unavailable or returns an error. Never fabricates data.
    """
    bridge_sym, _ = normalize_symbol_name(symbol)
    tf_param = TIMEFRAME_PARAM_MAP.get(timeframe_str.lower(), timeframe_str.upper())

    url = f"{base_url.rstrip('/')}/candles/{bridge_sym}?timeframe={tf_param}&count={count}"
    req = urllib.request.Request(url, headers={"User-Agent": "Quantara-DataRefresh/1.0"})

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                raise BridgeUnavailableError(
                    f"Bridge returned HTTP {resp.status} for {symbol} ({url})"
                )
            body = resp.read().decode("utf-8")
            raw_candles = json.loads(body)
            if not isinstance(raw_candles, list):
                raise DataIntegrityError(f"Unexpected response format from bridge: {type(raw_candles)}")
            return raw_candles
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise BridgeUnavailableError(
            f"Failed to connect to MT5 Bridge at {url}: {exc}. "
            "Ensure SSH tunnel (127.0.0.1:8002) or local bridge is operational."
        ) from exc


def detect_candle_gaps(
    bars: list[dict[str, Any]],
    timeframe_seconds: int,
    is_crypto: bool = False,
    max_gap_bars: int = 3,
) -> list[dict[str, Any]]:
    """Detect unexpected bar gaps during open market hours.

    Disregards scheduled weekend closures for Forex and Commodities.
    """
    if len(bars) < 2:
        return []

    fx_sched = SessionSchedule(MarketSessionType.FOREX)
    gaps: list[dict[str, Any]] = []

    for i in range(len(bars) - 1):
        end_ns = bars[i]["bar_end_ns"]
        next_start_ns = bars[i + 1]["bar_start_ns"]
        delta_sec = (next_start_ns - end_ns) / 1_000_000_000.0

        if delta_sec > (timeframe_seconds * 1.5):
            t_gap_start = datetime.fromtimestamp(end_ns / 1_000_000_000, tz=UTC)
            t_gap_end = datetime.fromtimestamp(next_start_ns / 1_000_000_000, tz=UTC)

            # Check if interval is inside weekend closure
            if not is_crypto:
                start_open = fx_sched.is_market_open(t_gap_start)
                end_open = fx_sched.is_market_open(t_gap_end)
                # If market was closed during the entire gap or Friday close to Sunday open
                if (not start_open or t_gap_start.weekday() == 4 and t_gap_start.hour >= 21) and (
                    not end_open or t_gap_end.weekday() == 6 and t_gap_end.hour >= 21 or t_gap_end.weekday() == 0
                ):
                    continue

            missing_bars = int(round(delta_sec / timeframe_seconds))
            if missing_bars >= max_gap_bars:
                gaps.append({
                    "gap_start": t_gap_start.isoformat(),
                    "gap_end": t_gap_end.isoformat(),
                    "delta_seconds": int(delta_sec),
                    "missing_bars": missing_bars,
                })

    return gaps


def refresh_symbol_history(
    symbol: str,
    timeframe: str | Timeframe,
    output_dir: Path | str = "data/historical",
    base_url: str | None = None,
    count: int = 100000,
    max_gap_bars: int = 3,
    reference_now: datetime | None = None,
) -> DataRefreshResult:
    """Synchronize local Parquet history for an instrument by querying the read-only bridge.

    Strictly satisfies:
    1. ADR-14: closed-bar causality (bars ending after current time are discarded).
    2. Absolute SOL ban.
    3. Read-only bridge access.
    4. Deduplication and deterministic bar order.
    5. SHA-256 checksum computation.
    """
    bridge_sym, file_prefix = normalize_symbol_name(symbol)
    tf_str = timeframe.value.lower() if isinstance(timeframe, Timeframe) else str(timeframe).lower()
    tf_sec = TIMEFRAME_DURATION_MAP.get(tf_str, 900)
    is_crypto = "BTC" in bridge_sym or "ETH" in bridge_sym

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    parquet_path = out_dir / f"{file_prefix}_{tf_str}.parquet"

    # Select bridge URL with failover (8002 -> 8001)
    bridge_urls: list[str] = []
    if base_url:
        bridge_urls.append(base_url)
    env_url = os.getenv("QUANTARA_BRIDGE_URL") or os.getenv("MT5_BRIDGE_URL")
    if env_url:
        bridge_urls.append(env_url)
    bridge_urls.extend(["http://127.0.0.1:8002", "http://127.0.0.1:8001"])

    raw_candles: list[list[Any]] | None = None
    last_err: Exception | None = None
    for url in dict.fromkeys(bridge_urls):
        try:
            logger.info("Fetching history for %s (%s) from bridge: %s", symbol, tf_str, url)
            raw_candles = fetch_bridge_candles(url, symbol, tf_str, count=count)
            break
        except BridgeUnavailableError as b_err:
            last_err = b_err
            continue

    if raw_candles is None:
        raise BridgeUnavailableError(
            f"All candidate bridge endpoints failed for {symbol}: {last_err}"
        )

    now_dt = reference_now or datetime.now(UTC)
    now_ns = int(now_dt.timestamp() * 1_000_000_000)

    # 1. Parse and convert MT5 broker server timestamps to true UTC, filtering closed bars (ADR-14)
    incoming_bars: list[dict[str, Any]] = []
    for r in raw_candles:
        if len(r) < 7:
            continue
        start_utc = broker_time_to_utc(int(r[0]) / 1000.0)
        end_utc = broker_time_to_utc(int(r[6]) / 1000.0)
        b_start = int(round(start_utc.timestamp() * 1_000_000_000))
        b_end = int(round(end_utc.timestamp() * 1_000_000_000))
        if b_end <= b_start or b_end > now_ns:
            # Active currently forming or malformed bar - discard
            continue
        try:
            o_val, h_val, l_val, c_val = float(r[1]), float(r[2]), float(r[3]), float(r[4])
            if min(o_val, h_val, l_val, c_val) <= 0.0:
                continue
        except (TypeError, ValueError):
            continue
        incoming_bars.append({
            "bar_start_ns": b_start,
            "bar_end_ns": b_end,
            "open": str(r[1]),
            "high": str(r[2]),
            "low": str(r[3]),
            "close": str(r[4]),
            "volume": str(r[5]),
        })

    if not incoming_bars:
        raise DataIntegrityError(f"No valid closed bars received from bridge for {symbol} ({tf_str}).")

    # 2. Append-only merge with existing archive if present (never overwrite existing closed bars)
    existing_records: dict[int, dict[str, Any]] = {}
    if parquet_path.exists():
        try:
            old_table = pq.read_table(parquet_path)
            old_dict = old_table.to_pydict()
            for i in range(len(old_table)):
                bs = int(old_dict["bar_start_ns"][i])
                if bs not in existing_records:
                    existing_records[bs] = {
                        "bar_start_ns": bs,
                        "bar_end_ns": int(old_dict["bar_end_ns"][i]),
                        "open": str(old_dict["open"][i]),
                        "high": str(old_dict["high"][i]),
                        "low": str(old_dict["low"][i]),
                        "close": str(old_dict["close"][i]),
                        "volume": str(old_dict["volume"][i]),
                    }
        except Exception as e_read:
            logger.warning("Could not read existing parquet %s: %s. Aborting overwrite.", parquet_path, e_read)
            raise DataIntegrityError(f"Existing archive unreadable, refusing destructive overwrite: {parquet_path}") from e_read

    pre_count = len(existing_records)
    for b in incoming_bars:
        if b["bar_start_ns"] not in existing_records:
            existing_records[b["bar_start_ns"]] = b

    sorted_bars = sorted(existing_records.values(), key=lambda x: x["bar_start_ns"])
    new_bars_appended = len(sorted_bars) - pre_count

    # 3. Detect gaps
    gaps = detect_candle_gaps(sorted_bars, tf_sec, is_crypto=is_crypto, max_gap_bars=max_gap_bars)

    # 4. Atomic save to Parquet with fsync
    pydict: dict[str, list[Any]] = {
        "bar_start_ns": [b["bar_start_ns"] for b in sorted_bars],
        "bar_end_ns": [b["bar_end_ns"] for b in sorted_bars],
        "open": [b["open"] for b in sorted_bars],
        "high": [b["high"] for b in sorted_bars],
        "low": [b["low"] for b in sorted_bars],
        "close": [b["close"] for b in sorted_bars],
        "volume": [b["volume"] for b in sorted_bars],
    }
    table = pa.Table.from_pydict(pydict, schema=PARQUET_SCHEMA)
    tmp_path = parquet_path.with_suffix(".tmp")
    pq.write_table(table, tmp_path, compression="snappy")
    try:
        with open(tmp_path, "rb") as fd:
            os.fsync(fd.fileno())
    except OSError:
        pass
    tmp_path.replace(parquet_path)

    # 5. Checksum & Result
    checksum = compute_file_sha256(parquet_path)
    start_dt = datetime.fromtimestamp(sorted_bars[0]["bar_start_ns"] / 1_000_000_000, tz=UTC)
    end_dt = datetime.fromtimestamp(sorted_bars[-1]["bar_end_ns"] / 1_000_000_000, tz=UTC)

    return DataRefreshResult(
        symbol=symbol,
        timeframe=tf_str,
        output_path=parquet_path,
        checksum=checksum,
        total_bars=len(sorted_bars),
        new_bars_appended=new_bars_appended,
        start_time=start_dt,
        end_time=end_dt,
        gaps_detected=gaps,
        is_fresh=True,
    )
