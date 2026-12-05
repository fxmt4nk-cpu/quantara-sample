"""Trustworthy Option B Institutional Forward Soak Statistics (ADR-35 / Gate 2).

Enforces:
1. Daily returns annualization (daily PnL / nominal capital * sqrt(252)), replacing per-trade annualization.
2. Standard error via Lo (2002) / Mertens (2002) accounting for skewness, kurtosis, and autocorrelation.
3. Bootstrap 95% Confidence Interval (1,000 resamples of daily returns).
4. Dual-gated on conservative lower bound: min(Lo_CI_lower, Bootstrap_CI_lower) >= 1.30.
5. Degenerate guards (fail closed, display "N/A - degenerate"):
   - Zero variance (std <= 1e-6)
   - All trades winning with near-identical PnL (e.g. 6 equal wins)
   - Distinct trading days < 10
   - Total live soak trades < 30
   - Any single trade contributing > 50% of total net PnL
6. Van Tharp SQN: capped at N=100 in sqrt(min(N, 100)) term, threshold >= 2.00.
7. Kelly fraction: realized win rate and payoff ratio; if 0 wins or 0 losses, return N/A and fail closed.
8. Realized Max Drawdown: computed on cumulative realized equity curve, threshold <= 4.0%.
9. Report wording: "insufficient evidence (N/30 trades, D/10 trading days)" for N < 30.
10. Strict data integrity: zero replay or unknown trades count toward graduation.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

import numpy as np

from quantara.trading.cutover import LIVE_FEED_CUTOVER_TIMESTAMP


@dataclass(frozen=True)
class OptionBTradeRecord:
    """Individual trade execution record for Option B soak evaluation."""

    strategy_id: str
    realized_pnl: Decimal
    filled_at: datetime
    data_mode: str = "LIVE_FEED"
    market_state_id: str = ""
    origin: str = "production"
    decision_bar_close_at: datetime | None = None
    broker_tick_at: datetime | None = None
    timeframe_seconds: int = 900  # Default 15m
    net_pnl: Decimal | None = None
    evidence_grade: str = "A"

    @property
    def effective_pnl(self) -> Decimal:
        """Net P&L after all fees and slippage, falling back to realized_pnl."""
        return self.net_pnl if self.net_pnl is not None else self.realized_pnl

    @property
    def is_live_feed(self) -> bool:
        """Strict check that trade was executed under LIVE_FEED after cutover."""
        if self.data_mode != "LIVE_FEED":
            return False
        if self.market_state_id.startswith("replay_"):
            return False
        return self.filled_at >= LIVE_FEED_CUTOVER_TIMESTAMP

    @property
    def is_fresh(self) -> bool:
        """Check if trade was executed on a fresh (non-stale) closed bar."""
        if self.decision_bar_close_at is None or self.broker_tick_at is None:
            return True
        diff = (self.broker_tick_at - self.decision_bar_close_at).total_seconds()
        # Stale if bar close is older than 2x timeframe relative to broker tick
        return diff <= (2 * self.timeframe_seconds)


@dataclass(frozen=True)
class OptionBMetricsResult:
    """Rigorous statistical evaluation result for Option B graduation."""

    strategy_id: str
    passed: bool
    status: str
    rejection_reason: str | None
    total_trades_seen: int
    live_trades_count: int
    replay_trades_excluded: int
    unknown_trades_excluded: int
    trading_days_count: int
    net_realized_pnl: Decimal
    win_rate: Decimal | None
    kelly_fraction: Decimal | None
    sqn: Decimal | None
    sharpe_daily_annualized: Decimal | None
    lo_sharpe_ci_lower: Decimal | None
    bootstrap_sharpe_ci_lower: Decimal | None
    conservative_sharpe_lower: Decimal | None
    max_drawdown_pct: Decimal | None
    details: str


def calculate_lo_mertens_standard_error(
    daily_returns: np.ndarray,
    annualization_factor: float = math.sqrt(252.0),
) -> float:
    """Compute standard error of Sharpe ratio under Lo (2002) and Mertens (2002).

    Accounts for non-normality (skewness, excess kurtosis) and AR(1) autocorrelation.
    """
    n = len(daily_returns)
    if n < 3:
        return float("inf")

    mean = float(np.mean(daily_returns))
    std = float(np.std(daily_returns, ddof=1))
    if std <= 1e-9:
        return float("inf")

    sr_daily = mean / std

    # Central moments
    diff = daily_returns - mean
    m3 = float(np.mean(diff ** 3))
    m4 = float(np.mean(diff ** 4))
    skew = m3 / (std ** 3)
    kurt = m4 / (std ** 4)

    # First-order autocorrelation
    if n > 3:
        denom = float(np.sum(diff ** 2))
        num = float(np.sum(diff[:-1] * diff[1:]))
        rho1 = num / denom if denom > 1e-12 else 0.0
        rho1 = max(min(rho1, 0.85), -0.85)  # Cap autocorrelation to prevent extreme variance blowout
    else:
        rho1 = 0.0

    # Mertens (2002) asymptotic variance for non-normal returns
    v_mertens = 1.0 - skew * sr_daily + ((kurt - 1.0) / 4.0) * (sr_daily ** 2)

    # Lo (2002) autocorrelation multiplier
    autocorr_mult = (1.0 + rho1) / (1.0 - rho1) if (1.0 - rho1) > 1e-6 else 1.0
    v_lo = max(0.01, v_mertens * autocorr_mult)

    se_daily = math.sqrt(v_lo / n)
    return se_daily * annualization_factor


def calculate_bootstrap_sharpe_ci_lower(
    daily_returns: np.ndarray,
    n_bootstraps: int = 1000,
    alpha: float = 0.05,
    seed: int = 42,
    annualization_factor: float = math.sqrt(252.0),
) -> float:
    """Compute bootstrap lower confidence bound for annualized Sharpe ratio."""
    n = len(daily_returns)
    if n < 5:
        return -999.0

    rng = np.random.default_rng(seed)
    bootstrap_sharpes: list[float] = []

    for _ in range(n_bootstraps):
        sample = rng.choice(daily_returns, size=n, replace=True)
        m = float(np.mean(sample))
        s = float(np.std(sample, ddof=1))
        if s > 1e-9:
            bootstrap_sharpes.append((m / s) * annualization_factor)
        else:
            bootstrap_sharpes.append(0.0)

    if not bootstrap_sharpes:
        return -999.0

    # Return the alpha percentile (e.g. 5th percentile for 95% one-sided or 2.5th for two-sided)
    # Using 2.5th percentile for 2-sided 95% CI lower bound
    return float(np.percentile(bootstrap_sharpes, 2.5))


def evaluate_option_b_strategy_trades(
    strategy_id: str,
    trades: Sequence[OptionBTradeRecord],
    nominal_equity: Decimal = Decimal("100000.00"),
) -> OptionBMetricsResult:
    """Perform rigorous, fail-closed Option B statistical evaluation on strategy trade history."""
    total_trades_seen = len(trades)

    # 1. Evidence Filtering: Classify live vs replay vs unknown vs stale
    live_trades: list[OptionBTradeRecord] = []
    replay_count = 0
    unknown_count = 0

    for t in trades:
        if t.evidence_grade != "A":
            if t.evidence_grade == "C" or t.data_mode == "HISTORICAL_REPLAY":
                replay_count += 1
            else:
                unknown_count += 1
        elif t.data_mode == "HISTORICAL_REPLAY" or t.market_state_id.startswith("replay_") or t.filled_at < LIVE_FEED_CUTOVER_TIMESTAMP:
            replay_count += 1
        elif t.data_mode == "UNKNOWN":
            unknown_count += 1
        elif t.data_mode == "LIVE_FEED":
            if not t.is_fresh:
                # Stale trade rejected from live soak
                replay_count += 1
            else:
                live_trades.append(t)
        else:
            unknown_count += 1

    n_live = len(live_trades)

    # Group live trades by calendar date (UTC)
    daily_pnls: dict[date, Decimal] = {}
    for t in live_trades:
        d = t.filled_at.astimezone(UTC).date()
        daily_pnls[d] = daily_pnls.get(d, Decimal("0.0")) + t.effective_pnl

    distinct_days = len(daily_pnls)
    net_pnl = sum((t.effective_pnl for t in live_trades), Decimal("0.0"))

    # Fail closed on sample size or distinct trading days
    if n_live < 30 or distinct_days < 10:
        details = (
            f"insufficient evidence ({n_live}/30 trades, {distinct_days}/10 trading days). "
            f"Replay excluded: {replay_count}, Unknown excluded: {unknown_count}."
        )
        return OptionBMetricsResult(
            strategy_id=strategy_id,
            passed=False,
            status="SOAKING_INSUFFICIENT_EVIDENCE",
            rejection_reason="INSUFFICIENT_EVIDENCE",
            total_trades_seen=total_trades_seen,
            live_trades_count=n_live,
            replay_trades_excluded=replay_count,
            unknown_trades_excluded=unknown_count,
            trading_days_count=distinct_days,
            net_realized_pnl=net_pnl,
            win_rate=None,
            kelly_fraction=None,
            sqn=None,
            sharpe_daily_annualized=None,
            lo_sharpe_ci_lower=None,
            bootstrap_sharpe_ci_lower=None,
            conservative_sharpe_lower=None,
            max_drawdown_pct=None,
            details=details,
        )

    # Check origin
    first_strat_origin = live_trades[0].origin if live_trades else "test"
    if first_strat_origin != "production":
        return OptionBMetricsResult(
            strategy_id=strategy_id,
            passed=False,
            status="REJECTED_ORIGIN",
            rejection_reason="NON_PRODUCTION_ORIGIN",
            total_trades_seen=total_trades_seen,
            live_trades_count=n_live,
            replay_trades_excluded=replay_count,
            unknown_trades_excluded=unknown_count,
            trading_days_count=distinct_days,
            net_realized_pnl=net_pnl,
            win_rate=None,
            kelly_fraction=None,
            sqn=None,
            sharpe_daily_annualized=None,
            lo_sharpe_ci_lower=None,
            bootstrap_sharpe_ci_lower=None,
            conservative_sharpe_lower=None,
            max_drawdown_pct=None,
            details=f"Strategy origin is '{first_strat_origin}', but Option B requires strictly 'production'.",
        )

    # Realized trade distributions
    pnls = [t.effective_pnl for t in live_trades]
    wins = [p for p in pnls if p > Decimal("0")]
    losses = [abs(p) for p in pnls if p < Decimal("0")]
    n_wins = len(wins)
    n_losses = len(losses)
    win_rate = Decimal(n_wins) / Decimal(n_live)

    # 2. Degenerate Guard: Single trade outlier > 50% of net PnL
    if net_pnl > Decimal("0"):
        max_single_trade = max(pnls)
        if max_single_trade > (Decimal("0.50") * net_pnl):
            return OptionBMetricsResult(
                strategy_id=strategy_id,
                passed=False,
                status="DEGENERATE",
                rejection_reason="OUTLIER_TRADE_DOMINANCE",
                total_trades_seen=total_trades_seen,
                live_trades_count=n_live,
                replay_trades_excluded=replay_count,
                unknown_trades_excluded=unknown_count,
                trading_days_count=distinct_days,
                net_realized_pnl=net_pnl,
                win_rate=win_rate,
                kelly_fraction=None,
                sqn=None,
                sharpe_daily_annualized=None,
                lo_sharpe_ci_lower=None,
                bootstrap_sharpe_ci_lower=None,
                conservative_sharpe_lower=None,
                max_drawdown_pct=None,
                details="N/A - degenerate: single trade contributes > 50% of total net PnL.",
            )

    # 3. Degenerate Guard: All trades winning with near-identical PnL (or zero losses)
    if n_losses == 0:
        return OptionBMetricsResult(
            strategy_id=strategy_id,
            passed=False,
            status="DEGENERATE",
            rejection_reason="ZERO_LOSSES_UNVERIFIABLE_EDGE",
            total_trades_seen=total_trades_seen,
            live_trades_count=n_live,
            replay_trades_excluded=replay_count,
            unknown_trades_excluded=unknown_count,
            trading_days_count=distinct_days,
            net_realized_pnl=net_pnl,
            win_rate=Decimal("1.0"),
            kelly_fraction=None,
            sqn=None,
            sharpe_daily_annualized=None,
            lo_sharpe_ci_lower=None,
            bootstrap_sharpe_ci_lower=None,
            conservative_sharpe_lower=None,
            max_drawdown_pct=None,
            details="N/A - degenerate: all trades winning with 0 losses; statistical edge cannot be verified without loss distribution.",
        )

    # If zero wins
    if n_wins == 0:
        return OptionBMetricsResult(
            strategy_id=strategy_id,
            passed=False,
            status="DEGENERATE",
            rejection_reason="ZERO_WINS",
            total_trades_seen=total_trades_seen,
            live_trades_count=n_live,
            replay_trades_excluded=replay_count,
            unknown_trades_excluded=unknown_count,
            trading_days_count=distinct_days,
            net_realized_pnl=net_pnl,
            win_rate=Decimal("0.0"),
            kelly_fraction=None,
            sqn=None,
            sharpe_daily_annualized=None,
            lo_sharpe_ci_lower=None,
            bootstrap_sharpe_ci_lower=None,
            conservative_sharpe_lower=None,
            max_drawdown_pct=None,
            details="N/A - degenerate: zero winning trades recorded.",
        )

    # 4. Kelly Fraction Calculation
    avg_win = sum(wins, Decimal("0.0")) / Decimal(n_wins)
    avg_loss = sum(losses, Decimal("0.0")) / Decimal(n_losses)
    payoff_ratio = avg_win / avg_loss
    q = Decimal("1.0") - win_rate
    kelly = win_rate - (q / payoff_ratio)

    # 5. Van Tharp SQN (Cap N at 100 in sqrt term)
    mean_pnl = net_pnl / Decimal(n_live)
    var_pnl = sum(((p - mean_pnl) ** 2 for p in pnls), Decimal("0.0")) / Decimal(n_live - 1)
    std_pnl = Decimal(str(math.sqrt(float(var_pnl)))) if var_pnl > Decimal("0.0") else Decimal("0.0")
    if std_pnl <= Decimal("1e-6"):
        return OptionBMetricsResult(
            strategy_id=strategy_id,
            passed=False,
            status="DEGENERATE",
            rejection_reason="ZERO_VARIANCE",
            total_trades_seen=total_trades_seen,
            live_trades_count=n_live,
            replay_trades_excluded=replay_count,
            unknown_trades_excluded=unknown_count,
            trading_days_count=distinct_days,
            net_realized_pnl=net_pnl,
            win_rate=win_rate,
            kelly_fraction=kelly,
            sqn=None,
            sharpe_daily_annualized=None,
            lo_sharpe_ci_lower=None,
            bootstrap_sharpe_ci_lower=None,
            conservative_sharpe_lower=None,
            max_drawdown_pct=None,
            details="N/A - degenerate: near-zero variance in trade PnL distribution.",
        )

    n_eff_sqn = min(n_live, 100)
    sqn = Decimal(str(math.sqrt(n_eff_sqn))) * (mean_pnl / std_pnl)

    # 6. Realized Max Drawdown on cumulative realized equity curve
    curr_equity = nominal_equity
    peak_equity = nominal_equity
    max_dd = Decimal("0.0")
    for p in pnls:
        curr_equity += p
        if curr_equity > peak_equity:
            peak_equity = curr_equity
        dd = (peak_equity - curr_equity) / peak_equity
        if dd > max_dd:
            max_dd = dd

    # 7. Annualized Sharpe Ratio from Daily Returns with Lo & Bootstrap CIs
    daily_returns_arr = np.array([float(pnl / nominal_equity) for pnl in daily_pnls.values()], dtype=np.float64)
    d_mean = float(np.mean(daily_returns_arr))
    d_std = float(np.std(daily_returns_arr, ddof=1))

    if d_std <= 1e-9:
        return OptionBMetricsResult(
            strategy_id=strategy_id,
            passed=False,
            status="DEGENERATE",
            rejection_reason="ZERO_DAILY_VARIANCE",
            total_trades_seen=total_trades_seen,
            live_trades_count=n_live,
            replay_trades_excluded=replay_count,
            unknown_trades_excluded=unknown_count,
            trading_days_count=distinct_days,
            net_realized_pnl=net_pnl,
            win_rate=win_rate,
            kelly_fraction=kelly,
            sqn=sqn,
            sharpe_daily_annualized=None,
            lo_sharpe_ci_lower=None,
            bootstrap_sharpe_ci_lower=None,
            conservative_sharpe_lower=None,
            max_drawdown_pct=max_dd,
            details="N/A - degenerate: daily return series has zero variance.",
        )

    ann_factor = math.sqrt(252.0)
    sharpe_hat = (d_mean / d_std) * ann_factor

    # Lo (2002) standard error & CI
    se_lo = calculate_lo_mertens_standard_error(daily_returns_arr, annualization_factor=ann_factor)
    lo_lower = sharpe_hat - (1.96 * se_lo)

    # Bootstrap 95% CI
    boot_lower = calculate_bootstrap_sharpe_ci_lower(daily_returns_arr, n_bootstraps=1000, annualization_factor=ann_factor)

    conservative_lower = min(lo_lower, boot_lower)

    sharpe_dec = Decimal(f"{sharpe_hat:.4f}")
    lo_lower_dec = Decimal(f"{lo_lower:.4f}")
    boot_lower_dec = Decimal(f"{boot_lower:.4f}")
    conservative_lower_dec = Decimal(f"{conservative_lower:.4f}")

    # 8. Evaluation against Option B Gate Thresholds:
    # 1. N >= 30, Days >= 10 (satisfied)
    # 2. Sharpe conservative 95% CI lower bound >= 1.30
    # 3. Kelly f* >= 0.05
    # 4. SQN >= 2.00
    # 5. Max Drawdown <= 4.0% (0.04)
    # 6. Net PnL > 0
    checks = {
        "trades_min_30": n_live >= 30,
        "days_min_10": distinct_days >= 10,
        "sharpe_ci_lower_ge_1_30": conservative_lower >= 1.30,
        "kelly_ge_0_05": kelly >= Decimal("0.05"),
        "sqn_ge_2_00": sqn >= Decimal("2.00"),
        "max_dd_le_4pct": max_dd <= Decimal("0.04"),
        "net_pnl_positive": net_pnl > Decimal("0.0"),
    }

    all_passed = all(checks.values())
    if all_passed:
        status = "ELIGIBLE_FOR_REVIEW"
        rejection_reason = None
        details = (
            f"PASSED Option B Gate: N={n_live} live trades over {distinct_days} days. "
            f"Sharpe={sharpe_dec} (Lo CI Lower={lo_lower_dec}, Boot Lower={boot_lower_dec}, Conservative={conservative_lower_dec} >= 1.30), "
            f"Kelly={kelly:.4f} >= 0.05, SQN={sqn:.2f} >= 2.00, MaxDD={max_dd*100:.2f}% <= 4.00%."
        )
    else:
        status = "FAILED_GATE"
        failed_reasons = [k for k, v in checks.items() if not v]
        rejection_reason = ", ".join(failed_reasons)
        details = (
            f"FAILED Option B Gate [{rejection_reason}]: N={n_live}/30, Days={distinct_days}/10, "
            f"Sharpe Conservative Lower={conservative_lower_dec} (Target >= 1.30), "
            f"Kelly={kelly:.4f} (Target >= 0.05), SQN={sqn:.2f} (Target >= 2.00), "
            f"MaxDD={max_dd*100:.2f}% (Target <= 4.00%), Net PnL=${net_pnl:.2f}."
        )

    return OptionBMetricsResult(
        strategy_id=strategy_id,
        passed=all_passed,
        status=status,
        rejection_reason=rejection_reason,
        total_trades_seen=total_trades_seen,
        live_trades_count=n_live,
        replay_trades_excluded=replay_count,
        unknown_trades_excluded=unknown_count,
        trading_days_count=distinct_days,
        net_realized_pnl=net_pnl,
        win_rate=win_rate,
        kelly_fraction=kelly,
        sqn=sqn,
        sharpe_daily_annualized=sharpe_dec,
        lo_sharpe_ci_lower=lo_lower_dec,
        bootstrap_sharpe_ci_lower=boot_lower_dec,
        conservative_sharpe_lower=conservative_lower_dec,
        max_drawdown_pct=max_dd,
        details=details,
    )
