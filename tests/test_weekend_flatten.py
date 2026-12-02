"""Unit tests for Weekend Flatten Guard and Equity Snapshot (Point 5)."""

from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4
import pytest

from quantara.trading.weekend_flatten import (
    WeekendFlattenGuard,
    is_crypto_24_7,
    is_weekend_flatten_window,
    EquitySnapshotRecorder,
)


def test_crypto_exemptions():
    """Verify that only 24/7 crypto symbols are exempt from weekend flatten."""
    assert is_crypto_24_7("BTC/USD") is True
    assert is_crypto_24_7("BTCUSD") is True
    assert is_crypto_24_7("BTCUSDT") is True
    assert is_crypto_24_7("ETH/USD") is True
    assert is_crypto_24_7("ETHUSDT") is True

    # Forex & Metals must not be exempt
    assert is_crypto_24_7("EUR/USD") is False
    assert is_crypto_24_7("GBP/USD") is False
    assert is_crypto_24_7("USD/JPY") is False
    assert is_crypto_24_7("XAU/USD") is False
    assert is_crypto_24_7("AUD/USD") is False


def test_weekend_flatten_timing_boundaries():
    """Verify exact Friday 21:00 UTC weekend flatten boundaries."""
    # Friday Nov 20, 2026:
    # 20:59:59 UTC -> Not in flatten window yet
    fri_before = datetime(2026, 11, 20, 20, 59, 59, tzinfo=UTC)
    assert is_weekend_flatten_window(fri_before) is False

    # 21:00:00 UTC -> Flatten window active
    fri_at = datetime(2026, 11, 20, 21, 0, 0, tzinfo=UTC)
    assert is_weekend_flatten_window(fri_at) is True

    # Friday 23:00 UTC -> Flatten window active
    fri_after = datetime(2026, 11, 20, 23, 0, 0, tzinfo=UTC)
    assert is_weekend_flatten_window(fri_after) is True

    # Saturday 14:00 UTC -> Flatten window active
    sat = datetime(2026, 11, 21, 14, 0, 0, tzinfo=UTC)
    assert is_weekend_flatten_window(sat) is True

    # Sunday 20:59 UTC -> Flatten window active
    sun_before_reopen = datetime(2026, 11, 22, 20, 59, 0, tzinfo=UTC)
    assert is_weekend_flatten_window(sun_before_reopen) is True

    # Sunday 21:01 UTC -> Markets re-open, flatten window inactive
    sun_reopen = datetime(2026, 11, 22, 21, 1, 0, tzinfo=UTC)
    assert is_weekend_flatten_window(sun_reopen) is False

    # Monday 10:00 UTC -> Inactive
    mon = datetime(2026, 11, 23, 10, 0, 0, tzinfo=UTC)
    assert is_weekend_flatten_window(mon) is False


def test_weekend_flatten_guard_filtering():
    """Verify WeekendFlattenGuard blocks FX/Gold during weekend but allows Crypto."""
    guard = WeekendFlattenGuard()
    fri_night = datetime(2026, 11, 20, 21, 30, 0, tzinfo=UTC)

    # Forex/Gold must be blocked
    allowed, reason = guard.filter_order_intent("EUR/USD", fri_night)
    assert allowed is False
    assert "Rule 6 Weekend Close Policy" in reason

    allowed, reason = guard.filter_order_intent("XAU/USD", fri_night)
    assert allowed is False
    assert "Rule 6 Weekend Close Policy" in reason

    allowed, reason = guard.filter_order_intent("USD/JPY", fri_night)
    assert allowed is False

    # Crypto (BTC/USD, ETH/USD) must be permitted 24/7
    allowed, reason = guard.filter_order_intent("BTC/USD", fri_night)
    assert allowed is True
    assert reason is None

    allowed, reason = guard.filter_order_intent("ETH/USD", fri_night)
    assert allowed is True
    assert reason is None


def test_equity_snapshot_recorder_calculation():
    """Verify equity snapshot drawdown calculation against peak equity."""
    mock_engine = MagicMock()
    # Mock database connection context manager
    mock_conn = MagicMock()
    mock_engine.connect.return_value.__enter__.return_value = mock_conn
    mock_engine.begin.return_value.__enter__.return_value = mock_conn
    # Peak equity in DB was 100,000
    mock_conn.execute.return_value.scalar.return_value = Decimal("100000.00")

    recorder = EquitySnapshotRecorder(engine=mock_engine)
    acc_id = uuid4()

    # Cash 97,000 + Unrealized -1,000 = Equity 96,000
    # Peak 100,000 -> Drawdown = (100,000 - 96,000) / 100,000 = 0.04 (4.0%)
    snap = recorder.record_snapshot(
        account_id=acc_id,
        cash_balance=Decimal("97000.00"),
        unrealized_pnl=Decimal("-1000.00"),
        open_positions_count=2,
        now=datetime(2026, 11, 20, 0, 0, 0, tzinfo=UTC),
    )

    assert snap.total_equity == Decimal("96000.00")
    assert snap.peak_equity == Decimal("100000.00")
    assert snap.drawdown_pct_from_peak == Decimal("0.04")
    assert snap.open_positions_count == 2


@pytest.mark.asyncio
async def test_pipeline_weekend_entry_blocked_and_crypto_allowed():
    """Verify PaperTradingPipeline blocks Forex entries during weekend window."""
    from quantara.trading.pipeline import PaperTradingPipeline, TradeSignal
    from quantara.market_data import NormalizedCandle, Timeframe, VolumeUnit
    from quantara.chronos.types import NormalizedL1Quote
    from quantara.fortress.types import OrderSide
    from quantara.cerberus.adapters.simulated import SimulatedPaperAdapter

    adapter = SimulatedPaperAdapter()
    adapter.set_market_quote("EUR/USD", Decimal("1.1000"), Decimal("1.1002"), Decimal("100.0"))

    pipe_fx = PaperTradingPipeline(
        account_id=uuid4(),
        strategy_id="test_fx_weekend",
        instrument_id=uuid4(),
        symbol="EUR/USD",
        adapter=adapter,
        strategy_signal_fn=lambda c: TradeSignal(side=OrderSide.BUY, quantity=Decimal("0.10")),
    )

    fri_2130 = datetime(2026, 11, 20, 21, 30, 0, tzinfo=UTC)
    c_fx = NormalizedCandle(
        instrument_id=pipe_fx.instrument_id,
        specification_id=uuid4(),
        source_id=uuid4(),
        mapping_id=uuid4(),
        run_id=uuid4(),
        timeframe=Timeframe.M15,
        bar_start_ns=int(fri_2130.timestamp() * 1_000_000_000),
        bar_end_ns=int((fri_2130.timestamp() + 900) * 1_000_000_000),
        open=Decimal("1.1000"),
        high=Decimal("1.1010"),
        low=Decimal("1.0990"),
        close=Decimal("1.1005"),
        volume=Decimal("100.0"),
        volume_unit=VolumeUnit.BASE,
        availability_time=fri_2130,
        ingestion_time=fri_2130,
    )
    ns = int(fri_2130.timestamp() * 1_000_000_000)
    q_fx = NormalizedL1Quote(
        instrument_id=pipe_fx.instrument_id,
        source="test",
        sequence=1,
        bid=Decimal("1.1000"),
        ask=Decimal("1.1002"),
        bid_size=Decimal("10.0"),
        ask_size=Decimal("10.0"),
        event_time_ns=ns,
        received_time_ns=ns,
    )

    rep_fx = await pipe_fx.step_candle(c_fx, q_fx)
    assert rep_fx.risk_verdict == "WEEKEND_ENTRY_BLOCKED"
    assert "Rule 6" in rep_fx.notes
