"""Quantara Alpha Factory core orchestration package (Phase 5, ADR-13, ADR-18)."""

from __future__ import annotations

from quantara.factory.cycle import AlphaFactoryCycleRunner, verify_bit_for_bit_replay
from quantara.factory.lifecycle import (
    LifecycleDecision,
    LifecyclePolicyConfig,
    StrategyBaselineMetrics,
    StrategyHealthStatus,
    StrategyLifecycleMonitor,
    StrategyRealizedMetrics,
    validate_strategy_allowed,
)
from quantara.factory.network_guard import (
    FORBIDDEN_BROKER_ENV_VARS,
    FORBIDDEN_DESTINATION_IPS,
    FORBIDDEN_DESTINATION_PORTS,
    NetworkEgressPolicy,
    assert_clean_worker_environment,
)
from quantara.factory.types import (
    CandidateCard,
    FactoryCycleConfig,
    FactoryCycleOutput,
    JobStatus,
    ResearchJob,
    ResearchScopeManifest,
)
from quantara.factory.worker import (
    AlphaFactoryWorker,
    JobLeaseManager,
    KillSwitch,
    MemoryWatchdog,
)

__all__ = [
    "AlphaFactoryCycleRunner",
    "AlphaFactoryWorker",
    "CandidateCard",
    "FORBIDDEN_BROKER_ENV_VARS",
    "FORBIDDEN_DESTINATION_IPS",
    "FORBIDDEN_DESTINATION_PORTS",
    "FactoryCycleConfig",
    "FactoryCycleOutput",
    "JobLeaseManager",
    "JobStatus",
    "KillSwitch",
    "LifecycleDecision",
    "LifecyclePolicyConfig",
    "MemoryWatchdog",
    "NetworkEgressPolicy",
    "ResearchJob",
    "ResearchScopeManifest",
    "StrategyBaselineMetrics",
    "StrategyHealthStatus",
    "StrategyLifecycleMonitor",
    "StrategyRealizedMetrics",
    "assert_clean_worker_environment",
    "validate_strategy_allowed",
    "verify_bit_for_bit_replay",
]
