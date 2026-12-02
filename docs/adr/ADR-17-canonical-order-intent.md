# ADR-17: Canonical OrderIntent Contract & Boundary

Status: PROPOSED (Pending DEC-007)
Date: 2026-10-08

## Context

Phase 5 strategies generated internal `Order` events inside an isolated in-memory simulator. In Phase 6, strategy signals must pass through risk firewalls and execution gateways to communicate with paper brokers. If trading strategies or AI agents are permitted to construct broker-specific requests or bypass risk inspection, the system is exposed to rogue trading, catastrophic over-allocation, and credential exfiltration.

## Decision

1. **Unilateral `OrderIntent` Schema:**
   Strategies and signal evaluators emit strictly declarative `OrderIntent` data records:
   - `intent_id`: UUIDv4 unique identifier.
   - `strategy_id`: UUID of the promoted Phase 5 strategy.
   - `strategy_version`: Canonical fingerprint (`structure_hash:params_hash`).
   - `account_id`: UUID of the designated isolated Paper Account.
   - `instrument_id`: Target instrument UUID.
   - `side`: `OrderSide.BUY` or `OrderSide.SELL`.
   - `order_type`: `OrderType.LIMIT` or `OrderType.MARKET`.
   - `quantity`: Exact `Decimal` adhering to `quantity_step` and `min_quantity`.
   - `limit_price`: Exact `Decimal` adhering to `tick_size` (mandatory for LIMIT).
   - `time_in_force`: `TimeInForce.GTC`, `IOC`, or `FOK`.
   - `signal_timestamp`: UTC timestamp of bar close or signal trigger.
   - `market_state_id`: SHA-256 digest of the triggering `MarketState`.
   - `feature_context_version`: Version string of feature engine generating inputs.
   - `idempotency_key`: Deterministic cryptographic key (`sha256(strategy_id + instrument_id + bar_start_ns + side)`).
2. **Strict Architectural Gateway Barrier:**
   Strategies **never** call broker APIs, network sockets, or execution gateways directly.
   ```
   Strategy Engine -> OrderIntent -> FORTRESS (Risk Engine) -> ApprovedOrderIntent -> CERBERUS (Gateway) -> Broker Adapter
   ```
3. **Immutability & Zero Mutation:**
   Once generated, an `OrderIntent` is append-only and cannot be altered. If modified in transit, cryptographic signature checks fail closed.

## Consequences

- No strategy or AI model can construct or dispatch broker payloads.
- All order generation is fully traced to the specific `MarketState` and `FeatureContext` that caused it.
