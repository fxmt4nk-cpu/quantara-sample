# ADR-01: Historical Market Data Provider

Status: OPEN (conditional-technical-pass, legal-pending)

## Founder ruling (2026-10-05, under Atlas guidance)

Founder JAY grants written permission for: local test backfill on
`phase-3-market-data` and code-only merge to `master` (no data blobs).
Excluded: live trading, production credentials, paid datasets beyond free-tier
test samples, redistribution/resale, commercial deployment reliance on
Coinbase/Kraken data. Founder authorization does not override provider ToS.
ADR-01 closes only on written provider confirmation of retention and
commercial rights (see due-diligence CONFIRMATION REQUIRED items).

## Decision

No historical market-data provider is approved for Phase 3A. The project remains provider-neutral and accepts only provider-agnostic canonical contracts until a licensed, reviewed provider is selected.

## Why this is the safe decision

The architecture specification for Phase 3 explicitly forbids connecting to external market-data providers, adding a broker integration, or implementing live ingestion. In this Phase 3A boundary, the system must establish canonical contracts and ADRs without locking into a provider-specific dependency.

The actual provider selection requires evidence on licensing, historical coverage, corrections, reproducibility, rate limits, retention rights, and operational reliability. Those facts are not available in this repository and cannot be safely inferred without a contract review and a legal/operations check.

## Candidate comparison

The following categories must be evaluated when a vendor is later approved. They are not a recommendation or a selection.

| Category | Minimum evidence required | Status in Phase 3A |
|---|---|---|
| Forex historical coverage | Pair coverage, quality, and contract semantics | Pending provider review |
| BTC/ETH historical coverage | Spot and venue semantics, corrections, and restatement policy | Pending provider review |
| Historical depth | Sample windows, tick/candle availability, and completeness | Pending provider review |
| OHLCV availability | Native bar fidelity and time granularity | Pending provider review |
| Bid/ask availability | Quote coverage and timestamp semantics | Pending provider review |
| Timestamp quality | timezone assignment, event time vs provider time, revisions | Pending provider review |
| Timezone semantics | UTC normalization and session rules | Pending provider review |
| Corrections and revisions | Restatement policy and historical identity | Pending provider review |
| API limits and reliability | Rate limits, outages, and pagination behavior | Pending provider review |
| Reproducibility | Deterministic backfill and versioning | Pending provider review |
| Cost and licensing | Commercial-use rights and redistribution | Pending provider review |
| Raw-data retention rights | archival and re-distribution rights | Pending provider review |
| Future expansion | support for future market scope | Pending provider review |

## Consequence

Phase 3A intentionally keeps the canonical contracts provider-neutral and leaves the implementation policy for a chosen vendor to a later phase.

Evidence missing before approval:

- signed or documented licensing terms for market-data redistribution and archival
- verified historical coverage for the exact Phase 3 universe
- correction/revision policy and source precedence rules
- reliability and rate-limit evidence for backfills and replay
- reproducible fixture samples that match contract expectations

## Related artifacts

- [Phase 3 specification](../phases/PHASE_3_MARKET_DATA_ENGINE_SPEC.md)
- [Phase 2 data foundation](../phases/PHASE_2_DATA_FOUNDATION.md)
