# ADR-26: Execution Journaling & Complete Causal Auditability

Status: PROPOSED (Pending DEC-007)
Date: 2026-10-08

## Context

In complex multi-strategy algorithmic environments, post-mortem analysis of poor performance or anomalous fills often fails because logs are disconnected from market conditions, signals, and risk decisions. Reconstructing "why did the system place this order at this price?" becomes impossible.

## Decision

1. **Unbroken Causal Evidence Chain:**
   Every executed or rejected order is permanently recorded in an unbroken causal sequence:
   $$\text{MarketState} \longrightarrow \text{FeatureContext} \longrightarrow \text{Strategy Decision} \longrightarrow \text{OrderIntent} \longrightarrow \text{Risk Verdict} \longrightarrow \text{Execution Event} \longrightarrow \text{Fill / Recon}$$
2. **Deterministic Foreign Key Linkage:**
   Every record in `trading.executions` binds directly to:
   - `market_state_id`: SHA-256 digest of exact quotes/trades observed.
   - `feature_context_version`: Identity of feature registry and inputs.
   - `intent_id`: UUID of originating `OrderIntent`.
   - `risk_evaluation_id`: UUID of the FORTRESS evaluation record.
   - `reconciliation_id`: UUID of post-trade reconciliation pass.
3. **Integration with Existing Journal Infrastructure:**
   Execution records extend existing Phase 2/4 journal schemas (`journal` and `audit`).
   - Tables are append-only; database triggers prevent `UPDATE` and `DELETE` on all execution audit tables.
   - Any write failure in the journal pipeline halts order submission immediately (fail-closed).

## Consequences

- Absolute auditability: any trade can be replayed and investigated with exact inputs and internal decisions known bit-for-bit.
- Zero orphaned or unexplained trading activity.
