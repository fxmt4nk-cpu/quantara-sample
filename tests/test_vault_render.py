"""Golden and property tests for pure Obsidian vault Markdown renderers."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from quantara.reporting.vault.models import (
    FunnelEventRow,
    GateResult,
    NeedsItem,
    OptionBStats,
    StrategyRecord,
    TradeRow,
)
from quantara.reporting.vault.render import (
    cell,
    compute_blocking,
    compute_status,
    fmt_money,
    frontmatter,
    render_needs_founder,
    render_readiness,
    render_strategy_index,
    render_strategy_note,
    yaml_scalar,
)


def _make_dummy_strategy(
    strategy_id: str = "london_orb_eurusd",
    live_trades: int = 7,
    pnl: Decimal = Decimal("40.71"),
    opt_b: OptionBStats | None = None,
    origin: str = "production",
) -> StrategyRecord:
    dt = datetime(2026, 11, 22, 6, 0, 0, tzinfo=UTC)
    trades = tuple(
        TradeRow(
            filled_at=dt,
            execution_kind="TRADE",
            realized_pnl=Decimal("5.81"),
            data_mode="LIVE_FEED",
        )
        for _ in range(min(live_trades, 5))
    )
    funnel = (
        FunnelEventRow(
            recorded_at=dt,
            cycle_id="cycle-12345678",
            strategy_id=strategy_id,
            theme="LONDON_SWEEP",
            instrument="EUR/USD",
            timeframe="M15",
            stage="PREFLIGHT",
            status="PASSED",
            rejection_reason=None,
        ),
    )
    return StrategyRecord(
        strategy_id=strategy_id,
        origin=origin,
        account_name="QUANTARA_PAPER_PRIMARY",
        active=True,
        enrolled_at=dt,
        live_trades=live_trades,
        replay_trades=10,
        unknown_trades=0,
        live_realized_pnl=pnl,
        last_live_trade_at=dt if live_trades > 0 else None,
        option_b=opt_b,
        recent_live_trades=trades,
        funnel=funnel,
    )


# --- 1. Helper Function Tests ---


def test_fmt_money_decimal_precision() -> None:
    """Verifies that Decimal money is strictly formatted with 2 decimal places."""
    assert fmt_money(Decimal("40.71")) == "40.71"
    assert fmt_money(Decimal("100")) == "100.00"
    assert fmt_money(Decimal("-0.033405")) == "-0.03"
    assert fmt_money(None) == "0.00"


def test_cell_escaping() -> None:
    """Pipes and newlines are safely escaped for table cells."""
    assert cell("Safe text") == "Safe text"
    assert cell("A | B | C") == r"A \| B \| C"
    assert cell("Line 1\nLine 2\r\nLine 3") == "Line 1 Line 2 Line 3"
    assert cell(None) == ""


def test_yaml_scalar_quoting() -> None:
    """Strings, quotes, unicode, numbers, and lists are formatted safely."""
    assert yaml_scalar(None) == "null"
    assert yaml_scalar(True) == "true"
    assert yaml_scalar(False) == "false"
    assert yaml_scalar(42) == "42"
    assert yaml_scalar('strat "quotes" & pipes |') == '"strat \\"quotes\\" & pipes |"'
    assert yaml_scalar(["a", "b", 123]) == '["a", "b", 123]'
    assert yaml_scalar(Decimal("100.50")) == '"100.50"'


def test_frontmatter_strict_order() -> None:
    """Frontmatter preserves the exact key order provided."""
    fields = [
        ("type", "strategy"),
        ("strategy_id", "strat_test"),
        ("active", True),
        ("live_trades", 15),
    ]
    rendered = frontmatter(fields)
    expected = (
        '---\ntype: "strategy"\nstrategy_id: "strat_test"\nactive: true\nlive_trades: 15\n---'
    )
    assert rendered == expected


# --- 2. Blocking Reason Calculation Tests ---


def test_compute_blocking_7_trades() -> None:
    """Under 30 trades reports 'needs X more live trades'."""
    rec = _make_dummy_strategy(live_trades=7)
    blocking = compute_blocking(rec)
    assert "needs 23 more live trades" in blocking


def test_compute_blocking_30_trades_failing_sharpe() -> None:
    """30 trades with Sharpe CI lower bound below 1.30 flags the failure."""
    stats = OptionBStats(
        n_live=30,
        sharpe_ci_lower=0.85,
        kelly=0.12,
        sqn=2.45,
        max_dd_pct=2.1,
        gates_passed=False,
    )
    rec = _make_dummy_strategy(live_trades=30, opt_b=stats)
    blocking = compute_blocking(rec)
    assert not any("needs" in b for b in blocking)
    assert any("Sharpe CI lower bound 0.85 below 1.30" in b for b in blocking)
    assert compute_status(rec) == "FAILING"


def test_compute_blocking_stats_unavailable() -> None:
    """30 trades with None option_b statistics flags unavailable."""
    rec = _make_dummy_strategy(live_trades=30, opt_b=None)
    blocking = compute_blocking(rec)
    assert "Option B statistics unavailable" in blocking
    assert compute_status(rec) == "UNAVAILABLE"


def test_compute_blocking_all_pass() -> None:
    """Eligible strategy reports zero blockers."""
    stats = OptionBStats(
        n_live=32,
        sharpe_ci_lower=1.45,
        kelly=0.08,
        sqn=2.60,
        max_dd_pct=3.2,
        gates_passed=True,
    )
    rec = _make_dummy_strategy(live_trades=32, opt_b=stats)
    blocking = compute_blocking(rec)
    assert blocking == []
    assert compute_status(rec) == "ELIGIBLE_FOR_REVIEW"


# --- 3. Note Renderer Determinism & Content Tests ---


def test_render_strategy_note_deterministic() -> None:
    """Rendering the same strategy twice yields byte-identical output."""
    dt = datetime(2026, 11, 22, 6, 0, 0, tzinfo=UTC)
    rec = _make_dummy_strategy(live_trades=7)

    out1 = render_strategy_note(rec, generated_at=dt)
    out2 = render_strategy_note(rec, generated_at=dt)
    assert out1 == out2
    assert "needs 23 more live trades" in out1
    assert "Option B Progress**: `7/30`" in out1
    assert 'type: "strategy"' in out1


def test_render_strategy_index_sorts_correctly() -> None:
    """Index groups and sorts by status, live_trades desc, then ID."""
    dt = datetime(2026, 11, 22, 6, 0, 0, tzinfo=UTC)
    s1 = _make_dummy_strategy("strat_b", live_trades=5)
    s2 = _make_dummy_strategy("strat_a", live_trades=20)
    s3_eligible = _make_dummy_strategy(
        "strat_c",
        live_trades=35,
        opt_b=OptionBStats(35, 1.5, 0.1, 2.5, 2.0, True),
    )

    out = render_strategy_index([s1, s2, s3_eligible], generated_at=dt)
    # Strat C (ELIGIBLE) must appear before Strat A and Strat B
    pos_c = out.find("strat_c")
    pos_a = out.find("strat_a")
    pos_b = out.find("strat_b")
    assert pos_c < pos_a < pos_b


def test_render_readiness_and_needs_founder() -> None:
    """Verifies readiness gates and needs founder notes."""
    dt = datetime(2026, 11, 22, 6, 0, 0, tzinfo=UTC)
    gates = [
        GateResult("GATE-01", True, "Feed Health", "LIVE_FEED operational"),
        GateResult("GATE-02", False, "Option B Graduation", "0 candidate strategies passed"),
    ]
    readiness_md = render_readiness(gates, generated_at=dt)
    assert "GATE-01" in readiness_md
    assert "PASS" in readiness_md
    assert "FAIL" in readiness_md

    items = [
        NeedsItem(
            title="Stale Daemon Restart Required",
            detail="hermes-orchestrator is running on older commit",
            source="check_daemon_health",
        )
    ]
    needs_md = render_needs_founder(items, generated_at=dt)
    assert "Stale Daemon Restart Required" in needs_md
    assert "Source**: `check_daemon_health`" in needs_md
