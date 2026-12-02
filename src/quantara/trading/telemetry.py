"""Paper trading execution telemetry and operational monitors (Phase 6 M8 / ADR-26, ADR-27)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from quantara.cerberus.adapters.protocol import BrokerOrderState
from quantara.market_data import _as_decimal, _ensure_utc
from quantara.trading.drift import DriftStatus
from quantara.trading.types import PipelineStepReport

__all__ = [
    "PipelineTelemetrySnapshot",
    "PaperTelemetryMonitor",
]


@dataclass(frozen=True)
class PipelineTelemetrySnapshot:
    """Consolidated operational and performance telemetry snapshot."""

    timestamp: datetime
    total_bars: int
    signals_emitted: int
    orders_submitted: int
    orders_filled: int
    orders_rejected: int
    orders_unknown: int
    fill_rate: Decimal
    total_volume_traded: Decimal
    current_position_qty: Decimal
    current_cash: Decimal
    reconciliation_healthy: bool
    drift_status: DriftStatus

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", _ensure_utc(self.timestamp, "timestamp"))
        for attr in (
            "fill_rate",
            "total_volume_traded",
            "current_position_qty",
            "current_cash",
        ):
            object.__setattr__(self, attr, _as_decimal(getattr(self, attr), field_name=attr))


class PaperTelemetryMonitor:
    """Operational monitor tracking pipeline execution telemetry in real time."""

    def __init__(self) -> None:
        self.step_reports: list[PipelineStepReport] = []
        self.drift_status: DriftStatus = DriftStatus.HEALTHY
        self._total_volume_traded: Decimal = Decimal("0")

    def record_step(self, report: PipelineStepReport) -> None:
        """Record pipeline step report for telemetry aggregation."""
        self.step_reports.append(report)
        if report.fill_quantity is not None:
            self._total_volume_traded += report.fill_quantity

    def update_drift_status(self, status: DriftStatus) -> None:
        """Update active drift monitoring state."""
        self.drift_status = status

    def take_snapshot(
        self,
        current_cash: Decimal,
        current_position_qty: Decimal,
        timestamp: datetime | None = None,
    ) -> PipelineTelemetrySnapshot:
        """Generate consolidated operational telemetry snapshot."""
        now = _ensure_utc(timestamp or datetime.now(UTC), "timestamp")
        total_bars = len(self.step_reports)
        signals = sum(1 for r in self.step_reports if r.signal_emitted)
        submitted = sum(1 for r in self.step_reports if r.order_id is not None)
        filled = sum(1 for r in self.step_reports if r.broker_state == BrokerOrderState.FILLED)
        rejected = sum(
            1 for r in self.step_reports if r.risk_verdict.lower() in ("reject", "rejected")
        )
        unknown = sum(1 for r in self.step_reports if r.broker_state == BrokerOrderState.UNKNOWN)

        fill_rate = (
            Decimal(str(filled)) / Decimal(str(submitted)) if submitted > 0 else Decimal("1.0")
        )

        # Reconciliation is healthy if all steps reconciled or no steps
        recon_healthy = all(r.reconciled for r in self.step_reports) if self.step_reports else True

        return PipelineTelemetrySnapshot(
            timestamp=now,
            total_bars=total_bars,
            signals_emitted=signals,
            orders_submitted=submitted,
            orders_filled=filled,
            orders_rejected=rejected,
            orders_unknown=unknown,
            fill_rate=fill_rate,
            total_volume_traded=self._total_volume_traded,
            current_position_qty=current_position_qty,
            current_cash=current_cash,
            reconciliation_healthy=recon_healthy,
            drift_status=self.drift_status,
        )
