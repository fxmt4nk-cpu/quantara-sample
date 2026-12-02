# ADR-04: Time and Calendar Semantics

Status: APPROVED

## Decision

Phase 3A uses UTC for normalized market records and requires timezone-aware timestamps. All canonical market-data records use UTC-normalized event and availability times.

## Rules

- UTC is the canonical normalization layer for all market-data records.
- Timestamps are timezone-aware and must not be naive.
- Event time is the instant the market event occurred.
- Provider timestamp is preserved as source metadata when available.
- Availability time is when the data became available to the system.
- Ingestion time is when the data was received into the pipeline.
- Processing time is when a normalization or validation step completed.
- Half-open candle intervals use the `[start, end)` rule.
- Supported canonical intervals are M1, M5, M15, M30, H1, H4, and D1.
- D1 is not assumed to be UTC midnight-to-midnight; it depends on the effective calendar/session rule for the instrument.
- FX sessions and daylight-saving transitions must be explicitly versioned and held in the instrument or contract specification, not implicitly inferred.

## Notes

No calendar provider is selected in this phase. The contract is explicit: timestamps are normalized to UTC, and calendar/session semantics remain versioned and provider-aware when needed.

## Related artifacts

- [ADR-05 Native vs Resampled Timeframes](./ADR-05-native-vs-resampled-timeframes.md)
- [Phase 3 market-data specification](../phases/PHASE_3_MARKET_DATA_ENGINE_SPEC.md)
