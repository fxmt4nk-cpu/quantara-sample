"""Execution Drift Engine and Automated Suspension Policy (Phase 6 M8 / ADR-27)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from quantara.market_data import _as_decimal, _ensure_utc
from quantara.trading.enrollment import PaperEnrollmentGate
from quantara.trading.journal import SQLAlchemyExecutionJournal
from quantara.trading.types import CausalExecutionRecord

__all__ = [
    "DriftMetricType",
    "DriftStatus",
    "BacktestExpectation",
    "DriftThresholdConfig",
    "ObservedPaperMetrics",
    "MetricDriftResult",
    "DriftEvaluationReport",
    "ExecutionDriftEngine",
]


class DriftMetricType(StrEnum):
    """Categorical dimension for forward execution drift evaluation."""

    SLIPPAGE = "slippage"
    SPREAD = "spread"
    FILL_RATE = "fill_rate"
    HOLDING_TIME = "holding_time"
    SHARPE_RATIO = "sharpe_ratio"
    REALIZED_RETURN = "realized_return"
    TRACKING_ERROR = "tracking_error"
    DRAWDOWN = "drawdown"


class DriftStatus(StrEnum):
    """Lifecycle severity state under ADR-27 drift monitoring."""

    HEALTHY = "healthy"
    WARNING = "warning"
    DRIFT_DETECTED = "drift_detected"
    SUSPENDED = "suspended"


@dataclass(frozen=True)
class BacktestExpectation:
    """Historical baseline metrics established in Phase 5 WFO / holdout evaluation."""

    strategy_id: str
    mean_slippage_bps: Decimal = Decimal("2.0")
    std_slippage_bps: Decimal = Decimal("1.0")
    mean_spread_bps: Decimal = Decimal("5.0")
    std_spread_bps: Decimal = Decimal("2.0")
    expected_fill_rate: Decimal = Decimal("0.98")
    mean_holding_time_seconds: Decimal = Decimal("3600.0")
    expected_sharpe_ratio: Decimal = Decimal("2.0")
    min_sharpe_ci95: Decimal = Decimal("1.0")

    def __post_init__(self) -> None:
        for attr in (
            "mean_slippage_bps",
            "std_slippage_bps",
            "mean_spread_bps",
            "std_spread_bps",
            "expected_fill_rate",
            "mean_holding_time_seconds",
            "expected_sharpe_ratio",
            "min_sharpe_ci95",
        ):
            object.__setattr__(self, attr, _as_decimal(getattr(self, attr), field_name=attr))
        if self.expected_fill_rate <= 0 or self.expected_fill_rate > 1:
            raise ValueError("expected_fill_rate must be in (0, 1]")


@dataclass(frozen=True)
class DriftThresholdConfig:
    """Configurable boundaries for automatic drift triggering and suspension (ADR-27)."""

    max_slippage_sigma: Decimal = Decimal("2.0")  # Delta_slip > 2.0 sigma
    max_spread_sigma: Decimal = Decimal("2.5")  # Delta_spread > 2.5 sigma
    max_fill_rate_drop_pct: Decimal = Decimal("0.20")  # Delta_fill < -20%
    max_holding_time_variance_pct: Decimal = Decimal("0.30")  # > 30% variance
    max_tracking_error_sigma: Decimal = Decimal("2.5")  # Tracking error decay > 2.5 sigma
    max_strategy_drawdown_pct: Decimal = Decimal("0.06")  # 6.0% maximum strategy drawdown
    enforce_sharpe_ci95: bool = True
    min_observations: int = 5

    def __post_init__(self) -> None:
        for attr in (
            "max_slippage_sigma",
            "max_spread_sigma",
            "max_fill_rate_drop_pct",
            "max_holding_time_variance_pct",
            "max_tracking_error_sigma",
            "max_strategy_drawdown_pct",
        ):
            object.__setattr__(self, attr, _as_decimal(getattr(self, attr), field_name=attr))
        if self.min_observations < 1:
            raise ValueError("min_observations must be at least 1")


@dataclass(frozen=True)
class ObservedPaperMetrics:
    """Empirical performance metrics aggregated across forward paper executions."""

    total_orders: int
    filled_orders: int
    mean_slippage_bps: Decimal
    mean_spread_bps: Decimal
    fill_rate: Decimal
    mean_holding_time_seconds: Decimal
    realized_sharpe_ratio: Decimal
    realized_pnl: Decimal = Decimal("0")
    max_drawdown_pct: Decimal = Decimal("0.0")
    tracking_error_sigma: Decimal = Decimal("0.0")

    def __post_init__(self) -> None:
        for attr in (
            "mean_slippage_bps",
            "mean_spread_bps",
            "fill_rate",
            "mean_holding_time_seconds",
            "realized_sharpe_ratio",
            "realized_pnl",
            "max_drawdown_pct",
            "tracking_error_sigma",
        ):
            object.__setattr__(self, attr, _as_decimal(getattr(self, attr), field_name=attr))


@dataclass(frozen=True)
class MetricDriftResult:
    """Individual metric evaluation result comparing observation against baseline."""

    metric: DriftMetricType
    expected: Decimal
    observed: Decimal
    divergence: Decimal
    sigma_level: Decimal | None
    breached: bool
    details: str = ""


@dataclass(frozen=True)
class DriftEvaluationReport:
    """Holistic multi-dimensional drift evaluation report."""

    strategy_id: str
    account_id: UUID
    evaluated_at: datetime
    status: DriftStatus
    breached_metrics: tuple[MetricDriftResult, ...]
    all_metrics: tuple[MetricDriftResult, ...]
    action_taken: str
    is_suspended: bool


class ExecutionDriftEngine:
    """Deterministic drift detection engine enforcing automated suspension (ADR-27)."""

    def __init__(self, config: DriftThresholdConfig | None = None) -> None:
        self.config = config or DriftThresholdConfig()

    def evaluate(
        self,
        expectations: BacktestExpectation,
        observed: ObservedPaperMetrics,
        account_id: UUID,
        *,
        evaluated_at: datetime | None = None,
    ) -> DriftEvaluationReport:
        """Compare empirical paper metrics against Phase 5 backtest distributions."""
        eval_time = _ensure_utc(evaluated_at or datetime.now(UTC), "evaluated_at")
        results: list[MetricDriftResult] = []

        # 1. Slippage Drift: Delta_slip > max_slippage_sigma
        slip_diff = observed.mean_slippage_bps - expectations.mean_slippage_bps
        slip_sigma = (
            slip_diff / expectations.std_slippage_bps
            if expectations.std_slippage_bps > 0
            else Decimal("0")
        )
        slip_breached = slip_sigma > self.config.max_slippage_sigma
        results.append(
            MetricDriftResult(
                metric=DriftMetricType.SLIPPAGE,
                expected=expectations.mean_slippage_bps,
                observed=observed.mean_slippage_bps,
                divergence=slip_diff,
                sigma_level=slip_sigma,
                breached=slip_breached,
                details=(
                    f"Slippage divergence: {slip_sigma:.2f}sigma "
                    f"(limit: {self.config.max_slippage_sigma}sigma)"
                ),
            )
        )

        # 2. Spread Drift: Delta_spread > max_spread_sigma
        spread_diff = observed.mean_spread_bps - expectations.mean_spread_bps
        spread_sigma = (
            spread_diff / expectations.std_spread_bps
            if expectations.std_spread_bps > 0
            else Decimal("0")
        )
        spread_breached = spread_sigma > self.config.max_spread_sigma
        results.append(
            MetricDriftResult(
                metric=DriftMetricType.SPREAD,
                expected=expectations.mean_spread_bps,
                observed=observed.mean_spread_bps,
                divergence=spread_diff,
                sigma_level=spread_sigma,
                breached=spread_breached,
                details=(
                    f"Spread divergence: {spread_sigma:.2f}sigma "
                    f"(limit: {self.config.max_spread_sigma}sigma)"
                ),
            )
        )

        # 3. Fill Rate Drift: relative drop > max_fill_rate_drop_pct
        fill_diff = expectations.expected_fill_rate - observed.fill_rate
        fill_drop_pct = (
            fill_diff / expectations.expected_fill_rate
            if expectations.expected_fill_rate > 0
            else Decimal("1")
        )
        fill_breached = fill_drop_pct > self.config.max_fill_rate_drop_pct
        results.append(
            MetricDriftResult(
                metric=DriftMetricType.FILL_RATE,
                expected=expectations.expected_fill_rate,
                observed=observed.fill_rate,
                divergence=fill_diff,
                sigma_level=None,
                breached=fill_breached,
                details=(
                    f"Fill rate drop: {fill_drop_pct:.2%} "
                    f"(max drop: {self.config.max_fill_rate_drop_pct:.2%})"
                ),
            )
        )

        # 4. Holding Time Drift: variance > max_holding_time_variance_pct
        ht_diff = abs(observed.mean_holding_time_seconds - expectations.mean_holding_time_seconds)
        ht_var_pct = (
            ht_diff / expectations.mean_holding_time_seconds
            if expectations.mean_holding_time_seconds > 0
            else Decimal("1")
        )
        ht_breached = ht_var_pct > self.config.max_holding_time_variance_pct
        results.append(
            MetricDriftResult(
                metric=DriftMetricType.HOLDING_TIME,
                expected=expectations.mean_holding_time_seconds,
                observed=observed.mean_holding_time_seconds,
                divergence=ht_diff,
                sigma_level=None,
                breached=ht_breached,
                details=(
                    f"Holding time variance: {ht_var_pct:.2%} "
                    f"(limit: {self.config.max_holding_time_variance_pct:.2%})"
                ),
            )
        )

        # 5. Realized Sharpe Ratio Skew: below lower 95% CI bound
        sharpe_diff = expectations.expected_sharpe_ratio - observed.realized_sharpe_ratio
        sharpe_breached = False
        if self.config.enforce_sharpe_ci95:
            sharpe_breached = observed.realized_sharpe_ratio < expectations.min_sharpe_ci95
        results.append(
            MetricDriftResult(
                metric=DriftMetricType.SHARPE_RATIO,
                expected=expectations.expected_sharpe_ratio,
                observed=observed.realized_sharpe_ratio,
                divergence=sharpe_diff,
                sigma_level=None,
                breached=sharpe_breached,
                details=(
                    f"Realized Sharpe {observed.realized_sharpe_ratio:.2f} "
                    f"vs min CI95 {expectations.min_sharpe_ci95:.2f}"
                ),
            )
        )

        # 6. Tracking Error / Simulation Divergence: Delta > max_tracking_error_sigma (ADR-27)
        tracking_sigma = observed.tracking_error_sigma
        tracking_breached = tracking_sigma > self.config.max_tracking_error_sigma
        results.append(
            MetricDriftResult(
                metric=DriftMetricType.TRACKING_ERROR,
                expected=Decimal("0.0"),
                observed=tracking_sigma,
                divergence=tracking_sigma,
                sigma_level=tracking_sigma,
                breached=tracking_breached,
                details=(
                    f"Tracking error divergence: {tracking_sigma:.2f}sigma "
                    f"(limit: {self.config.max_tracking_error_sigma:.2f}sigma)"
                ),
            )
        )

        # 7. Maximum Strategy Drawdown: DD >= max_strategy_drawdown_pct (ADR-27: 6.0%)
        dd_breached = observed.max_drawdown_pct >= self.config.max_strategy_drawdown_pct
        results.append(
            MetricDriftResult(
                metric=DriftMetricType.DRAWDOWN,
                expected=Decimal("0.0"),
                observed=observed.max_drawdown_pct,
                divergence=observed.max_drawdown_pct,
                sigma_level=None,
                breached=dd_breached,
                details=(
                    f"Strategy drawdown: {observed.max_drawdown_pct:.1%} "
                    f"(limit: {self.config.max_strategy_drawdown_pct:.1%})"
                ),
            )
        )

        breaches = [r for r in results if r.breached]
        critical_breach = dd_breached or tracking_breached

        if not breaches:
            status = DriftStatus.HEALTHY
            action = "Nominal forward execution"
        elif observed.filled_orders < self.config.min_observations and not critical_breach:
            status = DriftStatus.WARNING
            action = (
                f"Drift suspected ({len(breaches)} metrics) but sample size "
                f"{observed.filled_orders} < minimum {self.config.min_observations}"
            )
        else:
            status = DriftStatus.DRIFT_DETECTED
            action = f"Drift threshold breached on {len(breaches)} metrics: suspension required"

        return DriftEvaluationReport(
            strategy_id=expectations.strategy_id,
            account_id=account_id,
            evaluated_at=eval_time,
            status=status,
            breached_metrics=tuple(breaches),
            all_metrics=tuple(results),
            action_taken=action,
            is_suspended=False,
        )

    def evaluate_and_enforce(
        self,
        expectations: BacktestExpectation,
        observed: ObservedPaperMetrics,
        account_id: UUID,
        enrollment_gate: PaperEnrollmentGate,
        journal: SQLAlchemyExecutionJournal | None = None,
        *,
        evaluated_at: datetime | None = None,
    ) -> DriftEvaluationReport:
        """Evaluate drift and immediately enforce automatic suspension if breached (ADR-27)."""
        report = self.evaluate(
            expectations=expectations,
            observed=observed,
            account_id=account_id,
            evaluated_at=evaluated_at,
        )

        if report.status == DriftStatus.DRIFT_DETECTED:
            breach_names = ", ".join(m.metric.value for m in report.breached_metrics)
            reason = f"Execution drift detected on [{breach_names}]"

            # 1. Automatic suspension in enrollment gate
            enrollment_gate.suspend_strategy(
                strategy_id=expectations.strategy_id,
                account_id=account_id,
                reason=reason,
            )

            # 2. Record reconciliation discrepancy event
            if journal is not None:
                journal.record_reconciliation_event(
                    order_id=None,
                    client_order_id=f"drift_{expectations.strategy_id}",
                    discrepancy_type=f"DRIFT_SUSPENSION: {breach_names}",
                    resolved=False,
                    notes=f"Automated suspension triggered under ADR-27: {report.action_taken}",
                )

            return DriftEvaluationReport(
                strategy_id=report.strategy_id,
                account_id=report.account_id,
                evaluated_at=report.evaluated_at,
                status=DriftStatus.SUSPENDED,
                breached_metrics=report.breached_metrics,
                all_metrics=report.all_metrics,
                action_taken=f"Strategy {expectations.strategy_id} SUSPENDED: {reason}",
                is_suspended=True,
            )

        return report

    @staticmethod
    def calculate_observed_metrics(
        executions: list[CausalExecutionRecord],
        quotes: list[Decimal] | None = None,
        holding_times: list[Decimal] | None = None,
        returns: list[Decimal] | None = None,
        total_orders: int | None = None,
    ) -> ObservedPaperMetrics:
        """Calculate canonical ObservedPaperMetrics from empirical execution lists."""
        num_fills = len(executions)
        orders_count = total_orders if total_orders is not None else num_fills
        if orders_count == 0:
            return ObservedPaperMetrics(
                total_orders=0,
                filled_orders=0,
                mean_slippage_bps=Decimal("0"),
                mean_spread_bps=Decimal("0"),
                fill_rate=Decimal("1.0"),
                mean_holding_time_seconds=Decimal("0"),
                realized_sharpe_ratio=Decimal("0"),
                realized_pnl=Decimal("0"),
            )

        fill_rate = Decimal(str(num_fills)) / Decimal(str(orders_count))

        # Slippage calculation if benchmark quotes provided
        slippage_values: list[Decimal] = []
        if quotes and len(quotes) == num_fills:
            for exec_rec, mid in zip(executions, quotes, strict=False):
                if mid > Decimal("0"):
                    diff = abs(exec_rec.fill_price - mid)
                    bps = (diff / mid) * Decimal("10000.0")
                    slippage_values.append(bps)

        mean_slippage = (
            sum(slippage_values) / Decimal(str(len(slippage_values)))
            if slippage_values
            else Decimal("0")
        )

        # Spread: default to estimated
        mean_spread = mean_slippage * Decimal("2")

        # Holding times
        mean_ht = (
            sum(holding_times) / Decimal(str(len(holding_times))) if holding_times else Decimal("0")
        )

        # Sharpe ratio calculation
        realized_sharpe = Decimal("0")
        if returns and len(returns) >= 2:
            n = Decimal(str(len(returns)))
            mean_ret = sum(returns) / n
            var = sum((r - mean_ret) ** 2 for r in returns) / (n - Decimal("1"))
            std_ret = Decimal(str(float(var) ** 0.5)) if var > Decimal("0") else Decimal("0")
            if std_ret > Decimal("0"):
                realized_sharpe = (mean_ret / std_ret) * Decimal(str(252**0.5))

        return ObservedPaperMetrics(
            total_orders=orders_count,
            filled_orders=num_fills,
            mean_slippage_bps=mean_slippage,
            mean_spread_bps=mean_spread,
            fill_rate=fill_rate,
            mean_holding_time_seconds=mean_ht,
            realized_sharpe_ratio=realized_sharpe,
            realized_pnl=Decimal("0"),
        )
