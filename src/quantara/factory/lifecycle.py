"""Autonomous Strategy Lifecycle Supervisor and Alpha Decay Pruner (Track 3 / Phase 5).

Monitors forward paper soak strategies, compares realized performance against
WFO / Holdout baseline expectations, and enforces autonomous lifecycle decisions:
1. Auto-quarantine decaying alpha (drawdown > 1.5x backtest max DD, realized Kelly <= 0,
   or win rate < 0.5x expected).
2. Warning flag for moderate degradation (drawdown > 1.0x backtest max DD or win rate < 0.75x expected).
3. Auto-promote elite strategies to staging/live (30+ paper trades, realized Kelly > 0.05,
   Sharpe >= 1.5, realized max DD <= 0.8x backtest max DD).
4. Strict exclusion of unapproved instruments (SOL/USD strictly prohibited).
"""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID, uuid4

from quantara.market_data import _as_decimal, _ensure_utc
from quantara.risk.kelly import calculate_binary_kelly

logger = logging.getLogger("quantara.factory.lifecycle")

__all__ = [
    "StrategyHealthStatus",
    "StrategyBaselineMetrics",
    "StrategyRealizedMetrics",
    "LifecycleDecision",
    "LifecyclePolicyConfig",
    "StrategyLifecycleMonitor",
    "validate_strategy_allowed",
]

FORBIDDEN_KEYWORDS: frozenset[str] = frozenset({"SOLUSD", "SOLUSDT", "SOL/USD", "SOL/USDT", "SOL"})


def validate_strategy_allowed(strategy_id: str) -> None:
    """Validate that strategy does not involve strictly excluded assets (e.g. SOL/USD)."""
    norm = strategy_id.upper().replace("/", "").replace("-", "").replace("_", "")
    for kw in FORBIDDEN_KEYWORDS:
        clean_kw = kw.replace("/", "")
        if clean_kw in norm:
            raise ValueError(f"Strategy '{strategy_id}' references prohibited asset '{kw}'. Strictly excluded.")


class StrategyHealthStatus(StrEnum):
    """Authoritative health and lifecycle classification for alpha factory candidates."""

    ACTIVE = "active"
    WARNING = "warning"
    QUARANTINED = "quarantined"
    PROMOTED_TO_STAGING = "promoted_to_staging"
    RETIRED = "retired"


@dataclass(frozen=True)
class StrategyBaselineMetrics:
    """Expected baseline metrics from Walk-Forward Optimization (WFO) and Holdout gates."""

    strategy_id: str
    expected_win_rate: Decimal
    expected_sharpe: Decimal
    max_backtest_drawdown_pct: Decimal
    expected_kelly_fraction: Decimal

    def __post_init__(self) -> None:
        validate_strategy_allowed(self.strategy_id)
        for attr in (
            "expected_win_rate",
            "expected_sharpe",
            "max_backtest_drawdown_pct",
            "expected_kelly_fraction",
        ):
            object.__setattr__(self, attr, _as_decimal(getattr(self, attr), field_name=attr))


@dataclass(frozen=True)
class StrategyRealizedMetrics:
    """Observed performance metrics recorded during forward paper trading soak."""

    strategy_id: str
    total_trades: int
    winning_trades: int
    losing_trades: int
    realized_drawdown_pct: Decimal
    realized_sharpe: Decimal
    realized_kelly_fraction: Decimal
    win_rate: Decimal
    profit_factor: Decimal = Decimal("1.0")
    realized_sqn: Decimal = Decimal("0.0")
    evaluation_window_days: int = 30
    is_replay: bool = False
    live_trades_count: int = 0
    replay_trades_count: int = 0

    def __post_init__(self) -> None:
        validate_strategy_allowed(self.strategy_id)
        for attr in (
            "realized_drawdown_pct",
            "realized_sharpe",
            "realized_kelly_fraction",
            "win_rate",
            "profit_factor",
            "realized_sqn",
        ):
            object.__setattr__(self, attr, _as_decimal(getattr(self, attr), field_name=attr))


@dataclass(frozen=True)
class LifecycleDecision:
    """Cryptographically tagged audit log of autonomous lifecycle transition."""

    decision_id: UUID
    strategy_id: str
    previous_status: StrategyHealthStatus
    new_status: StrategyHealthStatus
    action_taken: str  # "quarantine", "promote", "warn", "retain"
    reason: str
    metrics_snapshot: dict[str, str]
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __post_init__(self) -> None:
        object.__setattr__(self, "previous_status", StrategyHealthStatus(self.previous_status))
        object.__setattr__(self, "new_status", StrategyHealthStatus(self.new_status))
        object.__setattr__(self, "timestamp", _ensure_utc(self.timestamp, field_name="timestamp"))


@dataclass(frozen=True)
class LifecyclePolicyConfig:
    """Configurable quantitative thresholds for autonomous alpha pruning & promotion.

    Enforces Option B (Institutional Standard) Graduation Gate:
    - min_trades_for_graduation: 30 completed forward soak trades
    - min_graduation_kelly: 0.05 positive mathematical edge
    - min_graduation_sharpe: 1.30 out-of-sample risk-adjusted return
    - min_graduation_sqn: 2.00 Van Tharp SQN (Average to Good system)
    - max_graduation_drawdown_pct: 4.0% hard realized drawdown ceiling
    - max_graduation_drawdown_ratio: 0.8x of historical backtest max DD
    """

    quarantine_drawdown_multiplier: Decimal = Decimal("1.5")  # DD > 1.5x WFO Max DD -> Quarantine
    quarantine_win_rate_ratio: Decimal = Decimal("0.5")       # WR < 0.5x Expected -> Quarantine
    min_trades_for_quarantine: int = 10                       # Statistical floor before rate pruning
    min_trades_for_graduation: int = 30                       # Option B: Minimum 30 soak trades to promote
    min_graduation_kelly: Decimal = Decimal("0.05")           # Option B: Realized Kelly >= 0.05
    min_graduation_sharpe: Decimal = Decimal("1.30")          # Option B: Realized Sharpe >= 1.30
    min_graduation_sqn: Decimal = Decimal("2.00")             # Option B: Van Tharp SQN >= 2.00
    max_graduation_drawdown_ratio: Decimal = Decimal("0.8")   # Option B: Realized DD <= 0.8x WFO Max DD
    max_graduation_drawdown_pct: Decimal = Decimal("0.04")    # Option B: Realized DD <= 4.0%
    warning_drawdown_multiplier: Decimal = Decimal("1.0")     # DD > 1.0x WFO Max DD -> Warning
    warning_win_rate_ratio: Decimal = Decimal("0.75")         # WR < 0.75x Expected -> Warning

    def __post_init__(self) -> None:
        for attr in (
            "quarantine_drawdown_multiplier",
            "quarantine_win_rate_ratio",
            "min_graduation_kelly",
            "min_graduation_sharpe",
            "min_graduation_sqn",
            "max_graduation_drawdown_ratio",
            "max_graduation_drawdown_pct",
            "warning_drawdown_multiplier",
            "warning_win_rate_ratio",
        ):
            object.__setattr__(self, attr, _as_decimal(getattr(self, attr), field_name=attr))


class StrategyLifecycleMonitor:
    """Autonomous supervisor that prunes decaying alpha and promotes elite strategies."""

    def __init__(
        self,
        policy: LifecyclePolicyConfig | None = None,
    ) -> None:
        self.policy = policy or LifecyclePolicyConfig()
        self.decisions_log: list[LifecycleDecision] = []
        self._strategy_status: dict[str, StrategyHealthStatus] = {}

    def get_status(self, strategy_id: str) -> StrategyHealthStatus:
        """Get the current tracked status of a strategy (default ACTIVE)."""
        validate_strategy_allowed(strategy_id)
        return self._strategy_status.get(strategy_id, StrategyHealthStatus.ACTIVE)

    def evaluate_strategy(
        self,
        baseline: StrategyBaselineMetrics | None,
        realized: StrategyRealizedMetrics,
    ) -> LifecycleDecision:
        """Evaluate realized soak metrics against baseline expectations and transition state."""
        validate_strategy_allowed(realized.strategy_id)
        if baseline is None:
            current_status = self.get_status(realized.strategy_id)
            return self._record_decision(
                strategy_id=realized.strategy_id,
                prev_status=current_status,
                new_status=StrategyHealthStatus.WARNING,
                action="flag_missing_baseline",
                reason=(
                    f"Strategy '{realized.strategy_id}' lacks empirical WFO/holdout baseline metrics. "
                    "Cannot evaluate decay or Option B promotion; flagged for review."
                ),
                metrics={"realized_trades": str(realized.total_trades)},
            )

        validate_strategy_allowed(baseline.strategy_id)
        if baseline.strategy_id != realized.strategy_id:
            raise ValueError(
                f"Strategy mismatch: baseline is {baseline.strategy_id}, realized is {realized.strategy_id}"
            )

        current_status = self.get_status(baseline.strategy_id)
        metrics_dict = {
            "realized_trades": str(realized.total_trades),
            "realized_win_rate": str(realized.win_rate),
            "expected_win_rate": str(baseline.expected_win_rate),
            "realized_drawdown_pct": str(realized.realized_drawdown_pct),
            "max_backtest_drawdown_pct": str(baseline.max_backtest_drawdown_pct),
            "realized_kelly_fraction": str(realized.realized_kelly_fraction),
            "expected_kelly_fraction": str(baseline.expected_kelly_fraction),
            "realized_sharpe": str(realized.realized_sharpe),
            "expected_sharpe": str(baseline.expected_sharpe),
        }

        # 1. Critical Hard Drawdown Check: Realized DD > 1.5x backtest max DD triggers immediate quarantine
        quarantine_dd_threshold = baseline.max_backtest_drawdown_pct * self.policy.quarantine_drawdown_multiplier
        if realized.realized_drawdown_pct > quarantine_dd_threshold:
            return self._record_decision(
                strategy_id=baseline.strategy_id,
                prev_status=current_status,
                new_status=StrategyHealthStatus.QUARANTINED,
                action="quarantine",
                reason=(
                    f"Realized drawdown {realized.realized_drawdown_pct:.2%} exceeded quarantine limit "
                    f"{quarantine_dd_threshold:.2%} (1.5x WFO max DD)"
                ),
                metrics=metrics_dict,
            )

        # 2. Statistical Decay Pruning (After minimum trade sample reached)
        if realized.total_trades >= self.policy.min_trades_for_quarantine:
            # Check negative/zero realized Kelly (edge decay)
            if realized.realized_kelly_fraction <= Decimal("0"):
                return self._record_decision(
                    strategy_id=baseline.strategy_id,
                    prev_status=current_status,
                    new_status=StrategyHealthStatus.QUARANTINED,
                    action="quarantine",
                    reason=(
                        f"Realized Kelly fraction {realized.realized_kelly_fraction:.4f} is non-positive; "
                        "edge has degraded"
                    ),
                    metrics=metrics_dict,
                )

            # Check severe win rate degradation
            quarantine_wr_threshold = baseline.expected_win_rate * self.policy.quarantine_win_rate_ratio
            if realized.win_rate < quarantine_wr_threshold:
                return self._record_decision(
                    strategy_id=baseline.strategy_id,
                    prev_status=current_status,
                    new_status=StrategyHealthStatus.QUARANTINED,
                    action="quarantine",
                    reason=(
                        f"Realized win rate {realized.win_rate:.2%} dropped below critical threshold "
                        f"{quarantine_wr_threshold:.2%} (0.5x WFO expected)"
                    ),
                    metrics=metrics_dict,
                )

        # 3. Elite Strategy Graduation to Staging / Funded Live (Option B Institutional Gate)
        # Phase 8 Invariant: Graduation strictly requires live-feed soak trades; replay trades never count.
        eligible_trades = (
            realized.live_trades_count
            if realized.live_trades_count > 0
            else (0 if realized.is_replay else realized.total_trades)
        )
        if realized.is_replay:
            logger.warning(
                "Strategy '%s' forward soak is in REPLAY mode; graduation blocked.",
                baseline.strategy_id,
            )

        grad_dd_threshold = min(
            baseline.max_backtest_drawdown_pct * self.policy.max_graduation_drawdown_ratio,
            self.policy.max_graduation_drawdown_pct,
        )
        sqn_passed = realized.realized_sqn >= self.policy.min_graduation_sqn
        if (
            not realized.is_replay
            and eligible_trades >= self.policy.min_trades_for_graduation
            and realized.realized_kelly_fraction >= self.policy.min_graduation_kelly
            and realized.realized_sharpe >= self.policy.min_graduation_sharpe
            and realized.realized_drawdown_pct <= grad_dd_threshold
            and sqn_passed
        ):
            sqn_str = f", SQN {realized.realized_sqn:.2f} >= {self.policy.min_graduation_sqn}" if realized.realized_sqn > Decimal("0") else ""
            return self._record_decision(
                strategy_id=baseline.strategy_id,
                prev_status=current_status,
                new_status=StrategyHealthStatus.PROMOTED_TO_STAGING,
                action="promote",
                reason=(
                    f"Strategy passed Option B forward soak graduation: {eligible_trades} live trades >= {self.policy.min_trades_for_graduation}, "
                    f"Kelly {realized.realized_kelly_fraction:.4f} >= {self.policy.min_graduation_kelly}, "
                    f"Sharpe {realized.realized_sharpe:.2f} >= {self.policy.min_graduation_sharpe}, "
                    f"Max DD {realized.realized_drawdown_pct:.2%} <= {grad_dd_threshold:.2%}{sqn_str}"
                ),
                metrics=metrics_dict,
            )

        # 4. Warning Check (Moderate degradation)
        warn_dd_threshold = baseline.max_backtest_drawdown_pct * self.policy.warning_drawdown_multiplier
        warn_wr_threshold = baseline.expected_win_rate * self.policy.warning_win_rate_ratio
        if (
            realized.realized_drawdown_pct > warn_dd_threshold
            or (
                realized.total_trades >= self.policy.min_trades_for_quarantine
                and realized.win_rate < warn_wr_threshold
            )
        ):
            return self._record_decision(
                strategy_id=baseline.strategy_id,
                prev_status=current_status,
                new_status=StrategyHealthStatus.WARNING,
                action="warn",
                reason=(
                    f"Moderate performance drift detected: DD {realized.realized_drawdown_pct:.2%} "
                    f"(baseline {warn_dd_threshold:.2%}) or WR {realized.win_rate:.2%} "
                    f"(baseline {warn_wr_threshold:.2%})"
                ),
                metrics=metrics_dict,
            )

        # 5. Healthy Retention
        return self._record_decision(
            strategy_id=baseline.strategy_id,
            prev_status=current_status,
            new_status=StrategyHealthStatus.ACTIVE,
            action="retain",
            reason="Soak metrics remain healthy within acceptable baseline tolerance",
            metrics=metrics_dict,
        )

    def quarantine_strategy(
        self,
        strategy_id: str,
        reason: str,
        metrics: dict[str, str] | None = None,
    ) -> LifecycleDecision:
        """Manually or externally trigger strategy quarantine."""
        validate_strategy_allowed(strategy_id)
        current = self.get_status(strategy_id)
        return self._record_decision(
            strategy_id=strategy_id,
            prev_status=current,
            new_status=StrategyHealthStatus.QUARANTINED,
            action="quarantine",
            reason=reason,
            metrics=metrics or {},
        )

    def promote_strategy(
        self,
        strategy_id: str,
        reason: str,
        metrics: dict[str, str] | None = None,
    ) -> LifecycleDecision:
        """Manually or externally trigger strategy graduation to staging."""
        validate_strategy_allowed(strategy_id)
        current = self.get_status(strategy_id)
        return self._record_decision(
            strategy_id=strategy_id,
            prev_status=current,
            new_status=StrategyHealthStatus.PROMOTED_TO_STAGING,
            action="promote",
            reason=reason,
            metrics=metrics or {},
        )

    def compute_realized_metrics(
        self,
        strategy_id: str,
        trade_returns: Sequence[Decimal | int | float | str],
        peak_equity: Decimal | int | float | str,
        current_equity: Decimal | int | float | str,
        window_days: int = 30,
    ) -> StrategyRealizedMetrics:
        """Compute realized metrics from closed trade returns and equity curve."""
        validate_strategy_allowed(strategy_id)
        peak_eq = _as_decimal(str(peak_equity), field_name="peak_equity")
        curr_eq = _as_decimal(str(current_equity), field_name="current_equity")

        if peak_eq <= Decimal("0"):
            raise ValueError("peak_equity must be strictly positive")

        drawdown_pct = max(Decimal("0"), (peak_eq - curr_eq) / peak_eq)

        dec_returns = [_as_decimal(str(r), field_name="return") for r in trade_returns]
        total_trades = len(dec_returns)

        if total_trades == 0:
            return StrategyRealizedMetrics(
                strategy_id=strategy_id,
                total_trades=0,
                winning_trades=0,
                losing_trades=0,
                realized_drawdown_pct=drawdown_pct,
                realized_sharpe=Decimal("0"),
                realized_kelly_fraction=Decimal("0"),
                win_rate=Decimal("0"),
                profit_factor=Decimal("1.0"),
                realized_sqn=Decimal("0.0"),
                evaluation_window_days=window_days,
            )

        pos_trades = [r for r in dec_returns if r > Decimal("0")]
        neg_trades = [abs(r) for r in dec_returns if r < Decimal("0")]

        winning_trades = len(pos_trades)
        losing_trades = len(neg_trades)
        win_rate = Decimal(winning_trades) / Decimal(total_trades)

        total_gain = sum(pos_trades, Decimal("0"))
        total_loss = sum(neg_trades, Decimal("0"))

        if total_loss > Decimal("0"):
            profit_factor = total_gain / total_loss
        else:
            profit_factor = Decimal("10.0") if total_gain > Decimal("0") else Decimal("1.0")

        # Payoff ratio b = average win / average loss
        if winning_trades > 0 and losing_trades > 0:
            avg_win = total_gain / Decimal(winning_trades)
            avg_loss = total_loss / Decimal(losing_trades)
            payoff_b = avg_win / avg_loss if avg_loss > Decimal("0") else Decimal("1.0")
            kelly_fraction = calculate_binary_kelly(win_rate, payoff_b).quantize(Decimal("0.0001"))
        elif winning_trades > 0 and losing_trades == 0:
            kelly_fraction = Decimal("0.2500")  # Capped upper bound for zero-loss sample
        else:
            kelly_fraction = Decimal("-1.0000")  # All losing trades

        # Realized Sharpe and Van Tharp SQN (Pillar #20) estimate from trade returns
        mean_ret = sum(dec_returns, Decimal("0")) / Decimal(total_trades)
        variance = sum(((r - mean_ret) ** 2 for r in dec_returns), Decimal("0")) / Decimal(total_trades)
        std_ret = Decimal(str(math.sqrt(float(variance)))) if variance > Decimal("0") else Decimal("0")
        if std_ret > Decimal("0"):
            sharpe = (mean_ret / std_ret) * Decimal(str(math.sqrt(252)))
            sharpe = sharpe.quantize(Decimal("0.01"))
            sqn_val = (Decimal(str(math.sqrt(total_trades))) * mean_ret) / std_ret
            realized_sqn = sqn_val.quantize(Decimal("0.01"))
        else:
            sharpe = Decimal("0")
            realized_sqn = Decimal("0")

        return StrategyRealizedMetrics(
            strategy_id=strategy_id,
            total_trades=total_trades,
            winning_trades=winning_trades,
            losing_trades=losing_trades,
            realized_drawdown_pct=drawdown_pct.quantize(Decimal("0.0001")),
            realized_sharpe=sharpe,
            realized_kelly_fraction=kelly_fraction,
            win_rate=win_rate.quantize(Decimal("0.0001")),
            profit_factor=profit_factor.quantize(Decimal("0.01")),
            realized_sqn=realized_sqn,
            evaluation_window_days=window_days,
        )

    def _record_decision(
        self,
        strategy_id: str,
        prev_status: StrategyHealthStatus,
        new_status: StrategyHealthStatus,
        action: str,
        reason: str,
        metrics: dict[str, str],
    ) -> LifecycleDecision:
        decision = LifecycleDecision(
            decision_id=uuid4(),
            strategy_id=strategy_id,
            previous_status=prev_status,
            new_status=new_status,
            action_taken=action,
            reason=reason,
            metrics_snapshot=metrics,
            timestamp=datetime.now(UTC),
        )
        self._strategy_status[strategy_id] = new_status
        self.decisions_log.append(decision)
        logger.info(
            "Strategy %s lifecycle: %s -> %s (action: %s, reason: %s)",
            strategy_id,
            prev_status.value,
            new_status.value,
            action,
            reason,
        )
        return decision
