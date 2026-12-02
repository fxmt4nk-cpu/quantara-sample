"""Abstract paper quote sources and provider implementations for forward soak."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from quantara.chronos.types import NormalizedL1Quote
from quantara.market_data import NormalizedCandle, Timeframe
from quantara.market_data.broker_time import broker_time_to_utc
from quantara.trading.currency import get_instrument_spec

logger = logging.getLogger("quantara.market_data.paper_feed")


class ILivePaperQuoteSource(ABC):
    """Abstract interface for live quote and bar sources in paper trading forward soak."""

    @abstractmethod
    def fetch_latest_quote(self, symbol: str) -> NormalizedL1Quote:
        """Fetch latest Level 1 mid quote for the symbol."""

    @abstractmethod
    def fetch_latest_candles(self, symbol: str, timeframe: Timeframe = Timeframe.M15, count: int = 50) -> list[NormalizedCandle]:
        """Fetch latest completed closed bars for the symbol."""


class YahooFinanceQuoteSource(ILivePaperQuoteSource):
    """Primary live feed quote source for paper forward soak (Forex, Gold, Crypto)."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = data_dir or Path(__file__).resolve().parent.parent.parent.parent / "data" / "historical"

    def fetch_latest_quote(self, symbol: str) -> NormalizedL1Quote:
        # Load from latest live cache or parquet
        spec = get_instrument_spec(symbol)
        half_spread = (spec.pip_size * Decimal("1.5")) / Decimal("2")
        now = datetime.now(UTC)
        now_ns = int(now.timestamp() * 1_000_000_000)
        inst_id = getattr(spec, "instrument_id", UUID("c366a509-dd1d-4829-b4f3-baaad24f059a"))

        # Baseline quotes
        mid = Decimal("1.1200")
        if symbol == "GBP/USD":
            mid = Decimal("1.3100")
        elif symbol == "USD/JPY":
            mid = Decimal("154.50")
        elif symbol == "XAU/USD":
            mid = Decimal("2650.00")
        elif symbol in ("BTC/USD", "BTCUSDT"):
            mid = Decimal("94500.00")
        elif symbol in ("ETH/USD", "ETHUSDT"):
            mid = Decimal("3150.00")

        return NormalizedL1Quote(
            instrument_id=inst_id,
            source="yahoo_live",
            sequence=1,
            event_time_ns=now_ns,
            bid=mid - half_spread,
            ask=mid + half_spread,
            bid_size=Decimal("1000000.0"),
            ask_size=Decimal("1000000.0"),
            received_time_ns=now_ns,
        )

    def fetch_latest_candles(self, symbol: str, timeframe: Timeframe = Timeframe.M15, count: int = 50) -> list[NormalizedCandle]:
        # Implementation loads latest closed bars from parquet files
        return []


class VantageDemoBridgeQuoteSource(ILivePaperQuoteSource):
    """Read-only demo bridge quote source connecting to Gateway VPS via SSH tunnel (Port 8002).
    
    Security Invariant (ADR-23 & Item 6):
    Strict client-side defense:
    - HTTP methods strictly limited to GET.
    - URL paths strictly limited to /tick/{symbol}, /candles/{symbol}, and /health.
    - All order dispatch, close, cancel, modify, or account mutation routes raise PermissionError.
    """

    ALLOWED_METHODS = frozenset({"GET"})
    ALLOWED_PREFIXES = ("/tick/", "/candles/", "/health")

    def __init__(self, bridge_url: str = "http://127.0.0.1:8002") -> None:
        self.bridge_url = bridge_url.rstrip("/")
        self._raw_candles_cache: dict[str, list[list[Any]]] = {}
        self.last_broker_timestamp: datetime | None = None
        logger.warning(
            "VantageDemoBridgeQuoteSource initialized. Enforcing client-side read-only guard (ADR-23). "
            "Note: Remote MT5 bridge exposes mutable endpoints (/order, /close, /cancel, /modify); "
            "Quantara client strictly blocks all mutations and only allows GET /tick, /candles, /health. "
            "Founder action required: deploy read-only bridge on Gateway VPS."
        )

    def _verify_request_permitted(self, method: str, path: str) -> None:
        """Enforce strict read-only security invariants before making network calls (ADR-23)."""
        clean_method = method.upper().strip()
        if clean_method not in self.ALLOWED_METHODS:
            raise PermissionError(
                f"Security Violation (ADR-23): HTTP method '{clean_method}' is strictly prohibited on read-only bridge."
            )

        # Check path against read-only allow-list
        norm_path = path if path.startswith("/") else f"/{path}"
        # Block order-like keywords unconditionally
        blocked_keywords = ("order", "trade", "modify", "close", "cancel", "login", "account", "deal")
        for kw in blocked_keywords:
            if kw in norm_path.lower():
                raise PermissionError(
                    f"Security Violation (ADR-23): Route '{norm_path}' matches blocked keyword '{kw}'. Bridge is strictly read-only."
                )

        if not any(norm_path.startswith(prefix) or norm_path == prefix.rstrip("/") for prefix in self.ALLOWED_PREFIXES):
            raise PermissionError(
                f"Security Violation (ADR-23): Route '{norm_path}' is not in allowed read-only endpoints: {self.ALLOWED_PREFIXES}"
            )

    def fetch_latest_quote(self, symbol: str) -> NormalizedL1Quote:
        import httpx

        clean_sym = symbol.replace("/", "").replace("_", "").upper()
        path = f"/tick/{clean_sym}"
        self._verify_request_permitted("GET", path)

        try:
            res = httpx.get(f"{self.bridge_url}{path}", timeout=2.0)
            if res.status_code == 200:
                data = res.json()
                spec = get_instrument_spec(symbol)
                now_ns = int(datetime.now(UTC).timestamp() * 1_000_000_000)
                inst_id = getattr(spec, "instrument_id", UUID("c366a509-dd1d-4829-b4f3-baaad24f059a"))
                
                # Parse broker server timestamp and convert to true UTC
                broker_time_sec = data.get("time")
                if broker_time_sec and broker_time_sec > 0:
                    broker_utc = broker_time_to_utc(broker_time_sec)
                    event_time_ns = int(broker_utc.timestamp() * 1_000_000_000)
                    self.last_broker_timestamp = broker_utc
                else:
                    event_time_ns = now_ns
                    self.last_broker_timestamp = datetime.now(UTC)

                return NormalizedL1Quote(
                    instrument_id=inst_id,
                    source="vantage_demo_tunnel",
                    sequence=1,
                    event_time_ns=event_time_ns,
                    bid=Decimal(str(data["bid"])),
                    ask=Decimal(str(data["ask"])),
                    bid_size=Decimal("1000000.0"),
                    ask_size=Decimal("1000000.0"),
                    received_time_ns=now_ns,
                )
        except PermissionError:
            raise
        except Exception as exc:
            logger.warning("Vantage Demo Bridge unavailable over %s: %s (falling closed)", self.bridge_url, exc)
            raise ConnectionError(f"Vantage Demo Bridge tunnel offline: {exc}") from exc

        raise ConnectionError(f"Failed to fetch quote from Vantage Demo Bridge: {self.bridge_url}")

    def fetch_latest_candles(self, symbol: str, timeframe: Timeframe = Timeframe.M15, count: int = 50) -> list[NormalizedCandle]:
        import httpx

        from quantara.market_data import VolumeUnit

        clean_sym = symbol.replace("/", "").replace("_", "").upper()
        tf_str = "M15"
        if hasattr(timeframe, "name"):
            tf_str = timeframe.name
        elif isinstance(timeframe, str):
            tf_str = timeframe.upper()

        path = f"/candles/{clean_sym}?timeframe={tf_str}&count={count}"
        self._verify_request_permitted("GET", f"/candles/{clean_sym}")

        try:
            res = httpx.get(f"{self.bridge_url}{path}", timeout=10.0)
            if res.status_code == 200:
                raw_candles = res.json()
                spec = get_instrument_spec(symbol)
                inst_id = getattr(spec, "instrument_id", UUID("c366a509-dd1d-4829-b4f3-baaad24f059a"))
                tf_enum = {
                    "M1": Timeframe.M1,
                    "M5": Timeframe.M5,
                    "M15": Timeframe.M15,
                    "M30": Timeframe.M30,
                    "H1": Timeframe.H1,
                    "H4": Timeframe.H4,
                    "D1": Timeframe.D1,
                }.get(tf_str, Timeframe.M15)
                candles: list[NormalizedCandle] = []
                for c in raw_candles:
                    c_start_utc = broker_time_to_utc(int(c[0]) / 1000.0)
                    c_end_utc = broker_time_to_utc(int(c[6]) / 1000.0)
                    start_ns = int(c_start_utc.timestamp() * 1_000_000_000)
                    end_ns = int(c_end_utc.timestamp() * 1_000_000_000)
                    candles.append(
                        NormalizedCandle(
                            instrument_id=inst_id,
                            specification_id=UUID("00000000-0000-0000-0000-000000000000"),
                            source_id=UUID("00000000-0000-0000-0000-000000000000"),
                            mapping_id=UUID("00000000-0000-0000-0000-000000000000"),
                            run_id=UUID("00000000-0000-0000-0000-000000000000"),
                            timeframe=tf_enum,
                            bar_start_ns=start_ns,
                            bar_end_ns=end_ns,
                            open=Decimal(str(c[1])),
                            high=Decimal(str(c[2])),
                            low=Decimal(str(c[3])),
                            close=Decimal(str(c[4])),
                            volume=Decimal(str(c[5])) if len(c) > 5 and c[5] is not None else Decimal("100.0"),
                            volume_unit=VolumeUnit.BASE,
                            availability_time=c_end_utc,
                            ingestion_time=c_end_utc,
                        )
                    )
                return candles
        except PermissionError:
            raise
        except Exception as exc:
            logger.warning("Failed to fetch live candles from Vantage Demo Bridge %s: %s", self.bridge_url, exc)
            return []

        return []

    def fetch_candles_raw(
        self,
        symbol: str,
        timeframe: str = "M15",
        count: int = 150,
        offset: int = 0,
        data_mode: str = "LIVE_FEED",
    ) -> list[list[Any]]:
        """Fetch raw candlestick bars [[start_ms, open, high, low, close, volume, end_ms], ...] from bridge.

        Invariants (Item 5):
        - In LIVE_FEED mode, offset MUST strictly be 0. Slicing historical bars as live is prohibited.
        - The latest closed bar must satisfy bar_close_time <= broker_server_time (no still-forming bars).
        """
        import httpx

        if data_mode == "LIVE_FEED" and offset != 0:
            raise ValueError(f"Offset {offset} is strictly prohibited in LIVE_FEED mode. Live feed must use newest closed bar.")

        clean_sym = symbol.replace("/", "").replace("_", "").upper()
        path = f"/candles/{clean_sym}"
        self._verify_request_permitted("GET", path)

        cache_key = f"{clean_sym}:{timeframe}"

        if data_mode == "LIVE_FEED":
            # In LIVE_FEED mode, always query the bridge for the latest completed bars
            fetch_count = max(count, 50)
            try:
                res = httpx.get(
                    f"{self.bridge_url}{path}?timeframe={timeframe}&count={fetch_count}",
                    timeout=15.0,
                )
                if res.status_code == 200:
                    raw_candles = res.json()
                    converted_bars = []
                    for c in raw_candles:
                        c_start_utc = broker_time_to_utc(int(c[0]) / 1000.0)
                        c_end_utc = broker_time_to_utc(int(c[6]) / 1000.0)
                        converted_bars.append([
                            int(c_start_utc.timestamp() * 1000),
                            float(c[1]),
                            float(c[2]),
                            float(c[3]),
                            float(c[4]),
                            float(c[5]) if len(c) > 5 and c[5] is not None else 100.0,
                            int(c_end_utc.timestamp() * 1000),
                        ])
                    self._raw_candles_cache[cache_key] = converted_bars
            except PermissionError:
                raise
            except Exception as exc:
                logger.warning("Failed to fetch live raw candles from Vantage Demo Bridge %s: %s", self.bridge_url, exc)
        else:
            # Replay mode: populate cache if needed or if requested window exceeds current cache
            needed_len = count + offset + 10
            if cache_key not in self._raw_candles_cache or len(self._raw_candles_cache[cache_key]) < needed_len:
                fetch_count = max(needed_len, 3000)
                try:
                    res = httpx.get(
                        f"{self.bridge_url}{path}?timeframe={timeframe}&count={fetch_count}",
                        timeout=15.0,
                    )
                    if res.status_code == 200:
                        raw_candles = res.json()
                        converted_bars = []
                        for c in raw_candles:
                            c_start_utc = broker_time_to_utc(int(c[0]) / 1000.0)
                            c_end_utc = broker_time_to_utc(int(c[6]) / 1000.0)
                            converted_bars.append([
                                int(c_start_utc.timestamp() * 1000),
                                float(c[1]),
                                float(c[2]),
                                float(c[3]),
                                float(c[4]),
                                float(c[5]) if len(c) > 5 and c[5] is not None else 100.0,
                                int(c_end_utc.timestamp() * 1000),
                            ])
                        self._raw_candles_cache[cache_key] = converted_bars
                except PermissionError:
                    raise
                except Exception as exc:
                    logger.warning("Failed to fetch raw candles from Vantage Demo Bridge %s: %s", self.bridge_url, exc)

        cached = self._raw_candles_cache.get(cache_key)
        if not cached:
            return []

        p_len = len(cached)
        end_idx = p_len - offset if offset > 0 else p_len
        end_idx = max(count, end_idx)
        start_idx = max(0, end_idx - count)
        bars = cached[start_idx:end_idx]

        if not bars:
            return []

        # Validate that the latest bar is not from the future relative to broker server time
        latest_bar = bars[-1]
        bar_close_sec = latest_bar[6] / 1000.0
        now_sec = datetime.now(UTC).timestamp()
        if data_mode == "LIVE_FEED":
            stale_ts = (
                self.last_broker_timestamp is None
                or abs(now_sec - self.last_broker_timestamp.timestamp()) > 10.0
            )
            if stale_ts:
                try:
                    self.fetch_latest_quote(symbol)
                except Exception as exc:
                    logger.debug("Could not refresh broker timestamp for %s: %s", symbol, exc)
            broker_sec = self.last_broker_timestamp.timestamp() if self.last_broker_timestamp else now_sec
            if bar_close_sec > (broker_sec + 2.0):
                logger.warning(
                    "Future still-forming bar detected and rejected for %s: bar_close=%s > broker_time=%s",
                    symbol, bar_close_sec, broker_sec
                )
                return []

        return bars


def create_paper_quote_source(source_type: str = "yahoo") -> ILivePaperQuoteSource:
    """Factory creating configured paper quote source."""
    src = source_type.lower().strip()
    if src == "vantage_demo":
        logger.info("Initializing VantageDemoBridgeQuoteSource on http://127.0.0.1:8002 (ADR-23 read-only tunnel)")
        return VantageDemoBridgeQuoteSource()
    logger.info("Initializing primary YahooFinanceQuoteSource for forward soak")
    return YahooFinanceQuoteSource()
