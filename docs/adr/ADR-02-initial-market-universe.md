# ADR-02: Initial Market Universe

Status: APPROVED

## Decision

The initial Phase 3A market universe is limited to:

- Forex: major liquid pairs only
- Crypto: BTC/USD and ETH/USD only

This intentionally excludes NSE/BSE instruments for Phase 3A.

## Exact initial universe

### Forex

- EUR/USD
- GBP/USD
- USD/JPY
- USD/CHF
- AUD/USD
- NZD/USD
- USD/CAD

These are the canonical major/liquid FX pairs in the initial design. The system does not silently merge venue-specific feeds or OTC aliases into the same canonical identity; venue remains explicit in identity semantics.

### Crypto

- BTC/USD
- ETH/USD

The crypto universe is intentionally limited to the largest spot products. Any venue-specific or exchange-scoped variant is modeled as a distinct canonical instrument mapping rather than as a generic BTC/USD symbol.

## Dependency

The exact provider choice is intentionally deferred by ADR-01. This ADR is valid for a provider-neutral contract layer, but a future provider adapter must validate whether the chosen provider exposes the required majors and BTC/ETH spot coverage in a way that respects the contract.

## Related artifacts

- [ADR-01 Historical Market Data Provider](./ADR-01-historical-market-data-provider.md)
- [ADR-03 Canonical Instrument Identity](./ADR-03-canonical-instrument-identity.md)
