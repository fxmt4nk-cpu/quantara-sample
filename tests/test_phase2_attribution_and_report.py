"""Phase 2 tests: P&L attribution reconciliation, honest reporting, and account masking."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from quantara.analytics.pnl_attribution import (
    aggregate_daily_attribution,
    attribute_execution,
    format_attribution_markdown,
    mask_account_identifier,
)
from quantara.trading.journal_report import (
    classify_trade_outcome,
    format_journal_telegram_message,
)


def test_attribution_reconciles_to_cent_and_tags_evidence() -> None:
    dt = datetime(2026, 12, 4, 14, 0, tzinfo=UTC)
    a1 = attribute_execution(
        fill_id="f1",
        strategy_id="arlf_xauusd_long",
        symbol="XAU/USD",
        side="buy",
        filled_at=dt,
        data_mode="LIVE_FEED",
        evidence_grade="A",
        exit_reason_code="STOP_LOSS",
        gross_pnl=Decimal("-100.00"),
        entry_fee=Decimal("2.50"),
        exit_fee=Decimal("2.50"),
        slippage_cost=Decimal("1.00"),
        swap=Decimal("-0.50"),
    )
    assert a1.commission_fees == Decimal("5.00")
    assert a1.net_pnl == Decimal("-105.50")
    assert a1.signal_edge_pnl == Decimal("-99.00")
    assert a1.execution_alpha == Decimal("-6.50")
    assert "EXIT_STOP_LOSS" in a1.root_causes

    a2 = attribute_execution(
        fill_id="f2",
        strategy_id="london_orb_gbpusd",
        symbol="GBP/USD",
        side="buy",
        filled_at=dt,
        data_mode="HISTORICAL_REPLAY",
        evidence_grade="C",
        exit_reason_code=None,
        gross_pnl=Decimal("2.00"),
        entry_fee=Decimal("1.50"),
        exit_fee=Decimal("1.50"),
        fill_ratio=Decimal("0.05"),
    )
    assert a2.net_pnl == Decimal("-1.00")
    assert "REPLAY_CONTAMINATION" in a2.root_causes
    assert "PARTIAL_FILL_DISTORTION" in a2.root_causes
    assert "FEE_DRAG_EXCEEDED_GROSS" in a2.root_causes

    daily = aggregate_daily_attribution([a1, a2])
    assert len(daily) == 1
    assert daily[0].trade_count == 2
    assert daily[0].grade_a_count == 1
    assert daily[0].net_pnl == Decimal("-106.50")
    md = format_attribution_markdown(daily)
    assert "| 2026-12-04 | 2 | 1 | $-98.00 |" in md


def test_classify_trade_outcome_never_guesses_from_strategy_name() -> None:
    out = classify_trade_outcome(
        {
            "strategy_id": "arlf_xauusd_long",
            "symbol": "XAU/USD",
            "side": "BUY",
            "realized_pnl": "-50.00",
            "broker_exit_reason_label": "CLIENT",
            "data_mode": "LIVE_FEED",
            "evidence_grade": "A",
            "entry_fee": "1.25",
            "exit_fee": "1.25",
            "slippage": "0.50",
        }
    )
    assert "breakout instead of reversion" not in out["technical_reason"].lower()
    assert "48-bar" not in out["why_closed"].lower()
    assert "0.25" not in out["spread_drag"]
    assert "unknown" in out["why_executed"].lower()
    assert "entry=$1.2500" in out["spread_drag"]


def test_telegram_report_masks_broker_account_number() -> None:
    assert mask_account_identifier("50123456") == "***3456"
    msg = format_journal_telegram_message(
        [
            {
                "symbol": "EUR/USD",
                "side": "BUY",
                "realized_pnl": "12.50",
                "strategy_id": "london_orb_eurusd",
                "decision_reason": "ORB breakout confirmed",
            }
        ],
        window_start=datetime(2026, 12, 3, 18, 0, tzinfo=UTC),
        window_end=datetime(2026, 12, 4, 18, 0, tzinfo=UTC),
        realized_totals=[
            {
                "broker_account": "50123456",
                "net_realized_pnl": "12.50",
                "currency": "USD",
            }
        ],
    )
    assert "50123456" not in msg
    assert "***3456" in msg
