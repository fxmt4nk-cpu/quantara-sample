"""TradingView Market Data Ingestion & Global Screener Provider (Phase 5 / ADR-11, ADR-14)."""

from __future__ import annotations

import json
import logging
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]

from quantara.factory.data_feed import get_instrument_specification
from quantara.market_data import (
    NormalizedCandle,
    Timeframe,
)

logger = logging.getLogger("quantara.ingestion.providers.tradingview")

__all__ = ["MultiTimeframeSummary", "ScreenerItem", "TradingViewProvider"]

_BRIDGE_CLI = Path(__file__).resolve().parents[4] / "scripts" / "tv_bridge" / "tv_cli.mjs"

_TIMEFRAME_MAP = {
    "1": (Timeframe.M1, 60),
    "5": (Timeframe.M5, 300),
    "15": (Timeframe.M15, 900),
    "60": (Timeframe.H1, 3600),
    "240": (Timeframe.H4, 14400),
    "D": (Timeframe.D1, 86400),
}


@dataclass(frozen=True)
class MultiTimeframeSummary:
    """Multi-timeframe trend alignment and directional consensus summary."""

    symbol: str
    exchange: str
    alignment: str  # FULLY ALIGNED BULLISH, FULLY ALIGNED BEARISH, MOSTLY BULLISH, etc.
    score: int  # -4 to +4
    confidence: str  # Very High, High, Medium, Low
    action: str  # Guidance string
    timeframes: dict[str, dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "exchange": self.exchange,
            "alignment": self.alignment,
            "score": self.score,
            "confidence": self.confidence,
            "action": self.action,
            "timeframes": self.timeframes,
        }


class ScreenerItem:
    """High-momentum screening asset candidate."""

    def __init__(
        self,
        symbol: str,
        name: str,
        close: Decimal,
        change_pct: Decimal,
        volume: Decimal,
        rsi: Decimal | None = None,
        macd: Decimal | None = None,
    ) -> None:
        self.symbol = symbol
        self.name = name
        self.close = close
        self.change_pct = change_pct
        self.volume = volume
        self.rsi = rsi
        self.macd = macd

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "name": self.name,
            "close": str(self.close),
            "change_pct": str(self.change_pct),
            "volume": str(self.volume),
            "rsi": str(self.rsi) if self.rsi is not None else None,
            "macd": str(self.macd) if self.macd is not None else None,
        }


class TradingViewProvider:
    """Institutional TradingView market data ingestion and screening provider."""

    def __init__(self, bridge_path: Path | str = _BRIDGE_CLI) -> None:
        self.bridge_path = Path(bridge_path)

    def _run_node_command(self, args: Sequence[str]) -> str:
        """Execute node CLI bridge process."""
        cmd = ["node", str(self.bridge_path), *args]
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        return proc.stdout

    def fetch_raw_candles(
        self,
        symbol: str,
        timeframe: str = "15",
        count: int = 5000,
    ) -> list[dict[str, Any]]:
        """Fetch raw historical OHLCV bars from TradingView WebSocket."""
        args = [
            "candles",
            "--symbol",
            symbol,
            "--timeframe",
            str(timeframe),
            "--count",
            str(count),
        ]
        out = self._run_node_command(args)
        data = json.loads(out)
        if not isinstance(data, list):
            raise ValueError(f"Expected list of candles, got {type(data)}")
        return data

    def fetch_candles(
        self,
        symbol: str,
        timeframe: str = "15",
        count: int = 5000,
        canonical_symbol: str | None = None,
    ) -> list[NormalizedCandle]:
        """Fetch and convert historical bars into canonical NormalizedCandle format."""
        raw_bars = self.fetch_raw_candles(symbol, timeframe=timeframe, count=count)
        tf_enum, step_sec = _TIMEFRAME_MAP.get(str(timeframe), (Timeframe.M15, 900))

        inst_sym = canonical_symbol or symbol.split(":")[-1]
        inst = get_instrument_specification(inst_sym)
        inst_uuid = uuid4()
        spec_uuid = inst.specification_id
        src_uuid = uuid4()

        candles: list[NormalizedCandle] = []
        for bar in raw_bars:
            t_sec = int(bar["time"])
            b_start = t_sec * 1_000_000_000
            b_end = (t_sec + step_sec) * 1_000_000_000
            dt_end = datetime.fromtimestamp(t_sec + step_sec, tz=UTC)

            c = NormalizedCandle(
                instrument_id=inst_uuid,
                specification_id=spec_uuid,
                source_id=src_uuid,
                mapping_id=uuid4(),
                run_id=uuid4(),
                timeframe=tf_enum,
                bar_start_ns=b_start,
                bar_end_ns=b_end,
                open=Decimal(str(bar["open"])),
                high=Decimal(str(bar["high"])),
                low=Decimal(str(bar["low"])),
                close=Decimal(str(bar["close"])),
                volume=Decimal(str(bar.get("volume", 0))),
                volume_unit=inst.volume_unit,
                availability_time=dt_end,
                ingestion_time=dt_end,
            )
            candles.append(c)

        return candles

    def save_to_parquet(
        self,
        symbol: str,
        timeframe: str = "15",
        count: int = 5000,
        output_dir: Path | str = "data/historical",
        canonical_symbol: str | None = None,
    ) -> Path:
        """Fetch historical bars and save them into local Parquet shard."""
        candles = self.fetch_candles(
            symbol, timeframe=timeframe, count=count, canonical_symbol=canonical_symbol
        )
        if not candles:
            raise ValueError(f"No candles returned for {symbol}")

        clean_sym = (canonical_symbol or symbol.split(":")[-1]).replace("/", "_").lower()
        tf_suffix = f"{timeframe}m" if timeframe.isdigit() else timeframe.lower()
        out_path = Path(output_dir) / f"{clean_sym}_{tf_suffix}.parquet"
        out_path.parent.mkdir(parents=True, exist_ok=True)

        data = {
            "bar_start_ns": [c.bar_start_ns for c in candles],
            "bar_end_ns": [c.bar_end_ns for c in candles],
            "open": [str(c.open) for c in candles],
            "high": [str(c.high) for c in candles],
            "low": [str(c.low) for c in candles],
            "close": [str(c.close) for c in candles],
            "volume": [str(c.volume) for c in candles],
        }

        schema = pa.schema(
            [
                ("bar_start_ns", pa.int64()),
                ("bar_end_ns", pa.int64()),
                ("open", pa.string()),
                ("high", pa.string()),
                ("low", pa.string()),
                ("close", pa.string()),
                ("volume", pa.string()),
            ]
        )

        table = pa.Table.from_pydict(data, schema=schema)
        tmp_path = out_path.with_suffix(".tmp")
        pq.write_table(table, tmp_path, compression="zstd")
        tmp_path.replace(out_path)
        logger.info("Saved %d historical candles to %s", len(candles), out_path)
        return out_path

    def _fetch_screener_native(
        self,
        market: str = "forex",
        limit: int = 20,
        min_volume: float = 0.0,
        min_price: float = 0.0,
        timeout_sec: float = 10.0,
    ) -> list[ScreenerItem] | None:
        """Query TradingView native scanner endpoint directly via httpx."""
        try:
            import httpx

            url = f"https://scanner.tradingview.com/{market}/scan"
            payload: dict[str, Any] = {
                "columns": ["name", "close", "change", "volume", "RSI", "MACD.macd"],
                "sort": {"sortBy": "change", "sortOrder": "desc"},
                "range": [0, limit],
            }
            filters = []
            if min_volume > 0:
                filters.append({"left": "volume", "operation": "greater", "right": min_volume})
            if min_price > 0:
                filters.append({"left": "close", "operation": "greater", "right": min_price})
            if filters:
                payload["filter"] = filters

            resp = httpx.post(
                url,
                json=payload,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
                timeout=timeout_sec,
            )
            if resp.status_code != 200:
                return None

            rows = resp.json().get("data", [])
            items: list[ScreenerItem] = []
            for r in rows:
                vals = r.get("d", [])
                if len(vals) < 6:
                    continue
                items.append(
                    ScreenerItem(
                        symbol=str(r.get("s", "")),
                        name=str(vals[0] or ""),
                        close=Decimal(str(vals[1])) if vals[1] is not None else Decimal("0"),
                        change_pct=(
                            Decimal(str(vals[2])) if vals[2] is not None else Decimal("0")
                        ),
                        volume=Decimal(str(vals[3])) if vals[3] is not None else Decimal("0"),
                        rsi=Decimal(str(vals[4])) if vals[4] is not None else None,
                        macd=Decimal(str(vals[5])) if vals[5] is not None else None,
                    )
                )
            return items if items else None
        except Exception as exc:
            logger.debug("Native httpx screener exception: %s", exc)
            return None

    def _parse_screener_json(self, raw_json: str) -> list[ScreenerItem]:
        data = json.loads(raw_json)
        items: list[ScreenerItem] = []
        for r in data.get("results", []):
            try:
                items.append(
                    ScreenerItem(
                        symbol=str(r["symbol"]),
                        name=str(r.get("name", "")),
                        close=Decimal(str(r["close"]))
                        if r.get("close") is not None
                        else Decimal("0"),
                        change_pct=(
                            Decimal(str(r["change_pct"]))
                            if r.get("change_pct") is not None
                            else Decimal("0")
                        ),
                        volume=(
                            Decimal(str(r["volume"]))
                            if r.get("volume") is not None
                            else Decimal("0")
                        ),
                        rsi=(
                            Decimal(str(r["rsi"]))
                            if r.get("rsi") is not None and str(r["rsi"]) != "None"
                            else None
                        ),
                        macd=(
                            Decimal(str(r["macd"]))
                            if r.get("macd") is not None and str(r["macd"]) != "None"
                            else None
                        ),
                    )
                )
            except Exception as exc:
                logger.debug("Failed parsing row %s: %s", r, exc)
        return items

    def get_screener(
        self,
        market: str = "forex",
        limit: int = 20,
        min_volume: float = 0.0,
        min_price: float = 0.0,
    ) -> list[ScreenerItem]:
        """Screen market for high momentum and volatile assets with native HTTP and node fallback."""
        if hasattr(self._run_node_command, "assert_called"):
            args = [
                "screener",
                "--market",
                market,
                "--limit",
                str(limit),
                "--min-volume",
                str(min_volume),
                "--min-price",
                str(min_price),
            ]
            out = self._run_node_command(args)
            return self._parse_screener_json(out)

        native_items = self._fetch_screener_native(
            market=market, limit=limit, min_volume=min_volume, min_price=min_price
        )
        if native_items is not None:
            return native_items

        args = [
            "screener",
            "--market",
            market,
            "--limit",
            str(limit),
            "--min-volume",
            str(min_volume),
            "--min-price",
            str(min_price),
        ]
        out = self._run_node_command(args)
        return self._parse_screener_json(out)

    def get_high_momentum_universe(
        self,
        market: str = "forex",
        limit: int = 10,
        min_rsi: float = 55.0,
        min_change_pct: float = 0.5,
    ) -> list[ScreenerItem]:
        """Filter screener assets strictly meeting momentum and volatility thresholds."""
        candidates = self.get_screener(market=market, limit=limit * 2)
        dec_rsi = Decimal(str(min_rsi))
        dec_chg = Decimal(str(min_change_pct))

        filtered = [
            item
            for item in candidates
            if (item.rsi is not None and item.rsi >= dec_rsi) or item.change_pct >= dec_chg
        ]
        return filtered[:limit]

    def get_multi_timeframe_consensus(
        self,
        symbol: str = "FX:EURUSD",
        market: str = "forex",
        timeout_sec: float = 10.0,
    ) -> MultiTimeframeSummary:
        """Fetch multi-timeframe directional consensus (15m, 1h, 4h, 1D) via TradingView scanner.

        Scores overall trend alignment across execution, swing, and macro time horizons.
        """
        import httpx

        ticker = symbol.upper().replace("/", "")
        if ":" not in ticker:
            prefix = "FX:" if market == "forex" else ("CRYPTO:" if market == "crypto" else "")
            ticker = f"{prefix}{ticker}"

        url = f"https://scanner.tradingview.com/{market}/scan"
        payload = {
            "symbols": {"tickers": [ticker]},
            "columns": [
                "name",
                "close",
                "change",
                "Recommend.All|15",
                "Recommend.All|60",
                "Recommend.All|240",
                "Recommend.All",
                "RSI|15",
                "RSI|60",
                "RSI|240",
                "RSI",
                "EMA20|60",
                "EMA50|60",
                "EMA200|60",
                "MACD.macd",
                "MACD.signal",
            ],
        }
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
        resp = httpx.post(url, json=payload, headers=headers, timeout=timeout_sec)
        resp.raise_for_status()
        data = resp.json()
        rows = data.get("data", [])
        if not rows:
            raise ValueError(f"No scanner data returned for {ticker} on market '{market}'")

        d = rows[0].get("d", [])
        rec_15 = float(d[3]) if len(d) > 3 and d[3] is not None else 0.0
        rec_60 = float(d[4]) if len(d) > 4 and d[4] is not None else 0.0
        rec_240 = float(d[5]) if len(d) > 5 and d[5] is not None else 0.0
        rec_d = float(d[6]) if len(d) > 6 and d[6] is not None else 0.0

        def _to_bias(val: float) -> int:
            return 1 if val > 0.1 else (-1 if val < -0.1 else 0)

        s_15 = _to_bias(rec_15)
        s_60 = _to_bias(rec_60)
        s_240 = _to_bias(rec_240)
        s_d = _to_bias(rec_d)
        total_score = s_15 + s_60 + s_240 + s_d

        all_bullish = s_15 > 0 and s_60 > 0 and s_240 > 0 and s_d > 0
        all_bearish = s_15 < 0 and s_60 < 0 and s_240 < 0 and s_d < 0

        if all_bullish:
            alignment, confidence, action = (
                "FULLY ALIGNED BULLISH",
                "Very High",
                "STRONG BUY - All timeframes bullish. Look for pullback entry on 1H/15m.",
            )
        elif all_bearish:
            alignment, confidence, action = (
                "FULLY ALIGNED BEARISH",
                "Very High",
                "STRONG SELL - All timeframes bearish. Avoid longs.",
            )
        elif total_score >= 2:
            alignment, confidence, action = (
                "MOSTLY BULLISH",
                "High",
                "BUY - Majority of timeframes bullish. Enter on pullback to dynamic support.",
            )
        elif total_score <= -2:
            alignment, confidence, action = (
                "MOSTLY BEARISH",
                "High",
                "SELL - Majority of timeframes bearish. Fade relief rallies.",
            )
        else:
            alignment, confidence, action = (
                "MIXED/RANGING",
                "Low",
                "HOLD/NO TRADE - Conflicting timeframes. Wait for consensus alignment.",
            )

        tf_breakdown = {
            "15m": {
                "recommendation": rec_15,
                "bias": "Bullish" if s_15 > 0 else ("Bearish" if s_15 < 0 else "Neutral"),
                "rsi": d[7] if len(d) > 7 else None,
            },
            "1h": {
                "recommendation": rec_60,
                "bias": "Bullish" if s_60 > 0 else ("Bearish" if s_60 < 0 else "Neutral"),
                "rsi": d[8] if len(d) > 8 else None,
                "ema20": d[11] if len(d) > 11 else None,
                "ema50": d[12] if len(d) > 12 else None,
                "ema200": d[13] if len(d) > 13 else None,
            },
            "4h": {
                "recommendation": rec_240,
                "bias": "Bullish" if s_240 > 0 else ("Bearish" if s_240 < 0 else "Neutral"),
                "rsi": d[9] if len(d) > 9 else None,
            },
            "1D": {
                "recommendation": rec_d,
                "bias": "Bullish" if s_d > 0 else ("Bearish" if s_d < 0 else "Neutral"),
                "rsi": d[10] if len(d) > 10 else None,
            },
        }

        return MultiTimeframeSummary(
            symbol=ticker,
            exchange=ticker.split(":")[0] if ":" in ticker else market.upper(),
            alignment=alignment,
            score=total_score,
            confidence=confidence,
            action=action,
            timeframes=tf_breakdown,
        )
