"""Quantara trading core, causal journaling, and paper pipeline (Phase 6 M6 / M7 / M8)."""

from __future__ import annotations

from quantara.trading.drift import (
    BacktestExpectation,
    DriftEvaluationReport,
    DriftMetricType,
    DriftStatus,
    DriftThresholdConfig,
    ExecutionDriftEngine,
    MetricDriftResult,
    ObservedPaperMetrics,
)
from quantara.trading.enrollment import PaperEnrollmentGate
from quantara.trading.journal import SQLAlchemyExecutionJournal
from quantara.trading.mtm import MarkToMarketEngine, MTMReport
from quantara.trading.persistence import PostgresStatePersistence
from quantara.trading.pipeline import PaperTradingPipeline, PipelineStepReport
from quantara.trading.setups import EvaluatedSetup, StrategyEvaluator
from quantara.trading.soak import (
    PaperSoakAuditReport,
    PaperSoakEvaluator,
    PaperSoakRequirements,
)
from quantara.trading.telemetry import PaperTelemetryMonitor, PipelineTelemetrySnapshot
from quantara.trading.types import CausalExecutionRecord, EnrolledStrategy, PaperAccount

__all__ = [
    "BacktestExpectation",
    "CausalExecutionRecord",
    "DriftEvaluationReport",
    "DriftMetricType",
    "DriftStatus",
    "DriftThresholdConfig",
    "EnrolledStrategy",
    "EvaluatedSetup",
    "ExecutionDriftEngine",
    "MTMReport",
    "MarkToMarketEngine",
    "MetricDriftResult",
    "ObservedPaperMetrics",
    "PaperAccount",
    "PaperEnrollmentGate",
    "PaperSoakAuditReport",
    "PaperSoakEvaluator",
    "PaperSoakRequirements",
    "PaperTelemetryMonitor",
    "PaperTradingPipeline",
    "PipelineStepReport",
    "PipelineTelemetrySnapshot",
    "PostgresStatePersistence",
    "SQLAlchemyExecutionJournal",
    "StrategyEvaluator",
]
