# ADR-07: Raw Data Retention

Status: APPROVED

## Decision

Raw data retention is a policy decision that must follow source licensing evidence. The architecture does not assume that archival is legally permitted.

## Canonical policy

- Raw payload retention is allowed only when the source license, contract, and operational review allow it.
- If retention is prohibited, the system stores only the allowed metadata and a checksum or object reference.
- Raw payloads must be preserved under immutable-object semantics when permitted.
- Provenance must retain source, request, checksum, and retention metadata.
- The default Phase 3A design is conservative: preserve only the minimal permitted evidence and avoid storing vendor secrets.

## Operational rule

The data pipeline must not infer legal retention from convenience or cost. A later provider integration must validate the exact raw-data retention policy before any archival implementation is enabled.

## Related artifacts

- [ADR-01 Historical Market Data Provider](./ADR-01-historical-market-data-provider.md)
- [Phase 3 market-data specification](../phases/PHASE_3_MARKET_DATA_ENGINE_SPEC.md)
