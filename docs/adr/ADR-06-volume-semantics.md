# ADR-06: Volume Semantics

Status: APPROVED

## Decision

Volume is always explicit and provider-neutral. Incompatible units are never combined.

## Canonical policy

- Forex: use quote volume or provider-defined volume when published, but never mix it with base volume unless the data specification explicitly declares that conversion.
- Crypto: use base volume for asset-denominated contracts where relevant, and quote volume where the source explicitly reports quote-denominated quantity.
- Tick volume remains a distinct semantic and is never treated as base or quote volume without explicit conversion.
- Contract volume applies only where the product contract size is explicit.
- Provider-defined volume remains a source attribute and is never silently merged into canonical volume fields unless the contract says so.

## Architectural rule

Canonical records must preserve the volume unit. A `Decimal` value without an explicit unit is not a valid normalized market fact.

## Related artifacts

- [Phase 3 market-data specification](../phases/PHASE_3_MARKET_DATA_ENGINE_SPEC.md)
