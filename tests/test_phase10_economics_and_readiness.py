"""Unit and integration tests for Phase 10: Economics, Weekly Reporting, and Money Readiness.

Enforces:
1. CostLedger exact Decimal accounting (ADR-12) and unit economics calculations.
2. Weekly report data compilation, markdown formatting, and Discord embed generation.
3. Money readiness checklist automated evaluation and fail-closed security gates.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from quantara.analytics.cost_ledger import (
    CostCategory,
    CostLedger,
    InfrastructureCostConfig,
)
from quantara.trading.cutover import LIVE_FEED_CUTOVER_TIMESTAMP
from scripts.evaluate_money_readiness import (
    check_gate_1_market_data_feed,
    check_gate_2_option_b_graduation,
    check_gate_3_prop_simulation,
    check_gate_4_daemon_freshness,
    check_gate_6_sol_ban,
    check_gate_7_architectural_invariants,
    evaluate_all_gates,
)
from scripts.generate_weekly_report import (
    build_discord_embed,
    format_markdown_report,
)


def test_cost_ledger_exact_decimal_accounting_and_unit_economics() -> None:
    infra = InfrastructureCostConfig(
        research_node_vps_monthly_usd=Decimal("60.00"),
        gateway_node_vps_monthly_usd=Decimal("30.00"),
        data_feeds_monthly_usd=Decimal("150.00"),
        days_per_month=Decimal("30.0"),
    )
    ledger = CostLedger(infra_config=infra)

    # 1. Daily Infrastructure Amortization
    items = ledger.amortize_daily_infrastructure(days=Decimal("2.0"))
    assert len(items) == 1
    # Total monthly = $240. Daily = $8.00. 2 days = $16.00
    assert items[0].amount_usd == Decimal("16.00")
    assert items[0].category == CostCategory.INFRASTRUCTURE

    # 2. LLM Usage Recording
    llm_item = ledger.record_llm_usage(
        prompt_tokens=100_000,
        completion_tokens=50_000,
        model="hermes-agent",
        strategy_id="strat_gold_momentum",
    )
    # hermes-agent: $0.50/M prompt, $1.50/M completion
    # 0.1 * 0.50 = 0.05. 0.05 * 1.50 = 0.075. Total = $0.125
    assert llm_item.amount_usd == Decimal("0.125000000000")
    assert llm_item.category == CostCategory.LLM_INFERENCE

    # 3. Strategy Unit Economics
    strat_econ = ledger.calculate_strategy_unit_economics(
        strategy_id="strat_gold_momentum",
        paper_realized_pnl=Decimal("15.50"),
    )
    assert strat_econ["total_allocated_cost_usd"] == Decimal("0.125000000000")
    assert strat_econ["net_economic_yield_usd"] == Decimal("15.375000000000")
    assert strat_econ["is_net_positive"] is True

    # 4. Factory Macro Economic Summary
    macro_summary = ledger.calculate_factory_economic_summary(
        total_hypotheses_evaluated=10,
        total_oos_validated=2,
    )
    # Total burn = $16.00 + $0.125 = $16.125
    assert macro_summary["total_platform_burn_usd"] == Decimal("16.125000000000")
    assert macro_summary["total_hypotheses_evaluated"] == 10
    assert macro_summary["total_oos_validated"] == 2
    # Cost per hypothesis = 16.125 / 10 = 1.6125
    assert macro_summary["cost_per_hypothesis_usd"] == Decimal("1.612500000000")
    # Cost per validated = 16.125 / 2 = 8.0625
    assert macro_summary["cost_per_validated_strategy_usd"] == Decimal("8.062500000000")


def test_cost_ledger_rejects_negative_expenditures() -> None:
    ledger = CostLedger()
    with pytest.raises(ValueError, match="cannot be negative"):
        ledger.record_cost(
            category=CostCategory.OTHER,
            amount_usd=Decimal("-10.00"),
            description="Invalid credit",
        )


def test_weekly_report_formatting_and_discord_payload() -> None:
    sample_data = {
        "timestamp": datetime.now(UTC).isoformat(),
        "report_period": "2026-11-14 to 2026-11-21",
        "fleet_by_origin": {"production": 12, "test": 3, "dogfood": 2},
        "active_paper_strategies": 17,
        "funnel_summary": {
            "total_cycles_7d": 40,
            "hypotheses_generated": 40,
            "oos_validated": 3,
            "graduated": 0,
            "top_rejections": [{"reason": "WFO_DECAY", "count": 25}],
        },
        "nearing_graduation": [
            {"strategy_id": "strat_alpha_01", "completed_trades": 22, "net_pnl": 120.50, "status": "SOAKING_NEAR_GATE"},
        ],
        "quarantined_strategies": [],
        "feed_status": {
            "data_mode": "HISTORICAL_REPLAY",
            "is_healthy": False,
            "staleness_seconds": 3600.0,
            "symbols_evaluated": 5,
        },
        "economics": {
            "total_platform_burn_usd": Decimal("52.27"),
            "cost_per_hypothesis_usd": Decimal("1.30675"),
            "cost_per_validated_strategy_usd": Decimal("17.42333"),
        },
    }

    # Markdown format check
    md = format_markdown_report(sample_data)
    assert "# Quantara Institutional Weekly Fleet & Alpha Lab Report" in md
    assert "**Production** | 12 | Active Forward Soak" in md
    assert "WFO_DECAY" in md
    assert "strat_alpha_01" in md
    assert "SOL ban verified: ZERO occurrences" in md

    # Discord embed check
    embed = build_discord_embed(sample_data)
    assert embed["title"] == "📊 Quantara Weekly Alpha Lab Report"
    assert len(embed["fields"]) == 4
    assert embed["fields"][0]["name"] == "Fleet by Origin"
    assert "Prod: `12`" in embed["fields"][0]["value"]


def test_money_readiness_gates_evaluation_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Gate 1 fails closed on HISTORICAL_REPLAY
    monkeypatch.setenv("QUANTARA_DATA_MODE", "HISTORICAL_REPLAY")
    g1_replay = check_gate_1_market_data_feed()
    assert g1_replay.gate_id == "GATE-01"
    assert g1_replay.passed is False
    assert "Capital deployment requires LIVE_FEED" in g1_replay.details

    # 2. Gate 1 passes on LIVE_FEED when bridge is available
    from unittest.mock import MagicMock

    monkeypatch.setenv("QUANTARA_DATA_MODE", "LIVE_FEED")
    with monkeypatch.context() as mp:
        mock_src = MagicMock()
        mock_src.fetch_latest_quote.return_value = None
        mp.setattr(
            "quantara.market_data.paper_feed.create_paper_quote_source",
            lambda *args, **kwargs: mock_src,
        )
        g1_live = check_gate_1_market_data_feed()
    assert g1_live.gate_id == "GATE-01"
    assert g1_live.passed is True

    # 2. Gate 3 Prop simulation passes
    g3 = check_gate_3_prop_simulation()
    assert g3.gate_id == "GATE-03"
    assert g3.passed is True

    # 3. Gate 4 Daemon freshness passes
    g4 = check_gate_4_daemon_freshness()
    assert g4.gate_id == "GATE-04"
    assert g4.passed is True

    # 4. Gate 6 SOL ban check passes
    g6 = check_gate_6_sol_ban()
    assert g6.gate_id == "GATE-06"
    assert g6.passed is True

    # 5. Gate 7 Architectural boundaries passes
    g7 = check_gate_7_architectural_invariants()
    assert g7.gate_id == "GATE-07"
    assert g7.passed is True

    # Overall evaluation fails closed if any gate fails
    all_gates = evaluate_all_gates()
    assert len(all_gates) == 7
    # Since Gate 1 (live feed) and Gate 2 (30 trades) are not met in dev/test, overall fails closed
    assert any(g.passed is False for g in all_gates)


def test_gate_2_option_b_graduation_comprehensive_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Gate 2 Option B graduation logic strictly enforces all institutional invariants."""
    from unittest.mock import MagicMock

    # 1. Test fail-closed on zero rows
    mock_engine = MagicMock()
    mock_conn = MagicMock()
    mock_engine.connect.return_value.__enter__.return_value = mock_conn
    mock_conn.execute.return_value.fetchall.return_value = []

    monkeypatch.setattr("sqlalchemy.create_engine", lambda *a, **kw: mock_engine)
    g2_empty = check_gate_2_option_b_graduation("sqlite:///:memory:")
    assert g2_empty.passed is False
    assert "Zero completed trade executions" in g2_empty.details

    # 2. Test fail-closed on < 30 trades (N = 15)
    now_utc = datetime.now(UTC)
    mock_conn.execute.return_value.fetchall.return_value = [
        ("london_orb_eurusd", Decimal("50.0"), "live_state_1", "production", None, now_utc, "LIVE_FEED", now_utc, now_utc)
        for _ in range(15)
    ]
    g2_under_30 = check_gate_2_option_b_graduation("sqlite:///:memory:")
    assert g2_under_30.passed is False
    assert "Option B standards not yet satisfied" in g2_under_30.details
    assert "15/30 trades" in g2_under_30.details

    # 3. Test rejection of non-production origins (strat_*, test_*, dogfood_*)
    mock_conn.execute.return_value.fetchall.return_value = [
        ("strat_idemp", Decimal("100.0"), "live_state_1", None, None, now_utc + timedelta(days=i), "LIVE_FEED", now_utc, now_utc)
        for i in range(40)
    ]
    g2_test_origin = check_gate_2_option_b_graduation("sqlite:///:memory:")
    assert g2_test_origin.passed is False
    assert "Option B standards not yet satisfied" in g2_test_origin.details
    assert "Option B requires strictly 'production'" in g2_test_origin.details

    # 4. Test rejection of replay trades
    mock_conn.execute.return_value.fetchall.return_value = [
        ("london_orb_eurusd", Decimal("100.0"), "replay_state_1", "production", None, now_utc, "HISTORICAL_REPLAY", now_utc, now_utc)
        for _ in range(40)
    ]
    g2_replay = check_gate_2_option_b_graduation("sqlite:///:memory:")
    assert g2_replay.passed is False
    assert "Zero live-feed soak trades accumulated since cutover" in g2_replay.details

    # 5. Test passing when a production strategy satisfies all Option B requirements
    # 40 trades across 14 days with realistic distribution
    daily_pnls_pattern = [
        (125, 110, -50), (140, 95, -45), (115, 130, -60), (105, 120, -40),
        (135, 100, -55), (150, 110, -50), (120, 125, -65), (130, 105, -45),
        (145, 115, -50), (110, 120, -40), (125, 130, -60), (135, 105, -55),
        (140, 110), (130, 120)
    ]
    all_trades = []
    base_ts = LIVE_FEED_CUTOVER_TIMESTAMP + timedelta(hours=1)
    for day, day_pnls in enumerate(daily_pnls_pattern):
        for h, p in enumerate(day_pnls):
            t_time = base_ts + timedelta(days=day, hours=h)
            all_trades.append(
                ("london_orb_eurusd", Decimal(str(p)), "live_state_1", "production", None, t_time, "LIVE_FEED", t_time, t_time)
            )

    mock_conn.execute.return_value.fetchall.return_value = all_trades
    g2_pass = check_gate_2_option_b_graduation("sqlite:///:memory:")
    assert g2_pass.passed is True
    assert "passed Option B Institutional Gate" in g2_pass.details
    assert "london_orb_eurusd" in g2_pass.details

