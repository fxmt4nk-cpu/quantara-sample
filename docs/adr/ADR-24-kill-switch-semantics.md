# ADR-24: Kill-Switch Semantics & Formal Emergency State Hierarchy

Status: PROPOSED (Pending DEC-007)
Date: 2026-10-08

## Context

Vaguely defined emergency procedures ("immediately liquidate and halt") often lead to chaotic secondary losses during market stress—e.g., placing aggressive market orders during exchange flash crashes or canceling protective stop-losses.

## Decision

1. **Formal 5-Tier Emergency State Hierarchy:**
   FORTRESS enforces a state machine governing system operational status:
   - **`NORMAL`:** Standard continuous operations. Full order creation permitted.
   - **`WARNING`:** Anomalies detected (e.g., latency spikes, single feed disconnection, UNKNOWN order in progress). New opening orders held; risk-reducing exits permitted.
   - **`NEW_ORDERS_HALTED`:** Risk threshold breached (e.g., daily loss limit, max spread exceeded). All new opening and closing orders blocked. Existing resting limit orders preserved.
   - **`FLATTEN_REQUIRED`:** Catastrophic account drawdown or critical hardware failure. Open orders cancelled immediately; algorithmically unloads open inventory using passive or TWAP clips to avoid market impact.
   - **`EMERGENCY_STOP`:** Total system lockdown. All network transmissions halted immediately. Requires explicit manual human founder authorization to clear.
2. **Deterministic Trigger Authorities:**
   - **Automated Triggers:** FORTRESS triggers `WARNING`, `NEW_ORDERS_HALTED`, or `FLATTEN_REQUIRED` automatically upon deterministic metric violations.
   - **Founder Trigger:** JAY can manually trigger any state down to `EMERGENCY_STOP` via CLI / administrative command.
   - **AI Lockout:** AI agents and discovery processes **CANNOT** trigger, modify, reset, or disable any emergency state.
3. **Structured Recovery Protocol:**
   Transitioning back up the hierarchy (e.g., `EMERGENCY_STOP -> NORMAL`) requires:
   - Verification that root cause is resolved (market stability restored, feeds reconnected).
   - Re-running reconciliation check proving internal and broker states match.
   - Cryptographically signed founder override (`DEC` authorization).

## Consequences

- Prevents reckless market orders during dislocations.
- Establishes a rigorous, deterministic operational response protocol.
