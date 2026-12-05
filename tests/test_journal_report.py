from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from quantara.control.live_transport import LiveTelegramTransport
from quantara.trading.journal_report import (
    build_trade_journal_report,
    historical_pattern_insights,
    mark_report_sent,
    prepare_report_window,
)
from quantara.trading.persistence import PostgresStatePersistence


class _Result:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def mappings(self) -> _Result:
        return self

    def fetchall(self) -> list[dict[str, Any]]:
        return self.rows


class _Connection:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def execute(self, statement: Any, params: dict[str, Any]) -> _Result:
        sql = str(statement)
        self.calls.append((sql, params))
        if "trading.executions" in sql:
            return _Result([{"fill_id": "fill-1", "realized_pnl": Decimal("12.3400")}])
        if "trading.order_events" in sql:
            return _Result([{"event_id": "order-event-1", "reason": "filled"}])
        if "trading.reconciliation_events" in sql:
            return _Result([{"reconciliation_id": "recon-1", "discrepancy_type": "none"}])
        return _Result([])


class _Engine:
    def __init__(self) -> None:
        self.connection = _Connection()

    @contextmanager
    def connect(self):
        yield self.connection


def _persistence(engine: _Engine) -> PostgresStatePersistence:
    instance = PostgresStatePersistence.__new__(PostgresStatePersistence)
    instance._engine = engine
    return instance


def test_load_trade_journal_uses_half_open_utc_window() -> None:
    engine = _Engine()
    start = datetime(2026, 11, 4, 23, 11, tzinfo=UTC)
    end = start + timedelta(days=1)

    journal = _persistence(engine).load_trade_journal(start, end)

    assert journal == {
        "executions": [{"fill_id": "fill-1", "realized_pnl": Decimal("12.3400")}],
        "order_events": [{"event_id": "order-event-1", "reason": "filled"}],
        "reconciliation_events": [{"reconciliation_id": "recon-1", "discrepancy_type": "none"}],
    }
    assert len(engine.connection.calls) == 3
    for _, params in engine.connection.calls:
        assert params == {"window_start": start, "window_end": end}
    statements = [sql for sql, _ in engine.connection.calls]
    assert "e.recorded_at >= :window_start" in statements[0]
    assert "e.recorded_at IS NULL" in statements[0]
    assert "e.filled_at >= :window_start" in statements[0]
    assert "o.decision_reason" in statements[0]
    assert "trading.mt5_order_context AS context" in statements[0]
    assert "order_row.decision_reason" in statements[1]
    assert "order_row.decision_reason" in statements[2]
    assert "journal_event.event_timestamp < :window_end" in statements[1]
    assert "journal_event.reconciled_at < :window_end" in statements[2]


def test_load_trade_journal_rejects_naive_or_empty_windows() -> None:
    persistence = _persistence(_Engine())
    start = datetime(2026, 11, 4, tzinfo=UTC)

    with pytest.raises(ValueError, match="timezone-aware"):
        persistence.load_trade_journal(datetime(2026, 11, 4), start)
    with pytest.raises(ValueError, match="after"):
        persistence.load_trade_journal(start, start)


def test_historical_query_uses_closed_position_pnl_and_context() -> None:
    engine = _Engine()
    start = datetime(2026, 8, 1, tzinfo=UTC)
    end = datetime(2026, 11, 1, tzinfo=UTC)

    _persistence(engine).load_historical_executions(start, end)

    sql, params = engine.connection.calls[0]
    assert "WITH closed_positions AS" in sql
    assert "SUM(execution.realized_pnl)" in sql
    assert "trading.mt5_position_checkpoints AS checkpoint" in sql
    assert "trading.mt5_order_context AS context" in sql
    assert params == {"window_start": start, "window_end": end}


def test_build_trade_journal_report_preserves_decimal_precision() -> None:
    start = datetime(2026, 11, 4, 22, 11, tzinfo=UTC)
    end = datetime(2026, 11, 4, 23, 11, tzinfo=UTC)
    generated_at = end
    entries = [
        {
            "fill_id": "fill-1",
            "realized_pnl": Decimal("12.340000000000000001"),
            "filled_at": end,
            "strategy_id": None,
            "broker_account": "server:1",
            "fee_currency": "USD",
        },
        {
            "fill_id": "fill-2",
            "realized_pnl": Decimal("-3.25"),
            "strategy_id": "strategy-b",
            "broker_account": "server:2",
            "fee_currency": "EUR",
        },
    ]
    order_events = [{"event_id": "event-1", "reason": "filled", "strategy_id": "strategy-a"}]
    reconciliation_events = [
        {"reconciliation_id": "recon-1", "discrepancy_type": "none", "strategy_id": None}
    ]

    document, caption = build_trade_journal_report(
        entries,
        order_events=order_events,
        reconciliation_events=reconciliation_events,
        window_start=start,
        window_end=end,
        generated_at=generated_at,
    )

    report = json.loads(document)
    assert report["record_count"] == 4
    assert report["execution_count"] == 2
    assert report["order_event_count"] == 1
    assert report["reconciliation_event_count"] == 1
    assert report["unattributed_record_count"] == 2
    assert report["executions"][0]["realized_pnl"] == "12.340000000000000001"
    assert report["executions"][0]["strategy_id"] is None
    assert report["order_events"][0]["reason"] == "filled"
    assert report["realized_pnl_totals"] == [
        {
            "broker_account": "server:1",
            "currency": "USD",
            "net_realized_pnl": "12.340000000000000001",
        },
        {"broker_account": "server:2", "currency": "EUR", "net_realized_pnl": "-3.25"},
    ]
    assert "12.340000000000000001" in caption
    assert "-3.25" in caption
    assert report["window"]["start"] == start.isoformat()


def test_report_preserves_broker_exit_reason_and_labels_known_enum_values() -> None:
    now = datetime(2026, 11, 4, 23, 11, tzinfo=UTC)
    document, _ = build_trade_journal_report(
        [
            {
                "execution_kind": "MT5_EXIT",
                "broker_exit_reason": 4,
                "broker_comment": "sl",
            },
            {"execution_kind": "MT5_EXIT", "broker_exit_reason": 99},
        ],
        order_events=[],
        reconciliation_events=[],
        window_start=now - timedelta(days=1),
        window_end=now,
        generated_at=now,
    )

    executions = json.loads(document)["executions"]
    assert executions[0]["broker_exit_reason_label"] == "STOP_LOSS"
    assert executions[0]["broker_comment"] == "sl"
    assert executions[1]["broker_exit_reason_label"] == "UNKNOWN"


def test_report_summarizes_only_sufficiently_sampled_loss_patterns() -> None:
    start = datetime(2026, 8, 1, tzinfo=UTC)
    end = datetime(2026, 11, 1, tzinfo=UTC)
    losses = [
        {
            "strategy_id": "mean-reversion-v1",
            "symbol": "EURUSD",
            "side": "SELL",
            "broker_account": "demo:1",
            "fee_currency": "USD",
            "realized_pnl": Decimal("-2.00") if index < 15 else Decimal("1.00"),
        }
        for index in range(20)
    ]

    document, _ = build_trade_journal_report(
        [],
        order_events=[],
        reconciliation_events=[],
        historical_executions=losses,
        window_start=start,
        window_end=end,
        generated_at=end,
    )

    report = json.loads(document)
    assert report["historical_analysis_days"] == 90
    assert report["historical_patterns"] == [
        {
            "strategy_id": "mean-reversion-v1",
            "symbol": "EURUSD",
            "side": "SELL",
            "broker_account": "demo:1",
            "currency": "USD",
            "sample_count": 20,
            "winning_trades": 5,
            "losing_trades": 15,
            "net_realized_pnl": "-25.00",
            "recommendation": (
                "Review this strategy/symbol/side cohort; 15 of 20 trades lost "
                "and net realized P&L was -25.00 USD."
            ),
        }
    ]


def test_pattern_sample_below_recommendation_threshold_is_review_only() -> None:
    outcomes = [
        {
            "strategy_id": "breakout-v1",
            "symbol": "XAUUSD",
            "side": "BUY",
            "realized_pnl": Decimal("-1"),
        }
        for _ in range(5)
    ]

    pattern = historical_pattern_insights(outcomes)[0]

    assert pattern["sample_count"] == 5
    assert pattern["recommendation"] is None


def test_report_window_reuses_pending_interval_after_failure(tmp_path: Path) -> None:
    state_file = tmp_path / "state.json"
    first_end = datetime(2026, 11, 4, 23, 11, tzinfo=UTC)
    first_window = prepare_report_window(state_file, first_end)

    retry_window = prepare_report_window(state_file, first_end + timedelta(days=1))

    assert retry_window == first_window


def test_successful_report_advances_next_window_without_gaps(tmp_path: Path) -> None:
    state_file = tmp_path / "state.json"
    first_end = datetime(2026, 11, 4, 23, 11, tzinfo=UTC)
    first_start, _ = prepare_report_window(state_file, first_end)
    mark_report_sent(state_file, first_start, first_end)

    next_end = first_end + timedelta(days=2)
    next_start, actual_end = prepare_report_window(state_file, next_end)

    assert next_start == first_end
    assert actual_end == next_end
    assert (actual_end - next_start) == timedelta(days=2)


class _Response:
    def __init__(
        self,
        status: int = 200,
        headers: dict[str, str] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        self.status = status
        self.headers = headers or {}
        self.payload = payload or {"ok": True, "result": {"message_id": 7}}

    async def __aenter__(self) -> _Response:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def json(self) -> dict[str, Any]:
        return self.payload


class _Session:
    closed = False

    def __init__(self, responses: list[_Response] | None = None) -> None:
        self.url = ""
        self.data: Any = None
        self.responses = responses or [_Response()]
        self.post_count = 0

    def post(self, url: str, *, data: Any, timeout: Any) -> _Response:
        self.url = url
        self.data = data
        self.post_count += 1
        return self.responses.pop(0)


def test_send_document_uses_telegram_send_document_endpoint() -> None:
    transport = LiveTelegramTransport("token")
    session = _Session()
    transport._session = session  # type: ignore[assignment]

    result = asyncio.run(
        transport.send_document(
            chat_id="-1001",
            document=b'{"record_count":0}',
            filename="journal.json",
            caption="Daily journal",
        )
    )

    assert result["ok"] is True
    assert session.url.endswith("/sendDocument")
    assert session.data is not None


def test_send_document_obeys_rate_limit_wait_from_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = LiveTelegramTransport("token")
    session = _Session(
        [
            _Response(429, payload={"parameters": {"retry_after": 0}}),
            _Response(),
        ]
    )
    transport._session = session  # type: ignore[assignment]
    sleep = AsyncMock()
    monkeypatch.setattr("quantara.control.live_transport.asyncio.sleep", sleep)

    asyncio.run(
        transport.send_document(
            chat_id="-1001",
            document=b"{}",
            filename="journal.json",
            caption="Daily journal",
        )
    )

    assert session.post_count == 2
    sleep.assert_awaited_once_with(0.0)


def test_classify_trade_outcome_profit_and_loss_attribution() -> None:
    from quantara.trading.journal_report import classify_trade_outcome

    # 1. Profitable ARLF trade
    profit_entry = {
        "strategy_id": "prometheus_asian_range_limit_fade_xauusd",
        "symbol": "XAUUSD",
        "side": "SHORT",
        "broker_exit_reason": 5,  # TAKE_PROFIT
        "realized_pnl": Decimal("3.50"),
        "fee": Decimal("-0.10"),
        "filled_at": "2026-11-05T03:30:00Z",
    }
    attrs = classify_trade_outcome(profit_entry)
    assert attrs["why_closed"] == "TAKE_PROFIT (recorded exit code)"
    assert "exit=TAKE_PROFIT" in attrs["technical_reason"]
    assert "UTC hour 03:00" in attrs["fundamental_context"]
    assert "measured fees=" in attrs["spread_drag"].lower()

    # 2. Losing ARLF trade (must NOT guess "Hypothesis breakdown")
    loss_entry = {
        "strategy_id": "arlf_xauusd_long",
        "symbol": "XAUUSD",
        "side": "LONG",
        "broker_exit_reason": 4,  # STOP_LOSS
        "realized_pnl": Decimal("-2.10"),
        "fee": Decimal("-0.10"),
        "filled_at": "2026-11-05T14:15:00Z",
    }
    loss_attrs = classify_trade_outcome(loss_entry)
    assert loss_attrs["why_closed"] == "STOP_LOSS (recorded exit code)"
    assert "Hypothesis breakdown" not in loss_attrs["technical_reason"]
    assert "exit=STOP_LOSS" in loss_attrs["technical_reason"]
    assert "UTC hour 14:00" in loss_attrs["fundamental_context"]


def test_format_journal_telegram_message() -> None:
    from quantara.trading.journal_report import format_journal_telegram_message

    executions = [
        {
            "strategy_id": "arlf_xauusd_long",
            "symbol": "XAUUSD",
            "side": "LONG",
            "broker_exit_reason": 4,
            "realized_pnl": Decimal("-1.50"),
            "broker_account": "50123456",
            "fee_currency": "USD",
        }
    ]
    totals = [{"broker_account": "50123456", "currency": "USD", "net_realized_pnl": "-1.50"}]
    start = datetime(2026, 11, 4, 17, 41, tzinfo=UTC)
    end = datetime(2026, 11, 5, 17, 41, tzinfo=UTC)

    msg = format_journal_telegram_message(
        executions, window_start=start, window_end=end, realized_totals=totals
    )
    assert "QUANTARA 24H TRADE JOURNAL REPORT" in msg
    assert "XAUUSD" in msg
    assert "Why Executed" in msg
    assert "Technical Reason" in msg
    assert "Fundamental Context" in msg
    assert "50123456" not in msg
    assert "***3456" in msg
