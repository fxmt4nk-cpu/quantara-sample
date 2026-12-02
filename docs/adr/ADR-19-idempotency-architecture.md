# ADR-19: Idempotency Architecture & Double-Execution Defense

Status: PROPOSED (Pending DEC-007)
Date: 2026-10-08

## Context

In network-connected trading environments, packet loss, socket resets, HTTP 504 timeouts, and client reconnects frequently cause transmission ambiguities. Resubmitting an order on timeout can lead to catastrophic double-execution (filling twice the intended size). Conversely, failing to track intent identity results in orphan orders at the broker.

## Decision

1. **Composite Deterministic Idempotency Key:**
   Every `OrderIntent` generates a deterministic idempotency key computed over fundamental causal parameters:
   $$\text{idempotency\_key} = \text{sha256}(\text{strategy\_id} + \text{account\_id} + \text{instrument\_id} + \text{bar\_start\_ns} + \text{side} + \text{order\_type})$$
2. **Persistent Intent Deduplication:**
   Before CERBERUS dispatches any request to a broker adapter, the idempotency key is recorded in an ACID persistent table (`trading.active_orders`) with a unique database constraint.
   - If an intent with the same key already exists in states `{CREATED, SUBMITTED, ACKNOWLEDGED, PARTIALLY_FILLED, FILLED}`, the duplicate intent is discarded with an `IdempotencyDuplicateError`.
3. **Client Order ID Binding:**
   The deterministic idempotency key (or a 32-character truncated base32 mapping) is transmitted as the broker's native `client_order_id` (e.g., Coinbase `client_order_id`, Kraken `cl_ord_id`).
4. **Adapter-Level Replay Verification:**
   Broker adapters must enforce that any network retry reuses the exact same `client_order_id`. Broker responses that indicate order already exists trigger state retrieval rather than error creation.

## Consequences

- Network retries and re-entrant signal triggers cannot produce duplicate live orders.
- Internal order tracking maps 1:1 to external broker client identifiers.
