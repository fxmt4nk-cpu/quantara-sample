"""Tests for MarkToMarketEngine and Drawdown Watchdog (Phase 7)."""

from __future__ import annotations

from decimal import Decimal

from quantara.control.store import AccountProfile, PositionRecord
from quantara.trading.mtm import MarkToMarketEngine


def test_mtm_valuation_long_and_short() -> None:
    engine = MarkToMarketEngine(initial_equity=Decimal("100000.00"))

    account = AccountProfile(
        account_id="ACC-101",
        name="Paper Account",
        environment="PAPER",
        balance=Decimal("100000.00"),
        equity=Decimal("100000.00"),
        margin_available=Decimal("90000.00"),
        currency="USD",
    )

    positions: dict[str, PositionRecord] = {
        "POS-1": PositionRecord(
            position_id="POS-1",
            symbol="BTCUSDT",
            side="LONG",
            account="ACC-101",
            quantity=Decimal("1.0"),
            entry_price=Decimal("80000.00"),
            mark_price=Decimal("80000.00"),
            unrealized_pnl=Decimal("0.00"),
            leverage=Decimal("3.0"),
            risk_status="NORMAL",
        ),
        "POS-2": PositionRecord(
            position_id="POS-2",
            symbol="ETHUSDT",
            side="SHORT",
            account="ACC-101",
            quantity=Decimal("10.0"),
            entry_price=Decimal("2500.00"),
            mark_price=Decimal("2500.00"),
            unrealized_pnl=Decimal("0.00"),
            leverage=Decimal("3.0"),
            risk_status="NORMAL",
        ),
    }

    # Prices move: BTC up by $2,000 (+2,000), ETH down by $100 (+1,000)
    engine.update_mark_price("BTCUSDT", Decimal("82000.00"))
    engine.update_mark_price("ETHUSDT", Decimal("24000.00").scaleb(-1))  # 2400.00

    report = engine.mark_positions(positions, account, max_drawdown_pct=Decimal("0.10"))

    assert positions["POS-1"].unrealized_pnl == Decimal("2000.00")
    assert positions["POS-2"].unrealized_pnl == Decimal("1000.00")
    assert report.unrealized_pnl == Decimal("3000.00")
    assert report.equity == Decimal("103000.00")
    assert report.peak_equity == Decimal("103000.00")
    assert report.drawdown_pct == Decimal("0.00")
    assert report.is_drawdown_breached is False


def test_mtm_drawdown_breach() -> None:
    engine = MarkToMarketEngine(initial_equity=Decimal("100000.00"))

    account = AccountProfile(
        account_id="ACC-101",
        name="Paper Account",
        environment="PAPER",
        balance=Decimal("100000.00"),
        equity=Decimal("100000.00"),
        margin_available=Decimal("90000.00"),
        currency="USD",
    )

    positions: dict[str, PositionRecord] = {
        "POS-1": PositionRecord(
            position_id="POS-1",
            symbol="BTCUSDT",
            side="LONG",
            account="ACC-101",
            quantity=Decimal("1.0"),
            entry_price=Decimal("80000.00"),
            mark_price=Decimal("80000.00"),
            unrealized_pnl=Decimal("0.00"),
            leverage=Decimal("3.0"),
            risk_status="NORMAL",
        ),
    }

    # BTC crashes by $15,000 -> -15% equity drop
    engine.update_mark_price("BTCUSDT", Decimal("65000.00"))

    report = engine.mark_positions(positions, account, max_drawdown_pct=Decimal("0.10"))

    assert positions["POS-1"].unrealized_pnl == Decimal("-15000.00")
    assert report.equity == Decimal("85000.00")
    assert report.peak_equity == Decimal("100000.00")
    assert report.drawdown_pct == Decimal("0.15")
    assert report.is_drawdown_breached is True
