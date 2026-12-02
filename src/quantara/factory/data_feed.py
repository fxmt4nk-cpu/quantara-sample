"""Market data feed and point-in-time candle preparation for Alpha Factory.

Fetches institutional OHLCV series, normalizes with exact Decimal arithmetic,
and splits into training/validation and sealed holdout partitions.
"""

from __future__ import annotations

import logging
import os
from collections import OrderedDict
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from quantara.market_data import (
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    Timeframe,
    VolumeUnit,
)

logger = logging.getLogger("quantara.factory.data_feed")

MAX_PARQUET_CACHE_ENTRIES = max(1, int(os.environ.get("QUANTARA_PARQUET_CACHE_MAX_ENTRIES", "4")))
_PARQUET_CANDLE_CACHE: OrderedDict[
    tuple[str, str, int, float],
    tuple[tuple[NormalizedCandle, ...], tuple[NormalizedCandle, ...]],
] = OrderedDict()

# Measured-safe sprint bar caps (keeping WFO + 50-trial screening << 6m and RSS < 1.5 GB
# while meeting or exceeding Stage-2 minimum depth & span requirements on M5/M15/M30/H1/H4/D1).
DEFAULT_SPRINT_CANDLE_CAPS: dict[str, int] = {
    "M1": 120000,
    "M5": 90000,
    "M15": 65000,
    "M30": 40000,
    "H1": 35000,
    "H4": 12000,
    "D1": 3000,
}

_TF_CANON_MAP: dict[str, str] = {
    "1M": "M1",
    "M1": "M1",
    "5M": "M5",
    "M5": "M5",
    "15M": "M15",
    "M15": "M15",
    "30M": "M30",
    "M30": "M30",
    "1H": "H1",
    "H1": "H1",
    "4H": "H4",
    "H4": "H4",
    "1D": "D1",
    "D1": "D1",
}


def resolve_sprint_candle_cap(
    timeframe: str | Timeframe,
    environ: Mapping[str, str] | None = None,
) -> int:
    """Resolve the configured maximum research bars for a timeframe.

    Uses per-timeframe env override ``QUANTARA_SPRINT_CANDLE_CAP_<TF>`` or
    global ``QUANTARA_SPRINT_CANDLE_CAP``, falling back to ``DEFAULT_SPRINT_CANDLE_CAPS``.
    """
    env = environ if environ is not None else os.environ
    tf_raw = timeframe.value if isinstance(timeframe, Timeframe) else str(timeframe)
    canon_tf = _TF_CANON_MAP.get(tf_raw.strip().upper(), "M15")

    per_tf_key = f"QUANTARA_SPRINT_CANDLE_CAP_{canon_tf}"
    if per_tf_key in env and str(env[per_tf_key]).strip():
        return max(100, int(env[per_tf_key]))
    if "QUANTARA_SPRINT_CANDLE_CAP" in env and str(env["QUANTARA_SPRINT_CANDLE_CAP"]).strip():
        return max(100, int(env["QUANTARA_SPRINT_CANDLE_CAP"]))
    return DEFAULT_SPRINT_CANDLE_CAPS.get(canon_tf, 65000)


class DataFeedError(Exception):
    """Base exception for data feed issues."""


class DataStalenessError(DataFeedError):
    """Raised when market data is older than allowed staleness threshold."""


class InsufficientHistoryError(DataFeedError):
    """Raised when historical data does not meet minimum training span."""


TIMEFRAME_MIN_SPAN_DAYS: dict[str, int] = {
    "1m": 180,
    "m1": 180,
    "5m": 180,
    "m5": 180,
    "15m": 365,
    "m15": 365,
    "30m": 365,
    "m30": 365,
    "1h": 730,
    "h1": 730,
    "4h": 730,
    "h4": 730,
    "1d": 730,
    "d1": 730,
}


def check_data_freshness(
    candles: list[NormalizedCandle] | tuple[NormalizedCandle, ...],
    symbol: str,
    max_stale_days: int = 3,
    reference_time: datetime | None = None,
) -> tuple[bool, float, str]:
    """Validate that the newest candle is fresh relative to the reference time.

    Calendar-aware:
    - Forex & Commodities close Friday ~22:00 UTC and reopen Sunday ~22:00 UTC.
    - If reference_time falls during a weekend closure, the newest candle is compared
      against Friday 22:00 UTC, preventing false staleness alerts on weekends.
    - Crypto trades 24/7 and is evaluated continuously.

    Returns:
        (is_fresh, age_days, message)
    """
    if not candles:
        return False, 999.0, "Candle dataset is empty."

    inst = get_instrument_specification(symbol)
    is_crypto = inst.product_type == ProductType.CRYPTO

    now_dt = reference_time or datetime.now(UTC)
    newest_bar = candles[-1]
    newest_end = datetime.fromtimestamp(newest_bar.bar_end_ns / 1_000_000_000, tz=UTC)

    if is_crypto:
        age_sec = (now_dt - newest_end).total_seconds()
        age_days = max(0.0, age_sec / 86400.0)
        if age_days > max_stale_days:
            return False, age_days, f"Crypto candle data is stale: newest bar is {age_days:.1f} days old (limit: {max_stale_days}d)."
        return True, age_days, f"Crypto candle data is fresh ({age_days:.1f} days old)."

    weekday = now_dt.weekday()
    is_weekend = (
        (weekday == 4 and now_dt.hour >= 22)
        or weekday == 5
        or (weekday == 6 and now_dt.hour < 22)
    )

    if is_weekend:
        days_back = (weekday - 4) % 7
        if days_back == 0 and now_dt.hour < 22:
            days_back = 7
        last_friday_close = (now_dt - timedelta(days=days_back)).replace(
            hour=22, minute=0, second=0, microsecond=0
        )
        age_since_close_sec = (last_friday_close - newest_end).total_seconds()
        age_days = max(0.0, age_since_close_sec / 86400.0)
        if age_days > max_stale_days:
            return False, age_days, f"Forex/Gold candle data is stale: newest bar was {age_days:.1f} days before weekend close (limit: {max_stale_days}d)."
        return True, age_days, f"Market is currently closed for weekend; Friday close bar is fresh (age: {age_days:.2f}d)."

    age_sec = (now_dt - newest_end).total_seconds()
    age_days = max(0.0, age_sec / 86400.0)
    if age_days > max_stale_days:
        return False, age_days, f"Forex/Gold candle data is stale: newest bar is {age_days:.1f} days old (limit: {max_stale_days}d)."
    return True, age_days, f"Candle data is fresh ({age_days:.1f} days old)."


def check_training_history_span(
    candles: list[NormalizedCandle] | tuple[NormalizedCandle, ...],
    timeframe: str | Timeframe,
    symbol: str,
) -> tuple[bool, float, float]:
    """Verify that candles cover the mandatory institutional minimum training span.

    Requirements:
    - 1m / 5m: >= 180 days (6 months)
    - 15m / 30m: >= 365 days (12 months)
    - 1h / 4h / 1d: >= 730 days (24 months)

    Returns:
        (is_sufficient, actual_days, required_days)
    """
    if len(candles) < 2:
        return False, 0.0, 365.0

    tf_str = timeframe.value.lower() if isinstance(timeframe, Timeframe) else str(timeframe).lower()
    tf_clean = tf_str.replace("timeframe.", "")
    req_days = float(TIMEFRAME_MIN_SPAN_DAYS.get(tf_clean, 365))

    t_start = datetime.fromtimestamp(candles[0].bar_start_ns / 1_000_000_000, tz=UTC)
    t_end = datetime.fromtimestamp(candles[-1].bar_end_ns / 1_000_000_000, tz=UTC)
    actual_days = max(0.0, (t_end - t_start).total_seconds() / 86400.0)

    is_sufficient = actual_days >= req_days
    return is_sufficient, actual_days, req_days

SYMBOL_TICKER_MAP: dict[str, str] = {
    "XAU/USD": "GC=F",
    "XAUUSD": "GC=F",
    "USD/JPY": "JPY=X",
    "USDJPY": "JPY=X",
    "EUR/USD": "EURUSD=X",
    "EURUSD": "EURUSD=X",
    "GBP/USD": "GBPUSD=X",
    "GBPUSD": "GBPUSD=X",
    "BTC/USD": "BTC-USD",
    "BTCUSD": "BTC-USD",
    "ETH/USD": "ETH-USD",
    "ETHUSD": "ETH-USD",
}


def get_instrument_specification(symbol: str) -> InstrumentSpecification:
    """Return instrument specifications with provisional, unverified commission assumptions."""
    sym_upper = symbol.upper().replace("/", "")
    if sym_upper in ("SOLUSD", "SOLUSDT", "SOL"):
        raise ValueError(f"Symbol '{symbol}' is strictly excluded from Alpha Factory discovery universe.")
    if sym_upper in ("XAUUSD", "GC=F"):
        return InstrumentSpecification(
            product_type=ProductType.FOREX,
            base="XAU",
            quote="USD",
            venue="vantage",
            tick_size=Decimal("0.01"),
            contract_multiplier=Decimal("100"),
            volume_unit=VolumeUnit.CONTRACT,
            commission_per_lot=Decimal("7.0"),
            commission_type="PER_LOT",
        )
    if sym_upper in ("USDJPY", "JPY=X"):
        return InstrumentSpecification(
            product_type=ProductType.FOREX,
            base="USD",
            quote="JPY",
            venue="vantage",
            tick_size=Decimal("0.001"),
            contract_multiplier=Decimal("100000"),
            volume_unit=VolumeUnit.CONTRACT,
            commission_per_lot=Decimal("6.0"),
            commission_type="PER_LOT",
        )
    if sym_upper in ("EURUSD", "EURUSD=X"):
        return InstrumentSpecification(
            product_type=ProductType.FOREX,
            base="EUR",
            quote="USD",
            venue="vantage",
            tick_size=Decimal("0.00001"),
            contract_multiplier=Decimal("100000"),
            volume_unit=VolumeUnit.CONTRACT,
            commission_per_lot=Decimal("6.0"),
            commission_type="PER_LOT",
        )
    if sym_upper in ("GBPUSD", "GBPUSD=X"):
        return InstrumentSpecification(
            product_type=ProductType.FOREX,
            base="GBP",
            quote="USD",
            venue="vantage",
            tick_size=Decimal("0.00001"),
            contract_multiplier=Decimal("100000"),
            volume_unit=VolumeUnit.CONTRACT,
            commission_per_lot=Decimal("6.0"),
            commission_type="PER_LOT",
        )
    if sym_upper in ("BTCUSD", "BTCUSDT", "BTC-USD"):
        return InstrumentSpecification(
            product_type=ProductType.CRYPTO,
            base="BTC",
            quote="USD",
            venue="coinbase",
            tick_size=Decimal("0.10"),
            contract_multiplier=Decimal("1"),
            volume_unit=VolumeUnit.BASE,
            commission_per_lot=Decimal("0.001"),
            commission_type="PERCENTAGE",
        )
    if sym_upper in ("ETHUSD", "ETHUSDT", "ETH-USD"):
        return InstrumentSpecification(
            product_type=ProductType.CRYPTO,
            base="ETH",
            quote="USD",
            venue="coinbase",
            tick_size=Decimal("0.01"),
            contract_multiplier=Decimal("1"),
            volume_unit=VolumeUnit.BASE,
            commission_per_lot=Decimal("0.001"),
            commission_type="PERCENTAGE",
        )
    if sym_upper in ("AUDUSD", "AUDUSD=X"):
        return InstrumentSpecification(
            product_type=ProductType.FOREX,
            base="AUD",
            quote="USD",
            venue="vantage",
            tick_size=Decimal("0.00001"),
            contract_multiplier=Decimal("100000"),
            volume_unit=VolumeUnit.CONTRACT,
            commission_per_lot=Decimal("6.0"),
            commission_type="PER_LOT",
        )
    if sym_upper in ("USDCAD", "USDCAD=X"):
        return InstrumentSpecification(
            product_type=ProductType.FOREX,
            base="USD",
            quote="CAD",
            venue="vantage",
            tick_size=Decimal("0.00001"),
            contract_multiplier=Decimal("100000"),
            volume_unit=VolumeUnit.CONTRACT,
            commission_per_lot=Decimal("6.0"),
            commission_type="PER_LOT",
        )
    if sym_upper in ("US30", "US30USD", "DJI"):
        return InstrumentSpecification(
            product_type=ProductType.INDEX,
            base="US30",
            quote="USD",
            venue="vantage",
            tick_size=Decimal("1.0"),
            contract_multiplier=Decimal("1"),
            volume_unit=VolumeUnit.CONTRACT,
            commission_per_lot=Decimal("2.0"),
            commission_type="PER_LOT",
        )
    if sym_upper in ("NAS100", "NAS100USD", "NDX", "USTEC"):
        return InstrumentSpecification(
            product_type=ProductType.INDEX,
            base="NAS100",
            quote="USD",
            venue="vantage",
            tick_size=Decimal("0.1"),
            contract_multiplier=Decimal("1"),
            volume_unit=VolumeUnit.CONTRACT,
            commission_per_lot=Decimal("2.0"),
            commission_type="PER_LOT",
        )

    return InstrumentSpecification(
        product_type=ProductType.FOREX,
        base=sym_upper[:3],
        quote=sym_upper[3:6] if len(sym_upper) >= 6 else "USD",
        venue="vantage",
        tick_size=Decimal("0.0001"),
        contract_multiplier=Decimal("100000"),
        volume_unit=VolumeUnit.CONTRACT,
        commission_per_lot=Decimal("6.0"),
        commission_type="PER_LOT",
    )


def _generate_synthetic_candles(
    count: int = 500,
    base_price: Decimal = Decimal("2650.0"),
    step: Decimal = Decimal("1.5"),
) -> list[NormalizedCandle]:
    """Fallback generator for deterministic offline execution."""
    candles: list[NormalizedCandle] = []
    base_dt = datetime.now(UTC) - timedelta(minutes=5 * count)
    price = base_price

    for i in range(count):
        if (i // 6) % 2 == 0:
            price += step
        else:
            price -= step / Decimal("2")

        bar_start = base_dt + timedelta(minutes=5 * i)
        bar_end = bar_start + timedelta(minutes=5)

        c = NormalizedCandle(
            instrument_id=UUID("11111111-1111-4111-8111-111111111111"),
            specification_id=UUID("22222222-2222-4222-8222-222222222222"),
            source_id=UUID("33333333-3333-4333-8333-333333333333"),
            mapping_id=UUID("44444444-4444-4444-8444-444444444444"),
            run_id=UUID("55555555-5555-4555-8555-555555555555"),
            timeframe=Timeframe.M5,
            bar_start_ns=int(bar_start.timestamp() * 1_000_000_000),
            bar_end_ns=int(bar_end.timestamp() * 1_000_000_000),
            open=price,
            high=price + Decimal("0.8"),
            low=price - Decimal("0.8"),
            close=price + Decimal("0.2"),
            volume=Decimal("100"),
            volume_unit=VolumeUnit.CONTRACT,
            availability_time=bar_end,
            ingestion_time=bar_end,
        )
        candles.append(c)
    return candles


def load_market_candles(
    symbol: str = "XAU/USD",
    count: int | None = 20000,  # Default local Parquet bars; None uses per-timeframe cap
    holdout_ratio: float = 0.3,
    allow_synthetic: bool = False,
    timeframe: str | Timeframe = Timeframe.M15,
    max_stale_days: int = 3,
    allow_stale_data: bool | None = None,
    enforce_min_span: bool = False,
    data_dir: Path | str | None = None,
) -> tuple[tuple[NormalizedCandle, ...], tuple[NormalizedCandle, ...]]:
    """Download live candles or generate synthetic point-in-time candles.

    Returns:
        (train_and_val_candles, sealed_holdout_candles)
    """
    inst = get_instrument_specification(symbol)

    candles: list[NormalizedCandle] = []

    # Map timeframe string/enum to parquet file suffix and enum
    tf_str_map = {
        "1m": "1m", "m1": "1m", Timeframe.M1: "1m",
        "5m": "5m", "m5": "5m", Timeframe.M5: "5m",
        "15m": "15m", "m15": "15m", Timeframe.M15: "15m",
        "30m": "30m", "m30": "30m", Timeframe.M30: "30m",
        "1h": "1h", "h1": "1h", Timeframe.H1: "1h",
        "4h": "4h", "h4": "4h", Timeframe.H4: "4h",
        "1d": "1d", "d1": "1d", Timeframe.D1: "1d",
    }
    tf_key = str(timeframe).lower()
    tf_suffix = tf_str_map.get(tf_key, tf_str_map.get(timeframe, "15m"))

    tf_enum_map = {
        "1m": Timeframe.M1,
        "5m": Timeframe.M5,
        "15m": Timeframe.M15,
        "30m": Timeframe.M30,
        "1h": Timeframe.H1,
        "4h": Timeframe.H4,
        "1d": Timeframe.D1,
    }
    actual_tf_enum = tf_enum_map.get(tf_suffix, Timeframe.M15)
    effective_count = (
        resolve_sprint_candle_cap(actual_tf_enum)
        if (count is None or count <= 0)
        else int(count)
    )

    clean_sym = symbol.replace("/", "_").lower()
    cache_key = (clean_sym, tf_suffix, effective_count, holdout_ratio)
    if data_dir is None and cache_key in _PARQUET_CANDLE_CACHE:
        _PARQUET_CANDLE_CACHE.move_to_end(cache_key)
        return _PARQUET_CANDLE_CACHE[cache_key]

    # 1. Fast path: load from local multi-month Parquet archive if available
    repo_root = Path(__file__).resolve().parents[3]
    if data_dir is not None:
        candidate_paths = [Path(data_dir) / f"{clean_sym}_{tf_suffix}.parquet"]
    else:
        candidate_paths = [
            Path("data/historical") / f"{clean_sym}_{tf_suffix}.parquet",
            repo_root / "data/historical" / f"{clean_sym}_{tf_suffix}.parquet",
        ]
    parquet_path = next((p for p in candidate_paths if p.exists()), candidate_paths[0])

    if not parquet_path.exists():
        if allow_synthetic or os.environ.get("QUANTARA_ALLOW_SYNTHETIC_DATA") == "true":
            logger.warning(
                "Parquet archive missing for %s at %s. Using synthetic candles.",
                symbol,
                parquet_path,
            )
            candles = _generate_synthetic_candles(effective_count)
        else:
            raise FileNotFoundError(
                f"Parquet archive required for {symbol}: {parquet_path}\n"
                f"WFO validation must use institutional data. Run:\n"
                f"  ./.venv/bin/python scripts/export_mt5_history.py --symbol {symbol} --timeframe {actual_tf_enum.value} --count 100000"
            )

    if not candles:
        try:
            import pyarrow.parquet as pq  # type: ignore[import-untyped]

            table = pq.read_table(parquet_path)
            p_len = len(table)
            start_row = max(0, p_len - effective_count)
            sliced = table.slice(start_row, min(effective_count, p_len))
            p_dict = sliced.to_pydict()

            inst_uuid = uuid4()
            spec_uuid = inst.specification_id
            src_uuid = uuid4()

            for i in range(len(sliced)):
                b_start = int(p_dict["bar_start_ns"][i])
                b_end = int(p_dict["bar_end_ns"][i])
                dt_end = datetime.fromtimestamp(b_end / 1_000_000_000, tz=UTC)
                c = NormalizedCandle(
                    instrument_id=inst_uuid,
                    specification_id=spec_uuid,
                    source_id=src_uuid,
                    mapping_id=uuid4(),
                    run_id=uuid4(),
                    timeframe=actual_tf_enum,
                    bar_start_ns=b_start,
                    bar_end_ns=b_end,
                    open=Decimal(str(p_dict["open"][i])),
                    high=Decimal(str(p_dict["high"][i])),
                    low=Decimal(str(p_dict["low"][i])),
                    close=Decimal(str(p_dict["close"][i])),
                    volume=Decimal(str(p_dict["volume"][i])),
                    volume_unit=inst.volume_unit,
                    availability_time=dt_end,
                    ingestion_time=dt_end,
                )
                candles.append(c)
            logger.info(
                "Loaded %d high-res candles from local Parquet archive: %s (Timeframe: %s, cap=%d)",
                len(candles),
                parquet_path,
                actual_tf_enum.value,
                effective_count,
            )
        except Exception as p_err:
            logger.error("Could not read local Parquet %s: %s", parquet_path, p_err)
            raise

    min_required = min(effective_count, 60)
    if len(candles) < min_required:
        raise ValueError(
            f"Insufficient data in Parquet for {symbol}: got {len(candles)} candles, need at least {min_required}.\n"
            f"Re-export with higher --count."
        )

    # 2. Freshness check
    allow_stale = (
        allow_stale_data
        if allow_stale_data is not None
        else (os.environ.get("QUANTARA_ALLOW_STALE_DATA", "true" if os.environ.get("QUANTARA_ENV") == "test" else "false").lower() == "true")
    )
    is_fresh, age_days, fresh_msg = check_data_freshness(candles, symbol, max_stale_days=max_stale_days)
    if not is_fresh:
        if not allow_stale:
            raise DataStalenessError(
                f"Market data for {symbol} failed freshness check: {fresh_msg}. "
                f"Run scripts/refresh_market_data.py --symbol {symbol} or set QUANTARA_ALLOW_STALE_DATA=true for offline research."
            )
        logger.warning("Market data for %s is stale (%s), but allow_stale_data=True.", symbol, fresh_msg)

    split_idx = int(len(candles) * (1.0 - holdout_ratio))
    train_val = tuple(candles[:split_idx])
    holdout = tuple(candles[split_idx:])

    # 3. Training span check
    if enforce_min_span:
        is_suff, actual_d, req_d = check_training_history_span(train_val, actual_tf_enum, symbol)
        if not is_suff:
            raise InsufficientHistoryError(
                f"Insufficient historical data span for {symbol} ({actual_tf_enum.value}): "
                f"training slice covers {actual_d:.1f} days, requires at least {req_d:.1f} days."
            )

    if data_dir is None:
        while len(_PARQUET_CANDLE_CACHE) >= MAX_PARQUET_CACHE_ENTRIES:
            _PARQUET_CANDLE_CACHE.popitem(last=False)
        _PARQUET_CANDLE_CACHE[cache_key] = (train_val, holdout)

    try:
        import pyarrow as pa
        pa.default_memory_pool().release_unused()
    except Exception:
        pass

    return train_val, holdout


def check_stage2_data_depth(
    symbol: str,
    timeframe: str | Timeframe,
    *,
    min_candle_count: int | None = None,
    holdout_ratio: float = 0.3,
    data_dir: Path | str | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    """Pre-check whether historical Parquet depth satisfies Stage-2 requirements (Phase B4).

    Verifies archive existence, row count >= min_candle_count, zero duplicate timestamps,
    and 70% training slice span >= TIMEFRAME_MIN_SPAN_DAYS. Fails closed without side effects.
    """
    import pyarrow.parquet as pq

    tf_str_map = {
        "1m": "1m", "m1": "1m", Timeframe.M1: "1m",
        "5m": "5m", "m5": "5m", Timeframe.M5: "5m",
        "15m": "15m", "m15": "15m", Timeframe.M15: "15m",
        "30m": "30m", "m30": "30m", Timeframe.M30: "30m",
        "1h": "1h", "h1": "1h", Timeframe.H1: "1h",
        "4h": "4h", "h4": "4h", Timeframe.H4: "4h",
        "1d": "1d", "d1": "1d", Timeframe.D1: "1d",
    }
    tf_key = str(timeframe).lower()
    tf_suffix = tf_str_map.get(tf_key, tf_str_map.get(timeframe, "15m"))
    canon_tf = _TF_CANON_MAP.get(tf_suffix.upper(), "M15")

    default_mins = {
        "M1": 260000,
        "M5": 80000,
        "M15": 55000,
        "M30": 28000,
        "H1": 26000,
        "H4": 7000,
        "D1": 1100,
    }
    req_count = int(min_candle_count if min_candle_count is not None else default_mins.get(canon_tf, 55000))
    req_days = float(TIMEFRAME_MIN_SPAN_DAYS.get(tf_suffix, 365))

    clean_sym = symbol.replace("/", "_").lower()
    repo_root = Path(__file__).resolve().parents[3]
    if data_dir is not None:
        candidate_paths = [Path(data_dir) / f"{clean_sym}_{tf_suffix}.parquet"]
    else:
        candidate_paths = [
            Path("data/historical") / f"{clean_sym}_{tf_suffix}.parquet",
            repo_root / "data/historical" / f"{clean_sym}_{tf_suffix}.parquet",
        ]
    parquet_path = next((p for p in candidate_paths if p.exists()), candidate_paths[0])

    details: dict[str, Any] = {
        "symbol": symbol,
        "timeframe": canon_tf,
        "parquet_path": str(parquet_path),
        "required_rows": req_count,
        "required_train_days": req_days,
        "rows": 0,
        "train_days": 0.0,
    }

    if not parquet_path.exists():
        return False, f"Missing historical Parquet {parquet_path.name} for {symbol} {canon_tf}", details

    try:
        table = pq.read_table(parquet_path, columns=["bar_start_ns", "bar_end_ns"])
    except Exception as exc:
        return False, f"Unreadable Parquet {parquet_path.name}: {exc}", details

    n_rows = len(table)
    details["rows"] = n_rows
    if n_rows < req_count:
        return (
            False,
            f"Insufficient rows for {symbol} {canon_tf}: {n_rows} < required {req_count}",
            details,
        )

    starts = table["bar_start_ns"].to_pylist()
    ends = table["bar_end_ns"].to_pylist()
    if len(set(starts)) != len(starts):
        return False, f"Duplicate bar timestamps detected in {parquet_path.name}", details

    split_idx = max(1, int(n_rows * (1.0 - holdout_ratio)))
    train_days = max(0.0, (int(ends[split_idx - 1]) - int(starts[0])) / (86400.0 * 1_000_000_000))
    details["train_days"] = round(train_days, 1)
    if train_days < req_days:
        return (
            False,
            f"Insufficient training span for {symbol} {canon_tf}: {train_days:.1f}d < required {req_days:.1f}d",
            details,
        )

    return True, "OK", details
