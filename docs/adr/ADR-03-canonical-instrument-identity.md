# ADR-03: Canonical Instrument Identity

Status: APPROVED

## Decision

Canonical identities are internal UUIDs, not provider symbols.

The canonical instrument identity model for Phase 3A is:

- `instrument_id`: stable UUID for the canonical instrument
- `specification_id`: stable UUID for the effective-dated product specification
- `product_type`: forex, crypto, future, index, or unknown
- `base`: base currency or asset symbol
- `quote`: quote currency or asset symbol
- `venue`: venue or product scope label
- `effective_start` / `effective_end`: effective-date range for mappings and specification validity
- `mapping semantics`: provider aliases map to the canonical identity; provider symbols remain source metadata only

## Requirements

- Provider symbols must never become the canonical identity.
- Venue-scoped products remain distinct from consolidated products.
- Spot, perpetual, and future instruments are distinct product classes even when the base/quote pair is similar.
- Future NSE/BSE instruments must use the same identity pattern once the market universe expands.

## Examples

- EUR/USD spot (forex, OTC or venue-scoped feed)
- BTC/USD spot (crypto, venue-scoped if needed)
- ETH/USD spot (crypto, venue-scoped if needed)
- perpetual or derivative instrument (future or contract-specific product type)

## Relationship to mappings

Provider mappings are effective-dated aliases. They preserve historical provenance without making the provider alias the identity. This supports later relisting, venue changes, and product specification updates without breaking the canonical identity contract.

## Related artifacts

- [ADR-02 Initial Market Universe](./ADR-02-initial-market-universe.md)
- [Phase 3 market-data specification](../phases/PHASE_3_MARKET_DATA_ENGINE_SPEC.md)
