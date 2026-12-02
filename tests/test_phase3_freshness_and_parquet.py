"""Phase 3 Market Data Freshness and Parquet Write Safety Test Suite.

Verifies:
1. Atomic parquet writing (.tmp -> replace) in data_refresh.py, ensuring reader processes
   never observe partial or locked files.
2. Freshness check passes for refreshed market data archives (eur_usd_1h, eur_usd_15m,
   gbp_usd_15m, usd_jpy_15m, xau_usd_15m) when allow_stale_data=False.
3. Strict fail-closed DataStalenessError enforcement when market data exceeds max_stale_days
   under production settings (QUANTARA_ALLOW_STALE_DATA=false).
4. Absolute SOL ban: refresh_symbol_history rejects SOL, SOL/USD, SOLUSDT unconditionally.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pyarrow.parquet as pq
import pytest

from quantara.factory.data_feed import (
    DataStalenessError,
    check_data_freshness,
    load_market_candles,
)
from quantara.factory.data_refresh import (
    normalize_symbol_name,
    refresh_symbol_history,
)


def test_parquet_atomic_write_safety(tmp_path: Path) -> None:
    """Verify that parquet writes use atomic .tmp file replacement."""
    ref_now = datetime(2026, 11, 24, 5, 0, tzinfo=UTC)
    mock_raw = []
    for i in range(5):
        st = ref_now - timedelta(hours=5 - i)
        et = st + timedelta(hours=1)
        st_ms = int(st.timestamp() * 1000)
        et_ms = int(et.timestamp() * 1000) - 1
        mock_raw.append([st_ms, "1.0900", "1.0950", "1.0880", "1.0920", "1000", et_ms])

    replace_called = False
    original_replace = Path.replace

    def tracked_replace(self: Path, target: Path | str) -> Path:
        nonlocal replace_called
        if str(self).endswith(".tmp"):
            replace_called = True
            # Verify the tmp file actually exists before replacement
            assert self.exists()
        return original_replace(self, target)

    with (
        patch("quantara.factory.data_refresh.fetch_bridge_candles", return_value=mock_raw),
        patch.object(Path, "replace", tracked_replace),
    ):
        res = refresh_symbol_history(
            symbol="EUR/USD",
            timeframe="1h",
            output_dir=tmp_path,
            base_url="http://mock-bridge:8001",
            reference_now=ref_now,
        )

    assert replace_called is True
    assert res.output_path.exists()
    assert not res.output_path.with_suffix(".tmp").exists()
    table = pq.read_table(res.output_path)
    assert len(table) == 5


def test_refreshed_parquets_are_fresh_with_strict_staleness() -> None:
    """Verify that current historical parquets pass freshness check with allow_stale_data=False."""
    symbols = ["EUR/USD", "GBP/USD", "USD/JPY", "XAU/USD"]
    for sym in symbols:
        candles, _ = load_market_candles(
            symbol=sym,
            count=1000,
            holdout_ratio=0.0,
            timeframe="M15",
            allow_stale_data=False,
            enforce_min_span=False,
        )
        assert len(candles) >= 500
        is_fresh, age_days, msg = check_data_freshness(candles, sym, max_stale_days=3.0)
        assert is_fresh is True, f"Market data for {sym} failed freshness: {msg}"
        assert age_days <= 3.0


def test_eur_usd_1h_parquet_is_fresh_with_strict_staleness() -> None:
    """Verify that eur_usd_1h.parquet is fresh and under 3.0 days old."""
    candles, _ = load_market_candles(
        symbol="EUR/USD",
        count=1000,
        holdout_ratio=0.0,
        timeframe="H1",
        allow_stale_data=False,
        enforce_min_span=False,
    )
    assert len(candles) >= 500
    is_fresh, age_days, msg = check_data_freshness(candles, "EUR/USD", max_stale_days=3.0)
    assert is_fresh is True, f"EUR/USD 1h failed freshness: {msg}"
    assert age_days < 1.0  # Freshly updated to today's bars


def test_stale_data_raises_datastalenessexceptions_in_production(tmp_path: Path) -> None:
    """Verify that load_market_candles strictly raises DataStalenessError when stale."""
    # Create synthetic stale parquet (20 days old)
    stale_ref = datetime(2026, 11, 4, 12, 0, tzinfo=UTC)
    mock_raw = []
    for i in range(65):
        st = stale_ref - timedelta(hours=65 - i)
        et = st + timedelta(hours=1)
        st_ms = int(st.timestamp() * 1000)
        et_ms = int(et.timestamp() * 1000) - 1
        mock_raw.append([st_ms, "1.0900", "1.0950", "1.0880", "1.0920", "1000", et_ms])

    with patch("quantara.factory.data_refresh.fetch_bridge_candles", return_value=mock_raw):
        res = refresh_symbol_history(
            symbol="EUR/USD",
            timeframe="1h",
            output_dir=tmp_path,
            base_url="http://mock-bridge:8001",
            reference_now=stale_ref,
        )

    # In production with QUANTARA_ALLOW_STALE_DATA=false, this must fail closed
    with (
        patch.dict(os.environ, {"QUANTARA_ENV": "production", "QUANTARA_ALLOW_STALE_DATA": "false"}),
        patch("pyarrow.parquet.read_table", return_value=pq.read_table(res.output_path)),
        pytest.raises(DataStalenessError, match="failed freshness check"),
    ):
        load_market_candles(
            symbol="EUR/USD",
            count=60,
            holdout_ratio=0.0,
            timeframe="H1",
            allow_stale_data=False,
            enforce_min_span=False,
        )


def test_refresh_symbol_history_enforces_sol_ban() -> None:
    """Verify that absolute SOL ban is enforced in data refresh."""
    for banned in ("SOL", "SOL/USD", "SOLUSDT", "SOL_USD"):
        with pytest.raises(ValueError, match="banned"):
            normalize_symbol_name(banned)

        with pytest.raises(ValueError, match="banned"):
            refresh_symbol_history(
                symbol=banned,
                timeframe="15m",
            )
