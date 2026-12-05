"""Phase 3 tests: no fake champion seeding and Grade-A-only closed-loop learning."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import MagicMock

from quantara.factory.knowledge_base import StrategyKnowledgeBase
from quantara.factory.live_learning import summarize_live_lessons


def test_seed_initial_champions_does_not_insert_fake_champions() -> None:
    mock_engine = MagicMock()
    kb = StrategyKnowledgeBase(mock_engine)
    assert kb.seed_initial_champions() == 0


def test_grade_c_and_x_excluded_from_live_lessons() -> None:
    rows = [
        {
            "strategy_id": "s1",
            "symbol": "EUR/USD",
            "evidence_grade": "C",
            "data_mode": "HISTORICAL_REPLAY",
            "net_pnl": Decimal("500.00"),
        },
        {
            "strategy_id": "s1",
            "symbol": "EUR/USD",
            "evidence_grade": "X",
            "data_mode": "LIVE_FEED",
            "net_pnl": Decimal("-200.00"),
        },
    ]
    assert summarize_live_lessons(rows) == []


def test_grade_a_trades_produce_confidence_graded_lessons() -> None:
    rows = [
        {
            "strategy_id": "s_alpha",
            "symbol": "XAU/USD",
            "evidence_grade": "A",
            "data_mode": "LIVE_FEED",
            "net_pnl": Decimal("-20.00") if i < 8 else Decimal("15.00"),
            "entry_fee": Decimal("2.00"),
            "exit_fee": Decimal("2.00"),
            "slippage": Decimal("1.00"),
            "expected_win_rate": "0.60",
            "expected_expectancy": "10.00",
        }
        for i in range(10)
    ]
    lessons = summarize_live_lessons(rows)
    assert len(lessons) == 1
    lesson = lessons[0]
    assert lesson.grade_a_trades == 10
    assert lesson.wins == 2
    assert lesson.win_rate == Decimal("0.2")
    assert lesson.confidence_tier == "MODERATE"
    assert lesson.is_trusted is True
    assert lesson.recommendation == "REVIEW_STRATEGY"
    assert lesson.total_fees == Decimal("40.00")
    assert lesson.total_slippage == Decimal("10.00")
