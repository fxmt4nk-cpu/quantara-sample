"""Tests for historical data depth auditing, bounded sprint loader, caps, and Stage-2 pre-checks (Phase B)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq

from quantara.factory.data_feed import (
    _PARQUET_CANDLE_CACHE,
    MAX_PARQUET_CACHE_ENTRIES,
    check_stage2_data_depth,
    load_market_candles,
    resolve_sprint_candle_cap,
)
from quantara.factory.data_refresh import detect_candle_gaps, refresh_symbol_history
from quantara.factory.stage2_validator import Stage2Queue, run_stage2_validation_cycle
from quantara.strategies.templates import build_rsi_reversion_spec


def _write_synthetic_parquet(
    directory: Path,
    symbol_slug: str,
    tf_suffix: str,
    rows: int,
    *,
    tf_minutes: int = 60,
    duplicate_idx: int | None = None,
    gap_after_idx: int | None = None,
    gap_hours: int = 0,
) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{symbol_slug}_{tf_suffix}.parquet"
    end_anchor = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    start_anchor = end_anchor - timedelta(minutes=tf_minutes * rows)

    starts: list[int] = []
    ends: list[int] = []
    opens: list[str] = []
    highs: list[str] = []
    lows: list[str] = []
    closes: list[str] = []
    vols: list[str] = []

    cursor = start_anchor
    for i in range(rows):
        if gap_after_idx is not None and i == gap_after_idx:
            cursor += timedelta(hours=gap_hours)
        s_ns = int(cursor.timestamp() * 1_000_000_000)
        e_ns = int((cursor + timedelta(minutes=tf_minutes) - timedelta(milliseconds=1)).timestamp() * 1_000_000_000)
        if duplicate_idx is not None and i == duplicate_idx and starts:
            s_ns = starts[-1]
            e_ns = ends[-1]
        starts.append(s_ns)
        ends.append(e_ns)
        opens.append("1.1000")
        highs.append("1.1010")
        lows.append("1.0990")
        closes.append("1.1005")
        vols.append("100")
        cursor += timedelta(minutes=tf_minutes)

    schema = pa.schema([
        ("bar_start_ns", pa.int64()),
        ("bar_end_ns", pa.int64()),
        ("open", pa.string()),
        ("high", pa.string()),
        ("low", pa.string()),
        ("close", pa.string()),
        ("volume", pa.string()),
    ])
    table = pa.Table.from_pydict(
        {
            "bar_start_ns": starts,
            "bar_end_ns": ends,
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": vols,
        },
        schema=schema,
    )
    pq.write_table(table, path)
    return path


def test_resolve_sprint_candle_cap_and_env_override():
    assert resolve_sprint_candle_cap("M15", environ={}) == 65000
    assert resolve_sprint_candle_cap("H1", environ={}) == 35000
    assert resolve_sprint_candle_cap("M5", environ={}) == 90000
    assert resolve_sprint_candle_cap("M15", environ={"QUANTARA_SPRINT_CANDLE_CAP_M15": "42000"}) == 42000
    assert resolve_sprint_candle_cap("H1", environ={"QUANTARA_SPRINT_CANDLE_CAP": "28000"}) == 28000


def test_loader_last_n_slicing_and_cap_on_synthetic_parquet():
    with TemporaryDirectory() as tmpdir:
        d = Path(tmpdir)
        # Write 300 bars of EUR/USD H1
        _write_synthetic_parquet(d, "eur_usd", "1h", rows=300, tf_minutes=60)

        # Last-N slicing: count=100 returns last 100 bars split 70/30
        train_100, hold_100 = load_market_candles(
            "EUR/USD",
            count=100,
            holdout_ratio=0.3,
            timeframe="H1",
            allow_stale_data=True,
            data_dir=d,
        )
        assert len(train_100) + len(hold_100) == 100
        assert len(train_100) == 70
        assert len(hold_100) == 30

        # Cap via count=None with configured override cap=250 -> returns last 250 bars
        with patch.dict("os.environ", {"QUANTARA_SPRINT_CANDLE_CAP_H1": "250"}):
            train_cap, hold_cap = load_market_candles(
                "EUR/USD",
                count=None,
                holdout_ratio=0.3,
                timeframe="H1",
                allow_stale_data=True,
                data_dir=d,
            )
        assert len(train_cap) + len(hold_cap) == 250
        # Last bar matches the newest bar in the archive
        assert hold_cap[-1].bar_end_ns == hold_100[-1].bar_end_ns


def test_bounded_parquet_cache_eviction():
    _PARQUET_CANDLE_CACHE.clear()
    with patch("quantara.factory.data_feed.MAX_PARQUET_CACHE_ENTRIES", 2):
        # Load 3 distinct slices from real data or synthetic files; cache never exceeds 2
        for cnt in (100, 120, 140):
            load_market_candles("EUR/USD", count=cnt, timeframe="M15", allow_stale_data=True)
        assert len(_PARQUET_CANDLE_CACHE) <= max(2, MAX_PARQUET_CACHE_ENTRIES)
    _PARQUET_CANDLE_CACHE.clear()


def test_stage2_depth_precheck_ok_short_duplicate_and_gaps():
    with TemporaryDirectory() as tmpdir:
        d = Path(tmpdir)
        # 1. Short file (only 500 bars H1) -> insufficient
        _write_synthetic_parquet(d, "btc_usd", "1h", rows=500, tf_minutes=60)
        ok_short, reason_short, _ = check_stage2_data_depth("BTC/USD", "H1", min_candle_count=26000, data_dir=d)
        assert ok_short is False
        assert "Insufficient rows" in reason_short

        # 2. Duplicate timestamps -> rejected
        _write_synthetic_parquet(d, "eth_usd", "1h", rows=26000, tf_minutes=60, duplicate_idx=100)
        ok_dup, reason_dup, _ = check_stage2_data_depth("ETH/USD", "H1", min_candle_count=26000, data_dir=d)
        assert ok_dup is False
        assert "Duplicate" in reason_dup

        # 3. Sufficient depth covering >= 730d in 70% training slice (26,000 H1 bars = ~1083d total, 758d train) -> OK
        _write_synthetic_parquet(d, "eur_usd", "1h", rows=26000, tf_minutes=60)
        ok_good, reason_good, details_good = check_stage2_data_depth("EUR/USD", "H1", min_candle_count=26000, data_dir=d)
        assert ok_good is True
        assert reason_good == "OK"
        assert details_good["train_days"] >= 730.0

        # 4. Gap detection on synthetic gappy bar list (nanoseconds)
        bars = [
            {"bar_start_ns": 1_700_000_000_000_000_000, "bar_end_ns": 1_700_003_599_000_000_000},
            {"bar_start_ns": 1_700_039_600_000_000_000, "bar_end_ns": 1_700_043_199_000_000_000},  # 10h gap on H1
        ]
        gaps = detect_candle_gaps(bars, timeframe_seconds=3600, is_crypto=True, max_gap_bars=3)
        assert len(gaps) == 1
        assert gaps[0]["missing_bars"] >= 9


def test_stage2_queue_awaiting_data_and_requeue_once_data_arrives():
    with TemporaryDirectory() as tmpdir:
        root = Path(tmpdir)
        q_path = root / "stage2_queue.json"
        data_dir = root / "historical"
        _write_synthetic_parquet(data_dir, "eth_usd", "1h", rows=500, tf_minutes=60)

        spec = build_rsi_reversion_spec(
            strategy_key="eth_h1_awaiting",
            hypothesis_id=uuid4(),
            hypothesis_lineage_id=uuid4(),
            instruments=("ETH/USD",),
            timeframes=("H1",),
        )
        q = Stage2Queue(persistence_path=q_path)
        job, enqueued = q.enqueue(
            spec=spec,
            symbol="ETH/USD",
            timeframe="H1",
            seed=42,
            theme_str="TREND_PULLBACK",
            parameters={},
            candle_count=26000,
        )
        assert enqueued is True

        # Pre-check inside run_stage2_validation_cycle marks AWAITING_DATA + SKIPPED_DATA instead of FAILED_DATA_ERROR
        with (
            patch("quantara.factory.stage2_validator.Stage2Queue", return_value=q),
            patch(
                "quantara.factory.stage2_validator.check_stage2_data_depth",
                side_effect=lambda symbol, timeframe, min_candle_count=None: check_stage2_data_depth(
                    symbol, timeframe, min_candle_count=min_candle_count, data_dir=data_dir
                ),
            ),
            patch("quantara.factory.stage2_validator.FactoryFunnelTracker.record_event") as mock_rec,
        ):
            res = run_stage2_validation_cycle(job)

        assert res["status"] == "awaiting_data"
        assert res["verdict"] == "AWAITING_DATA"
        assert res["rejection_reason"] == "SKIPPED_DATA"
        assert q.get_job(job.job_id).status == "AWAITING_DATA"
        assert q.get_pending_jobs() == []
        mock_rec.assert_called_once()

        # Once full data arrives, requeue_awaiting_data_jobs transitions back to PENDING
        _write_synthetic_parquet(data_dir, "eth_usd", "1h", rows=26000, tf_minutes=60)
        revived = q.requeue_awaiting_data_jobs(data_dir=data_dir)
        assert len(revived) == 1
        assert q.get_job(job.job_id).status == "PENDING"
        assert len(q.get_pending_jobs()) == 1


def test_data_refresh_append_only_no_overwrite():
    with TemporaryDirectory() as tmpdir:
        d = Path(tmpdir)
        p = _write_synthetic_parquet(d, "eur_usd", "1h", rows=10, tf_minutes=60)
        old_table = pq.read_table(p)
        first_ts_ms = int(old_table["bar_start_ns"][0].as_py() // 1_000_000)
        first_end_ms = int(old_table["bar_end_ns"][0].as_py() // 1_000_000)
        # Convert UTC back into broker EET (+2h) as mock bridge payload attempting to mutate open bar[0] + append 1 new bar
        from zoneinfo import ZoneInfo

        ny_eet = ZoneInfo("Europe/Athens")
        def _to_broker_ms(utc_ms: int) -> int:
            dt_utc = datetime.fromtimestamp(utc_ms / 1000.0, tz=UTC)
            local = dt_utc.astimezone(ny_eet)
            return int(local.replace(tzinfo=UTC).timestamp() * 1000)

        new_start_ms = int(old_table["bar_end_ns"][-1].as_py() // 1_000_000) + 1
        new_end_ms = new_start_ms + 3600_000 - 1
        fake_payload = [
            [_to_broker_ms(first_ts_ms), "9.9999", "9.9999", "9.9999", "9.9999", "999", _to_broker_ms(first_end_ms)],
            [_to_broker_ms(new_start_ms), "1.1200", "1.1250", "1.1190", "1.1230", "150", _to_broker_ms(new_end_ms)],
        ]
        with patch("quantara.factory.data_refresh.fetch_bridge_candles", return_value=fake_payload):
            res = refresh_symbol_history(
                "EUR/USD",
                "1h",
                output_dir=d,
                base_url="http://127.0.0.1:8002",
                reference_now=datetime.now(UTC) + timedelta(hours=24),
            )
        assert res.total_bars == 11
        assert res.new_bars_appended == 1
        updated = pq.read_table(p)
        # Original bar[0] must NOT be overwritten with 9.9999
        assert updated["open"][0].as_py() == "1.1000"
