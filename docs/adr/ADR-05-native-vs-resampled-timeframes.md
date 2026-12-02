# ADR-05: Native vs Resampled Timeframes

Status: OPEN

## Decision

Phase 3A does not implement resampling. Native provider timeframes are the default policy until a provider is approved and the resampling semantics are reviewed.

## Policy

- The contract accepts canonical timeframes as explicit intervals.
- Resampling is deferred and not implemented in Phase 3A.
- Native provider frames remain the baseline for historical replay.
- Any derived bars must be versioned separately in a later phase once provider evidence is available.

## Why open

Provider-native versus resampled behavior depends on vendor evidence, including calendar semantics, historical completeness, and correction behavior. Without a selected provider, the project cannot safely lock the resample policy.

## Related artifacts

- [ADR-04 Time and Calendar Semantics](./ADR-04-time-and-calendar-semantics.md)
- [Phase 3 market-data specification](../phases/PHASE_3_MARKET_DATA_ENGINE_SPEC.md)
