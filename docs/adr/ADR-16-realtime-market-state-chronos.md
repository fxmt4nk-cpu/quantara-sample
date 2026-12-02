# ADR-16: Real-Time Market-State Architecture (CHRONOS)

Status: PROPOSED (Pending DEC-007)
Date: 2026-10-08

## Context

Phase 5 operated on immutable historical Parquet datasets with pinned manifest digests and offline `feature_context` slices. Phase 6 requires real-time streaming market data via WebSockets (L1 quotes, trades, and optional L2 order books) to drive continuous paper execution.

Converting raw streaming socket messages directly into trading signals creates temporal skew, silent data corruption, duplicate execution, and un-reconstructable trade histories.

## Decision

1. **CHRONOS Pipeline Decomposition:**
   CHRONOS processes streaming market data through a strict, unidirectional pipeline:
   ```
   WebSocket Feed -> Transport -> Parser -> Quality Guards -> MarketState Materializer -> FeatureContext Generator
   ```
2. **Quality Guards & Deterministic Handling:**
   Every event undergoes sequence verification, monotonic timestamp checks, duplicate suppression (via `(source, sequence_id)`), and gap detection. Gaps or out-of-order deliveries transition the feed to `DEGRADED` or `DISCONNECTED`.
3. **Canonical `MarketState` Representation:**
   Decisions never inspect raw network payloads. All components observe an immutable, content-addressed `MarketState` snapshot:
   - `market_state_id`: SHA-256 digest of normalized book/trade state and provenance.
   - `instrument_id`: UUID referencing canonical instrument definition (`ADR-03`).
   - `event_timestamp`, `received_timestamp`: Microsecond UTC timestamps.
   - `sequence_number`: Monotonic source sequence.
   - `data_quality`: Categorical flag (`PRISTINE`, `STALE`, `GAP_DETECTED`, `UNSYNCHRONIZED`).
   - `freshness_ns`: Age relative to local monotonic clock.
4. **Fail-Closed Staleness Policy:**
   If `freshness_ns > max_stale_tolerance_ns` or `data_quality != PRISTINE`, FORTRESS blocks all new order creation and invalidates in-flight order intent generation.

## Consequences

- Real-time trading decisions are 100% causal and bound to concrete `MarketState` snapshots.
- Socket reconnects or bursts never bypass sequencing or quality gates.
- Memory usage is bounded by fixed-ring buffers for book updates.
