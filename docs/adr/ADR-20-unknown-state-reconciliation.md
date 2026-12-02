# ADR-20: UNKNOWN State Management & Active Reconciliation Semantics

Status: PROPOSED (Pending DEC-007)
Date: 2026-10-08

## Context

When an order submission request times out, drops connection, or returns an HTTP 5xx error, the client cannot know whether the broker processed the order or dropped it. Treating this as a failure and retrying risks double execution. Treating it as successful risks silent non-execution and strategy de-synchronization.

## Decision

1. **`UNKNOWN` as a First-Class State:**
   The CERBERUS state machine includes `UNKNOWN` as an authoritative, first-class state. Any network or socket ambiguity immediately transitions an order to `UNKNOWN`.
2. **Immediate Risk Freeze on UNKNOWN:**
   When any order enters `UNKNOWN`:
   - All subsequent `OrderIntent` submissions for the affected strategy and account are immediately paused.
   - The system is placed into `WARNING` status.
3. **Active Out-of-Band Reconciliation Protocol:**
   CERBERUS launches an isolated reconciliation probe against the broker's REST endpoint querying specifically by `client_order_id`:
   - **Case A (Order Found):** Retrieve true broker status (`OPEN`, `FILLED`, `REJECTED`). Update internal state machine accordingly and reconcile fills. Unfreeze risk.
   - **Case B (Order Definitely Not Found):** If the broker authoritatively returns 404 / NOT_FOUND after a grace period ($T_{\text{grace}} \ge 5.0\text{ s}$), transition the internal order to `CANCELLED_UNKNOWN`. Allow retry if strategy signal remains valid.
   - **Case C (Broker Endpoint Unresponsive):** If repeated REST queries fail or return continued 5xx errors for $> 30\text{ seconds}$, transition to `EMERGENCY_STOP`, alert operations, and require human/system manual intervention.
4. **Zero Silent Overwriting:**
   Discrepancies discovered during reconciliation are written to the audit log as `ReconciliationEvent` records and never silently overwritten.

## Consequences

- Eliminates phantom positions and unacknowledged execution risks.
- Provides a provable, deterministic recovery path during exchange infrastructure outages.
