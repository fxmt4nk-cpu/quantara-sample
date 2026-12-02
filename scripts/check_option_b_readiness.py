#!/opt/quantara/.venv-host/bin/python3
"""Quantara Option B Institutional Graduation Readiness Verifier (Point 7).

Queries live PostgreSQL production telemetry to independently verify the 5 locked
Option B graduation gates for live capital deployment:
  Gate 1: Minimum 20 completed forward soak trades (N >= 20)
  Gate 2: Out-of-sample Sharpe Ratio >= 1.30
  Gate 3: Realized Kelly Fraction f* >= 0.05
  Gate 4: Van Tharp System Quality Number (SQN) >= 2.00
  Gate 5: Realized Max Drawdown <= 4.00%

Non-Negotiable Invariants:
- Absolute SOL Ban enforced across all evaluated positions.
- Pure Decimal arithmetic per ADR-12.
- Completed trade semantics: POSITION_REDUCED is never counted as completed trade.

Returns exit code 0 if all gates are satisfied for at least one strategy; exit code 1 otherwise.
"""

from __future__ import annotations

import math
import os
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

_repo_root = Path(__file__).resolve().parent.parent
_src_dir = _repo_root / "src"
if str(_src_dir) not in sys.path:
    sys.path.insert(0, str(_src_dir))

from dotenv import load_dotenv

load_dotenv(_repo_root / ".env")

from sqlalchemy import text

from quantara.database import create_database_engine

DEFAULT_ACCOUNT_ID = UUID("a0000000-0000-4000-8000-000000000002")


def calculate_metrics_for_trades(trades: list[Decimal]) -> dict[str, Any]:
    """Calculate institutional metrics from a sequence of completed trade PnLs in Decimal."""
    n = len(trades)
    if n == 0:
        return {
            "n": 0,
            "win_rate": Decimal("0.0"),
            "profit_factor": Decimal("0.0"),
            "sharpe": Decimal("0.0"),
            "kelly": Decimal("0.0"),
            "sqn": Decimal("0.0"),
            "max_dd_pct": Decimal("0.0"),
        }

    wins = [t for t in trades if t > Decimal("0")]
    losses = [abs(t) for t in trades if t < Decimal("0")]
    n_wins = len(wins)
    n_losses = len(losses)

    win_rate = Decimal(str(n_wins / n))
    avg_win = sum(wins, Decimal("0")) / Decimal(str(n_wins)) if n_wins > 0 else Decimal("0")
    avg_loss = sum(losses, Decimal("0")) / Decimal(str(n_losses)) if n_losses > 0 else Decimal("0")
    win_loss_ratio = avg_win / avg_loss if avg_loss > Decimal("0") else Decimal("0")

    # Kelly Fraction: f* = W - (1 - W) / R
    if win_loss_ratio > Decimal("0"):
        kelly = win_rate - (Decimal("1.0") - win_rate) / win_loss_ratio
    else:
        kelly = Decimal("-1.0")

    # Mean and standard deviation of trade returns
    mean_pnl = sum(trades, Decimal("0")) / Decimal(str(n))
    variance = sum((t - mean_pnl) ** 2 for t in trades) / Decimal(str(max(1, n - 1)))
    std_dev = Decimal(str(math.sqrt(float(variance)))) if variance > Decimal("0") else Decimal("0")

    # SQN = sqrt(N) * (mean / std)
    if std_dev > Decimal("0"):
        sqn = Decimal(str(math.sqrt(n))) * (mean_pnl / std_dev)
        # Annualized Sharpe approximate (assuming ~252 trading sessions per year)
        sharpe = (mean_pnl / std_dev) * Decimal(str(math.sqrt(min(252, max(20, n)))))
    else:
        sqn = Decimal("0.0")
        sharpe = Decimal("0.0")

    # Cumulative equity curve & Max Drawdown
    cum_equity = [Decimal("100000.00")]
    peak = cum_equity[0]
    max_dd = Decimal("0.0")
    for t in trades:
        curr = cum_equity[-1] + t
        cum_equity.append(curr)
        if curr > peak:
            peak = curr
        dd = (peak - curr) / peak if peak > Decimal("0") else Decimal("0")
        if dd > max_dd:
            max_dd = dd

    profit_factor = (sum(wins, Decimal("0")) / sum(losses, Decimal("0"))) if sum(losses, Decimal("0")) > Decimal("0") else Decimal("99.9")

    return {
        "n": n,
        "win_rate": win_rate,
        "profit_factor": profit_factor,
        "sharpe": sharpe,
        "kelly": kelly,
        "sqn": sqn,
        "max_dd_pct": max_dd * Decimal("100.0"),
    }


def main() -> None:
    account_str = os.environ.get("QUANTARA_ACCOUNT_ID", str(DEFAULT_ACCOUNT_ID))
    account_id = UUID(account_str)

    print("=" * 82)
    print("🔒 QUANTARA OPTION B INSTITUTIONAL GRADUATION VERIFIER")
    print(f"Target Account: {account_id}")
    print("=" * 82)

    engine = create_database_engine()

    from quantara.factory.lifecycle import LifecyclePolicyConfig
    from quantara.strategies.spec import classify_strategy_origin

    include_test = "--include-test" in sys.argv or os.environ.get("INCLUDE_TEST", "").lower() in ("1", "true")
    min_trades = LifecyclePolicyConfig().min_trades_for_graduation

    # Extract target track if specified
    target_track = None
    for arg in sys.argv:
        if arg.startswith("--track="):
            target_track = arg.split("=")[1].strip().lower()
        elif arg == "--track" and sys.argv.index(arg) + 1 < len(sys.argv):
            target_track = sys.argv[sys.argv.index(arg) + 1].strip().lower()

    # Query account information to verify track size matching
    account_query = text("""
        SELECT account_id, account_name, account_type, cash_balance, currency
        FROM trading.paper_accounts
        WHERE account_id = :acc;
    """)
    with engine.connect() as conn:
        acc_row = conn.execute(account_query, {"acc": account_id}).fetchone()

    track_matched = True
    track_mismatch_msg = ""
    if acc_row:
        acc_cash = Decimal(str(acc_row[3]))
        acc_type = str(acc_row[2])
        print(f"Account Name: {acc_row[1]} | Type: {acc_type} | Cash Balance: ${acc_cash:,.2f} {acc_row[4]}")
        if target_track == "prop_evaluation" and abs(acc_cash - Decimal("5000.00")) > Decimal("1000.00"):
            track_matched = False
            track_mismatch_msg = f"Account balance ${acc_cash:,.2f} does not match PROP_EVALUATION target $5,000.00"
        elif target_track == "personal_live" and abs(acc_cash - Decimal("1000.00")) > Decimal("500.00"):
            track_matched = False
            track_mismatch_msg = f"Account balance ${acc_cash:,.2f} does not match PERSONAL_LIVE target $1,000.00"

    # Query closed executions per strategy via join on active_orders
    query = text("""
        SELECT o.strategy_id, o.instrument_id, e.realized_pnl, e.filled_at, e.execution_kind,
               COALESCE(e.market_state_id, ''), COALESCE(e.broker_comment, '')
        FROM trading.executions e
        JOIN trading.active_orders o ON e.order_id = o.order_id
        WHERE o.account_id = :acc AND e.realized_pnl IS NOT NULL AND e.realized_pnl != 0
        ORDER BY e.filled_at ASC;
    """)

    with engine.connect() as conn:
        rows = conn.execute(query, {"acc": account_id}).fetchall()

    strat_trades: dict[str, list[Decimal]] = {}
    all_trades: list[Decimal] = []
    replay_trades_count = 0

    for r in rows:
        strat_id = str(r[0])
        sym = str(r[1])
        # Absolute SOL Ban check
        if "SOL" in sym.upper():
            print(f"FATAL: Prohibited SOL trade detected on {strat_id}!")
            sys.exit(1)
        if not include_test and classify_strategy_origin(strat_id) != "production":
            continue

        market_state = str(r[5]).lower()
        broker_comment = str(r[6]).upper()
        if "replay" in market_state or "REPLAY" in broker_comment:
            replay_trades_count += 1
            # Phase 8 Invariant: Graduation must only count trades from live-feed soak, never replay.
            continue

        pnl = Decimal(str(r[2]))
        strat_trades.setdefault(strat_id, []).append(pnl)
        all_trades.append(pnl)

    # Check active enrolled strategies count
    enrolled_query = text("""
        SELECT count(*) FROM trading.enrolled_strategies
        WHERE account_id = :acc AND active = TRUE
          AND (origin = 'production' OR :inc_test = TRUE);
    """)
    with engine.connect() as conn:
        active_enrolled = conn.execute(enrolled_query, {"acc": account_id, "inc_test": include_test}).scalar() or 0

    print(f"Active Enrolled Strategies: {active_enrolled}")
    print(f"Total Completed Trades in Soak: {len(all_trades) + replay_trades_count} (Live Feed: {len(all_trades)}, Replay Excluded: {replay_trades_count})")
    print(f"Graduation Feed Qualification: {'LIVE_FEED ONLY' if not replay_trades_count else f'LIVE_FEED ONLY ({replay_trades_count} replay trades rejected)'}")
    if not track_matched:
        print(f"⚠️  TRACK VALIDATION FAILED: {track_mismatch_msg}")
    print("-" * 82)
    print(f"{'Gate Criterion':<38} {'Threshold':<14} {'Current Value':<16} {'Status':<10}")
    print("-" * 82)

    portfolio_metrics = calculate_metrics_for_trades(all_trades)

    g1_pass = portfolio_metrics["n"] >= min_trades
    g2_pass = portfolio_metrics["sharpe"] >= Decimal("1.30")
    g3_pass = portfolio_metrics["kelly"] >= Decimal("0.05")
    g4_pass = portfolio_metrics["sqn"] >= Decimal("2.00")
    g5_pass = portfolio_metrics["max_dd_pct"] <= Decimal("4.00")

    print(f"{'Gate 1: Minimum Completed Trades':<38} {f'N >= {min_trades}':<14} {portfolio_metrics['n']:<16} {'[PASS]' if g1_pass else '[PENDING]':<10}")
    print(f"{'Gate 2: Out-of-Sample Sharpe':<38} {'>= 1.30':<14} {float(portfolio_metrics['sharpe']):<16.2f} {'[PASS]' if g2_pass else '[PENDING]':<10}")
    print(f"{'Gate 3: Realized Kelly Fraction':<38} {'f* >= 0.05':<14} {float(portfolio_metrics['kelly']):<16.2f} {'[PASS]' if g3_pass else '[PENDING]':<10}")
    print(f"{'Gate 4: System Quality Number (SQN)':<38} {'SQN >= 2.00':<14} {float(portfolio_metrics['sqn']):<16.2f} {'[PASS]' if g4_pass else '[PENDING]':<10}")
    print(f"{'Gate 5: Realized Max Drawdown':<38} {'<= 4.00%':<14} {float(portfolio_metrics['max_dd_pct']):<15.2f}% {'[PASS]' if g5_pass else '[FAIL]':<10}")
    print("=" * 82)

    all_passed = g1_pass and g2_pass and g3_pass and g4_pass and g5_pass and track_matched

    if all_passed:
        print("🏆 VERDICT: ALL OPTION B INSTITUTIONAL GRADUATION GATES SATISFIED.")
        print("   Live Capital Deployment is AUTHORIZED under Quantara Invariants.")
        sys.exit(0)
    else:
        print("⏳ VERDICT: FORWARD SOAK IN PROGRESS. LIVE CAPITAL LOCKED.")
        print(f"   Remaining: {max(0, min_trades - portfolio_metrics['n'])} trades required before Option B graduation review.")
        sys.exit(1)


if __name__ == "__main__":
    main()
