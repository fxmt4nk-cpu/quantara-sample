"""Statistical robustness, Deflated Sharpe Ratio (DSR), and CSCV/PBO (Phase 5, ADR-13).

Mathematical implementation following Bailey & López de Prado (2014):
1. Deflated Sharpe Ratio (DSR): corrects for selection bias under multiple testing,
   non-normality (skewness and kurtosis), and sample length.
2. Combinatorially Symmetric Cross-Validation (CSCV) and Probability of Backtest
   Overfitting (PBO): calculates probability that chosen in-sample candidate
   underperforms out-of-sample.
"""

from __future__ import annotations

import itertools
import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

__all__ = [
    "CSCVResult",
    "DSRResult",
    "SQNResult",
    "aggregate_daily_period_returns",
    "calculate_cscv_pbo",
    "calculate_deflated_sharpe",
    "calculate_dsr",
    "calculate_moments",
    "calculate_pooled_oos_bootstrap_ci",
    "calculate_sharpe_confidence_lower",
    "calculate_sqn",
    "classify_sqn_rating",
    "evaluate_cross_instrument_gate",
]

_EULER_MASCHERONI = 0.57721566490153286060


@dataclass(frozen=True, slots=True)
class DSRResult:
    """Deflated Sharpe Ratio calculation result."""

    observed_sharpe: Decimal
    effective_trials: int
    sample_size: int
    skewness: Decimal
    kurtosis: Decimal
    expected_max_sharpe: Decimal
    dsr_value: Decimal  # In [0, 1]
    passes_dsr: bool  # True if dsr_value >= 0.95 (p <= 0.05)


@dataclass(frozen=True, slots=True)
class CSCVResult:
    """Combinatorially Symmetric Cross-Validation / PBO result."""

    num_splits: int
    num_candidates: int
    num_folds: int
    pbo: Decimal  # Probability of backtest overfitting in [0, 1]
    degradation_rate: Decimal  # Mean out-of-sample rank percentile of IS winners
    passes_pbo: bool  # True if pbo <= 0.30


def calculate_moments(returns: Sequence[Decimal]) -> tuple[Decimal, Decimal, Decimal]:
    """Calculate sample variance, skewness, and kurtosis from returns."""
    n = len(returns)
    if n < 4:
        return Decimal("0"), Decimal("0"), Decimal("3")  # Normal defaults

    vals = [float(r) for r in returns]
    mean = math.fsum(vals) / n

    m2 = math.fsum((x - mean) ** 2 for x in vals) / n
    m3 = math.fsum((x - mean) ** 3 for x in vals) / n
    m4 = math.fsum((x - mean) ** 4 for x in vals) / n

    if m2 <= 1e-15:
        return Decimal("0"), Decimal("0"), Decimal("3")

    std = math.sqrt(m2)
    skew = m3 / (std**3)
    kurt = m4 / (m2**2)  # Raw kurtosis (normal distribution = 3.0)

    return Decimal(str(round(m2, 8))), Decimal(str(round(skew, 6))), Decimal(str(round(kurt, 6)))


def _normal_cdf(x: float) -> float:
    """Standard normal cumulative distribution function."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def calculate_dsr(
    observed_sharpe: Decimal,
    effective_trials: int,
    sample_size: int,
    skewness: Decimal = Decimal("0"),
    kurtosis: Decimal = Decimal("3"),
) -> DSRResult:
    """Calculate Deflated Sharpe Ratio (Bailey & López de Prado, 2014).

    Corrects observed Sharpe ratio for multiple testing degrees of freedom (N_eff),
    sample size T, skewness gamma_3, and kurtosis gamma_4.
    """
    sr = float(observed_sharpe)
    n_eff = max(1, effective_trials)
    t = max(2, sample_size)
    skew = float(skewness)
    kurt = float(kurtosis)

    if n_eff <= 1:
        e_max_sr = 0.0
    else:
        log_n = math.log(n_eff)
        # Expected max Sharpe under null of zero true Sharpe
        e_max_sr = math.sqrt(2.0 * log_n) + (_EULER_MASCHERONI / math.sqrt(2.0 * log_n))

    # Variance of Sharpe ratio estimator under non-normality:
    # Var(SR) = (1 - skew*SR + ((kurt - 1) / 4) * SR^2) / (T - 1)
    denom_var = 1.0 - (skew * sr) + (((kurt - 1.0) / 4.0) * (sr**2))
    if denom_var <= 0.0:
        denom_var = 1.0

    std_error = math.sqrt(denom_var / (t - 1.0))
    z_stat = 0.0 if std_error <= 0.0 else (sr - e_max_sr) / std_error

    dsr = _normal_cdf(z_stat)
    dsr_dec = Decimal(str(round(dsr, 6)))
    passes = dsr_dec >= Decimal("0.95")

    return DSRResult(
        observed_sharpe=observed_sharpe,
        effective_trials=n_eff,
        sample_size=t,
        skewness=skewness,
        kurtosis=kurtosis,
        expected_max_sharpe=Decimal(str(round(e_max_sr, 6))),
        dsr_value=dsr_dec,
        passes_dsr=passes,
    )


def calculate_deflated_sharpe(
    observed_sharpe: Decimal,
    effective_trials: int,
    sample_size: int,
    skewness: Decimal = Decimal("0"),
    kurtosis: Decimal = Decimal("3"),
) -> Decimal:
    """Calculate Deflated Sharpe Ratio (Bailey & López de Prado, 2014): SR - E[max_N].

    Accounts for multiplicity (N_eff) from the hypothesis/parameter ledger.
    Returns positive value when observed Sharpe exceeds expected maximum Sharpe from N trials.
    """
    sr = float(observed_sharpe)
    n_eff = max(1, effective_trials)
    t = max(2, sample_size)
    skew = float(skewness)
    kurt = float(kurtosis)

    if n_eff <= 1:
        return observed_sharpe

    log_n = math.log(n_eff)
    z_n = math.sqrt(2.0 * log_n) + (_EULER_MASCHERONI / math.sqrt(2.0 * log_n))

    denom_var = 1.0 - (skew * sr) + (((kurt - 1.0) / 4.0) * (sr**2))
    if denom_var <= 0.0:
        denom_var = 1.0
    std_error = math.sqrt(denom_var / (t - 1.0))

    e_max = std_error * z_n
    deflated = sr - e_max
    return Decimal(str(round(deflated, 4)))


def calculate_sharpe_confidence_lower(
    observed_sharpe: Decimal,
    num_trades: int,
    confidence_level: float = 0.95,
) -> Decimal:
    """Calculate lower bound of Sharpe ratio confidence interval for small-sample robustness.

    For small samples (trades < 100), SE = sqrt((1 + 0.5 * SR^2) / T).
    Lower bound = SR - z * SE.
    """
    if num_trades <= 1:
        return Decimal("0")
    sr = float(observed_sharpe)
    z = 1.645 if confidence_level == 0.95 else 1.96
    se = math.sqrt((1.0 + 0.5 * (sr**2)) / float(num_trades))
    lower = sr - z * se
    return Decimal(str(round(lower, 4)))


def calculate_cscv_pbo(
    matrix: Sequence[Sequence[Decimal | float]],
) -> CSCVResult:
    """Compute Combinatorially Symmetric Cross-Validation and PBO.

    matrix: Rows are folds (K >= 4), Columns are candidate parameters (C >= 2).
    Values are performance metrics (e.g. Sharpe ratio).
    """
    k = len(matrix)
    if k < 4:
        raise ValueError(f"CSCV requires at least 4 folds, got {k}")

    num_candidates = len(matrix[0])
    if num_candidates < 2:
        # Trivial single candidate cannot overfit
        return CSCVResult(
            num_splits=1,
            num_candidates=num_candidates,
            num_folds=k,
            pbo=Decimal("0"),
            degradation_rate=Decimal("1"),
            passes_pbo=True,
        )

    # Convert to float matrix
    grid: list[list[float]] = [[float(val) for val in row] for row in matrix]

    # Generate combination splits: K choose K//2
    half_k = k // 2
    fold_indices = list(range(k))
    all_splits = list(itertools.combinations(fold_indices, half_k))

    overfit_count = 0
    rank_percentiles: list[float] = []

    for is_indices in all_splits:
        oos_indices = [idx for idx in fold_indices if idx not in is_indices]

        # Calculate average in-sample performance for each candidate
        is_scores = [
            sum(grid[row_idx][c] for row_idx in is_indices) / len(is_indices)
            for c in range(num_candidates)
        ]

        # In-sample winning candidate
        best_c = max(range(num_candidates), key=lambda c: is_scores[c])

        # Calculate average out-of-sample performance for each candidate
        oos_scores = [
            sum(grid[row_idx][c] for row_idx in oos_indices) / len(oos_indices)
            for c in range(num_candidates)
        ]

        # Compute percentile rank of in-sample winner on out-of-sample data
        winner_oos_score = oos_scores[best_c]
        # Count how many candidates have lower OOS score
        beaten = sum(1 for s in oos_scores if s < winner_oos_score)
        rank_pct = beaten / (num_candidates - 1)
        rank_percentiles.append(rank_pct)

        # Overfit if OOS rank is in bottom half (< 0.50)
        if rank_pct < 0.50:
            overfit_count += 1

    total_splits = len(all_splits)
    pbo = Decimal(str(round(overfit_count / total_splits, 6)))
    mean_deg = (
        Decimal(str(round(sum(rank_percentiles) / len(rank_percentiles), 6)))
        if rank_percentiles
        else Decimal("0")
    )

    passes = pbo <= Decimal("0.30")

    return CSCVResult(
        num_splits=total_splits,
        num_candidates=num_candidates,
        num_folds=k,
        pbo=pbo,
        degradation_rate=mean_deg,
        passes_pbo=passes,
    )


@dataclass(frozen=True, slots=True)
class SQNResult:
    """Van Tharp System Quality Number (SQN) result."""

    sqn_value: Decimal
    total_trades: int
    mean_r: Decimal
    stdev_r: Decimal
    rating: str  # "POOR", "BELOW_AVERAGE", "AVERAGE", "GOOD", "EXCELLENT", "SUPERB", "HOLY_GRAIL"
    passes_sqn: bool  # True if sqn_value >= Decimal("2.0")


def classify_sqn_rating(sqn: Decimal) -> str:
    """Classify Van Tharp SQN score into standard institutional quality bands."""
    if sqn < Decimal("1.6"):
        return "POOR"
    if sqn < Decimal("2.0"):
        return "BELOW_AVERAGE"
    if sqn < Decimal("2.5"):
        return "AVERAGE"
    if sqn < Decimal("3.0"):
        return "GOOD"
    if sqn < Decimal("5.0"):
        return "EXCELLENT"
    if sqn < Decimal("7.0"):
        return "SUPERB"
    return "HOLY_GRAIL"


def calculate_sqn(
    trade_pnls: Sequence[Decimal | float | str],
    initial_risk: Decimal | float | str | None = None,
) -> SQNResult:
    """Calculate Van Tharp System Quality Number: SQN = sqrt(N) * mean(R) / stdev(R).

    Where R-multiple = trade_pnl / initial_risk.
    If initial_risk is None or non-positive, trade_pnls are evaluated directly.
    """
    if not trade_pnls or len(trade_pnls) < 2:
        return SQNResult(
            sqn_value=Decimal("0.00"),
            total_trades=len(trade_pnls) if trade_pnls else 0,
            mean_r=Decimal("0.00"),
            stdev_r=Decimal("0.00"),
            rating="POOR",
            passes_sqn=False,
        )

    risk_dec: Decimal | None = None
    if initial_risk is not None:
        try:
            r_cand = Decimal(str(initial_risk))
            if r_cand > Decimal("0"):
                risk_dec = r_cand
        except Exception:
            risk_dec = None

    r_multiples: list[Decimal] = []
    for p in trade_pnls:
        try:
            val = Decimal(str(p))
            if not val.is_finite():
                continue
            if risk_dec is not None and risk_dec > Decimal("0"):
                r_multiples.append(val / risk_dec)
            else:
                r_multiples.append(val)
        except Exception:
            continue

    n = len(r_multiples)
    if n < 2:
        return SQNResult(
            sqn_value=Decimal("0.00"),
            total_trades=n,
            mean_r=Decimal("0.00"),
            stdev_r=Decimal("0.00"),
            rating="POOR",
            passes_sqn=False,
        )

    mean_r = sum(r_multiples) / Decimal(str(n))
    variance = sum((r - mean_r) ** 2 for r in r_multiples) / Decimal(str(n - 1))

    if variance <= Decimal("0"):
        return SQNResult(
            sqn_value=Decimal("0.00"),
            total_trades=n,
            mean_r=mean_r.quantize(Decimal("0.0001")),
            stdev_r=Decimal("0.00"),
            rating="POOR",
            passes_sqn=False,
        )

    stdev_r = Decimal(str(math.sqrt(float(variance))))
    sqrt_n = Decimal(str(math.sqrt(float(n))))

    sqn_raw = (sqrt_n * mean_r) / stdev_r
    sqn_value = sqn_raw.quantize(Decimal("0.01"))
    rating = classify_sqn_rating(sqn_value)
    passes = sqn_value >= Decimal("2.0")

    return SQNResult(
        sqn_value=sqn_value,
        total_trades=n,
        mean_r=mean_r.quantize(Decimal("0.0001")),
        stdev_r=stdev_r.quantize(Decimal("0.0001")),
        rating=rating,
        passes_sqn=passes,
    )


def calculate_pooled_oos_bootstrap_ci(
    returns: Sequence[Decimal],
    *,
    periods_per_year: int = 252,
    block_size: int = 5,
    num_resamples: int = 500,
    seed: int = 42,
    ci_alpha: float = 0.05,
) -> tuple[Decimal, Decimal]:
    """Compute annualized pooled OOS Sharpe and deterministic moving-block bootstrap CI lower bound."""
    vals = [float(r) for r in returns]
    n = len(vals)
    if n < 2:
        return Decimal("0"), Decimal("0")

    def _sharpe(arr: list[float]) -> float:
        m = math.fsum(arr) / len(arr)
        var = math.fsum((x - m) ** 2 for x in arr) / (len(arr) - 1)
        if var <= 1e-18:
            return 0.0
        return (m / math.sqrt(var)) * math.sqrt(periods_per_year)

    observed = _sharpe(vals)
    rng = random.Random(seed)
    blk = max(1, min(block_size, n))
    boot_sharpes: list[float] = []
    for _ in range(max(50, num_resamples)):
        sample: list[float] = []
        while len(sample) < n:
            start = rng.randrange(n)
            for offset in range(blk):
                sample.append(vals[(start + offset) % n])
                if len(sample) >= n:
                    break
        boot_sharpes.append(_sharpe(sample))

    boot_sharpes.sort()
    q_alpha = min(max(float(ci_alpha), 0.001), 0.5)
    idx_lower = max(0, int(q_alpha * len(boot_sharpes)) - 1)
    ci_lower = boot_sharpes[idx_lower] if boot_sharpes else 0.0
    return (
        Decimal(str(round(observed, 6))),
        Decimal(str(round(ci_lower, 6))),
    )


def aggregate_daily_period_returns(period_returns: Mapping[int, Decimal]) -> list[Decimal]:
    """Compound bar-level period returns into ordered daily returns."""
    daily_comp: dict[str, Decimal] = {}
    for ts_ns in sorted(period_returns.keys()):
        day_key = datetime.fromtimestamp(ts_ns / 1_000_000_000, tz=UTC).strftime("%Y-%m-%d")
        prev_val = daily_comp.get(day_key, Decimal("1"))
        daily_comp[day_key] = prev_val * (Decimal("1") + period_returns[ts_ns])
    daily = [daily_comp[k] - Decimal("1") for k in sorted(daily_comp.keys())]
    if len(daily) >= 2:
        return daily
    return [period_returns[k] for k in sorted(period_returns.keys())]


def evaluate_cross_instrument_gate(
    cross_instrument_wfo: Sequence[tuple[str, Any]],
    *,
    min_cross_instruments: int,
    pooled_enabled: bool = False,
) -> tuple[bool, dict[str, Any]]:
    """Evaluate Stage-2 cross-instrument robustness (strict default vs ADR-38 pooled evidence)."""
    if len(cross_instrument_wfo) < min_cross_instruments:
        return False, {"reason": "INSUFFICIENT_PEERS", "peers": len(cross_instrument_wfo)}

    if not pooled_enabled:
        passed = all(
            bool(res.passes_walk_forward and res.mean_test_sharpe >= Decimal("0.5"))
            for _, res in cross_instrument_wfo
        )
        return passed, {"mode": "strict_conjunctive", "peers": len(cross_instrument_wfo)}

    # ADR-38 Option B (fail closed on zero-trade peers, catastrophic inverse blowup, or noisy zero-CI)
    min_trades_required = 30 * len(cross_instrument_wfo)
    total_peer_trades = sum(int(getattr(res, "total_test_trades", 0)) for _, res in cross_instrument_wfo)
    if any(int(getattr(res, "total_test_trades", 0)) <= 0 for _, res in cross_instrument_wfo):
        return False, {"mode": "pooled", "reason": "PEER_ZERO_TRADES", "total_trades": total_peer_trades}

    worst_peer_sharpe = min(
        Decimal(str(getattr(res, "mean_test_sharpe", Decimal("0"))))
        for _, res in cross_instrument_wfo
    )
    if worst_peer_sharpe < Decimal("0.0"):
        return False, {
            "mode": "pooled",
            "reason": "PEER_NEGATIVE_SHARPE",
            "worst_peer_sharpe": str(worst_peer_sharpe),
        }

    if total_peer_trades < min_trades_required:
        return False, {
            "mode": "pooled",
            "reason": "INSUFFICIENT_POOLED_PEER_TRADES",
            "total_trades": total_peer_trades,
            "min_trades": min_trades_required,
        }

    # Equal-weighted daily return stream across peers preserving chronological sequence
    daily_bucket: dict[str, list[Decimal]] = {}
    for _, res in cross_instrument_wfo:
        raw_rets = dict(getattr(res, "test_period_returns", ()) or ())
        if not raw_rets:
            continue
        peer_daily: dict[str, Decimal] = {}
        for ts_ns in sorted(raw_rets.keys()):
            day_key = datetime.fromtimestamp(ts_ns / 1_000_000_000, tz=UTC).strftime("%Y-%m-%d")
            peer_daily[day_key] = peer_daily.get(day_key, Decimal("1")) * (Decimal("1") + raw_rets[ts_ns])
        for day_key, compounded in peer_daily.items():
            daily_bucket.setdefault(day_key, []).append(compounded - Decimal("1"))

    if len(daily_bucket) < 2:
        return False, {"mode": "pooled", "reason": "INSUFFICIENT_POOLED_PEER_RETURNS"}

    pooled_daily = [
        sum(daily_bucket[d]) / Decimal(len(daily_bucket[d]))
        for d in sorted(daily_bucket.keys())
    ]
    pooled_sharpe, pooled_ci_lower = calculate_pooled_oos_bootstrap_ci(
        pooled_daily,
        ci_alpha=0.01,
    )
    passed = pooled_sharpe >= Decimal("0.50") and pooled_ci_lower > Decimal("0")
    return passed, {
        "mode": "pooled",
        "peers": len(cross_instrument_wfo),
        "total_trades": total_peer_trades,
        "worst_peer_sharpe": str(worst_peer_sharpe),
        "pooled_peer_sharpe": str(pooled_sharpe),
        "pooled_peer_ci_lower": str(pooled_ci_lower),
    }
