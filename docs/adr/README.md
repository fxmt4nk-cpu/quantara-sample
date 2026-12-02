# ADR Index (Phases 3A through 8)

This directory records the authoritative Architectural Decision Records (ADRs) governing Quantara.
- ADR-01–07: Phase 3A provider-neutral historical market-data contracts.
- ADR-08–10: Phase 4 research-scaffolding decisions.
- ADR-11–15: Phase 5 strategy discovery, backtesting, and validation decisions.
- ADR-16–27: Phase 6 trading core, risk engine, and paper validation decisions.
- ADR-28–31: Phase 7 & 8 live broker integration, credentials vault, alerting, and hard drawdown policies.

- [ADR-01 Historical Market Data Provider](./ADR-01-historical-market-data-provider.md)
- [ADR-02 Initial Market Universe](./ADR-02-initial-market-universe.md)
- [ADR-03 Canonical Instrument Identity](./ADR-03-canonical-instrument-identity.md)
- [ADR-04 Time and Calendar Semantics](./ADR-04-time-and-calendar-semantics.md)
- [ADR-05 Native vs Resampled Timeframes](./ADR-05-native-vs-resampled-timeframes.md)
- [ADR-06 Volume Semantics](./ADR-06-volume-semantics.md)
- [ADR-07 Raw Data Retention](./ADR-07-raw-data-retention.md)
- [ADR-08 Experiment Metrics](./ADR-08-experiment-metrics.md)
- [ADR-09 Quarantine Event Journal Payload](./ADR-09-quarantine-journal.md)
- [ADR-10 Research Schema and Role Isolation](./ADR-10-research-isolation.md)
- [ADR-11 Strategy Representation as Canonical JSON](./ADR-11-strategy-representation-canonical-json.md)
- [ADR-12 Numerical Policy: Exact Decimal Money Path with Float64 Inference](./ADR-12-numerical-policy-exact-decimal-float-inference.md)
- [ADR-13 Validation Partitioning, Sealed Holdout Lifecycle & Search Space Multiplicity](./ADR-13-validation-partitioning-sealed-holdout-multiplicity.md)
- [ADR-14 Execution Realism: Dimensional Slippage, Volume Participation & CostModel](./ADR-14-execution-realism-slippage-volume-costmodel.md)
- [ADR-15 Security Boundaries and Role Separation](./ADR-15-security-boundaries-role-separation.md)
- [ADR-16 Real-Time Market-State Architecture (CHRONOS)](./ADR-16-realtime-market-state-chronos.md)
- [ADR-17 Canonical OrderIntent Contract & Boundary](./ADR-17-canonical-order-intent.md)
- [ADR-18 Deterministic Risk Authority (FORTRESS) & AI Lockout](./ADR-18-deterministic-risk-authority-fortress.md)
- [ADR-19 Idempotency Architecture & Double-Execution Defense](./ADR-19-idempotency-architecture.md)
- [ADR-20 UNKNOWN State Management & Active Reconciliation Semantics](./ADR-20-unknown-state-reconciliation.md)
- [ADR-21 Paper Execution Realism & Execution Model Inheritance](./ADR-21-paper-execution-realism.md)
- [ADR-22 Phase 5 / Phase 6 Feature Context Parity Invariant](./ADR-22-feature-context-parity.md)
- [ADR-23 Account, Credential, and Role Isolation (quantara_trade)](./ADR-23-account-role-isolation.md)
- [ADR-24 Kill-Switch Semantics & Formal Emergency State Hierarchy](./ADR-24-kill-switch-semantics.md)
- [ADR-25 Broker Adapter Abstraction & Provider Neutrality](./ADR-25-broker-adapter-abstraction.md)
- [ADR-26 Execution Journaling & Complete Causal Auditability](./ADR-26-execution-journaling-causality.md)
- [ADR-27 Execution Drift Detection & Automated Suspension Policy](./ADR-27-execution-drift-detection.md)

- [ADR-28 Live Broker Integration](./ADR-28-live-broker-integration.md)
- [ADR-29 Live Credentials Vault](./ADR-29-live-credentials-vault.md)
- [ADR-30 Telegram Alerting](./ADR-30-telegram-alerting.md)
- [ADR-31 Hard Drawdown Policy (FORTRESS)](./ADR-31-hard-drawdown-policy.md)

These decisions establish the stable contracts that later stages build on.
