"""Unit tests for StrategyPerformanceTracker & ADR-27 drift enforcement."""

import json
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from quantara.trading.drift import DriftStatus
from quantara.trading.strategy_tracker import StrategyPerformanceTracker


@pytest.fixture
def temp_specs_dir():
    with TemporaryDirectory() as tmpdir:
        specs_dir = Path(tmpdir)
        enrolled_data = {
            "scraped_quickie_usdjpy": {
                "strategy_key": "scraped_quickie_usdjpy",
                "account": "ACC-PAPER",
                "enrolled_by": "Founder",
                "enrolled_at": "2026-10-28T09:00:00+00:00",
                "status": "ACTIVE",
            },
            "scraped_diamond_xauusd": {
                "strategy_key": "scraped_diamond_xauusd",
                "account": "ACC-PAPER",
                "enrolled_by": "Founder",
                "enrolled_at": "2026-10-28T09:00:00+00:00",
                "status": "ACTIVE",
            },
        }
        (specs_dir / "enrolled_strategies.json").write_text(json.dumps(enrolled_data))
        yield specs_dir


def test_tracker_initialization(temp_specs_dir):
    tracker = StrategyPerformanceTracker(specs_dir=temp_specs_dir)
    assert len(tracker.metrics) == 2
    assert "scraped_quickie_usdjpy" in tracker.metrics
    snap = tracker.metrics["scraped_quickie_usdjpy"]
    assert snap.status == "ACTIVE"
    assert snap.completed_trades == 0
    assert snap.total_realized_pnl == Decimal("0.00")
    assert snap.win_rate_pct == 0.0


def test_record_winning_and_losing_trades(temp_specs_dir):
    tracker = StrategyPerformanceTracker(specs_dir=temp_specs_dir)

    # 1. Winning trade: +$50.00
    snap = tracker.record_closed_trade(
        strategy_key="scraped_quickie_usdjpy",
        symbol="USDJPY",
        realized_pnl=Decimal("50.00"),
    )
    assert snap.completed_trades == 1
    assert snap.winning_trades == 1
    assert snap.losing_trades == 0
    assert snap.win_rate_pct == 100.0
    assert snap.total_realized_pnl == Decimal("50.00")
    assert snap.peak_pnl == Decimal("50.00")
    assert snap.max_drawdown_pct == 0.0
    assert snap.drift_status == DriftStatus.HEALTHY.value

    # 2. Losing trade: -$10.00
    snap = tracker.record_closed_trade(
        strategy_key="scraped_quickie_usdjpy",
        symbol="USDJPY",
        realized_pnl=Decimal("-10.00"),
    )
    assert snap.completed_trades == 2
    assert snap.winning_trades == 1
    assert snap.losing_trades == 1
    assert snap.win_rate_pct == 50.0
    assert snap.total_realized_pnl == Decimal("40.00")
    assert snap.peak_pnl == Decimal("50.00")
    # Drawdown: (50 - 40) / 50 = 20.0%
    assert snap.max_drawdown_pct == 20.0


def test_adr27_automatic_suspension_on_drawdown(temp_specs_dir):
    # Set limit to 6.0%
    tracker = StrategyPerformanceTracker(
        specs_dir=temp_specs_dir,
        max_drawdown_limit_pct=6.0,
    )

    # Trade 1: +$100.00 (peak = 100)
    tracker.record_closed_trade(
        strategy_key="scraped_diamond_xauusd",
        symbol="XAUUSD",
        realized_pnl=Decimal("100.00"),
    )

    # Trade 2: -$7.00 -> PnL = 93 -> DD = 7% (exceeds 6% limit)
    snap = tracker.record_closed_trade(
        strategy_key="scraped_diamond_xauusd",
        symbol="XAUUSD",
        realized_pnl=Decimal("-7.00"),
    )

    assert snap.status == "SUSPENDED"
    assert snap.drift_status == DriftStatus.SUSPENDED.value
    assert "ADR-27 breach" in snap.suspension_reason

    # Verify persisted into enrolled_strategies.json
    enrolled_data = json.loads((temp_specs_dir / "enrolled_strategies.json").read_text())
    assert enrolled_data["scraped_diamond_xauusd"]["status"] == "SUSPENDED"
    assert "ADR-27 breach" in enrolled_data["scraped_diamond_xauusd"]["suspension_reason"]


def test_export_soak_metrics(temp_specs_dir):
    tracker = StrategyPerformanceTracker(specs_dir=temp_specs_dir)
    tracker.record_closed_trade(
        strategy_key="scraped_quickie_usdjpy",
        symbol="USDJPY",
        realized_pnl=Decimal("25.50"),
    )

    out_file = tracker.export_soak_metrics()
    assert out_file.exists()
    assert out_file.name == "soak_metrics.json"

    data = json.loads(out_file.read_text())
    assert "strategies" in data
    assert "scraped_quickie_usdjpy" in data["strategies"]
    strat = data["strategies"]["scraped_quickie_usdjpy"]
    assert strat["completed_trades"] == 1
    assert strat["total_realized_pnl"] == "25.50"


def test_allocated_capital_drawdown(temp_specs_dir):
    """Drawdown is calculated relative to allocated strategy capital base."""
    tracker = StrategyPerformanceTracker(
        specs_dir=temp_specs_dir,
        max_drawdown_limit_pct=6.0,
        allocated_capital=Decimal("1000.00"),
    )
    # Trade 1: +$7.57 (HWM = $1007.57)
    tracker.record_closed_trade(
        strategy_key="scraped_diamond_xauusd",
        symbol="XAUUSD",
        realized_pnl=Decimal("7.57"),
    )
    # Trade 2: -$11.34 -> Equity = $996.23 -> DD = $11.34 / $1007.57 = 1.13%
    snap = tracker.record_closed_trade(
        strategy_key="scraped_diamond_xauusd",
        symbol="XAUUSD",
        realized_pnl=Decimal("-11.34"),
    )
    assert snap.status == "ACTIVE"
    assert snap.drift_status == DriftStatus.HEALTHY.value
    assert round(snap.max_drawdown_pct, 1) == 1.1
