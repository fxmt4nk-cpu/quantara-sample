# ADR-09: Quarantine Event Journal Payload

Status: ACCEPTED
Approved: 2026-10-06 by JAY (Founder/CEO)

## Decision

Quarantine events resulting from verification failures (`QuarantineEvidence` in `quantara.replay`) are persisted as append-only audit entries in the existing `journal.records` table without creating any new table or requiring new migrations:

```sql
-- Existing table in schema 0001
INSERT INTO journal.records (
    record_type,
    idempotency_key,
    event_time,
    availability_time,
    schema_version_id,
    correction_of_id,
    details
) VALUES (
    'quarantine',
    :idempotency_key,
    :event_time,
    :availability_time,
    :schema_version_id,
    :correction_of_id,
    :details
);
```

### Frozen Payload Contract

The `details` JSONB column stores the complete evidence contract produced by `quantara.research.gates.quarantine_record` (`src/quantara/research/gates.py`):

```json
{
  "run_id": "string",
  "shard_key": "string",
  "expected": "string (64-char hex or expected version)",
  "actual": "string | null (64-char hex or actual version)",
  "expected_version": "string | null",
  "actual_version": "string | null",
  "mismatch_kind": "hash | version",
  "supersedes_manifest_id": "string | null"
}
```

### Idempotency Derivation

The `idempotency_key` is calculated via JSON structural encoding matching `quantara.research.gates.quarantine_record`:

```python
identity = json.dumps(
    [
        "quarantine",
        run_id.strip(),
        evidence.shard_key,
        evidence.expected_hash,
        evidence.actual_hash or "",
        evidence.expected_version or "",
        evidence.actual_version or "",
    ],
    separators=(",", ":"),
    ensure_ascii=False,
)
idempotency_key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
```

- **Structural Encoding**: Field boundaries are preserved via JSON array serialization, avoiding delimiter collision attacks possible with colon-separated string concatenation (`:`).
- **Retry Collapse**: `event_time` is intentionally excluded from the hash payload. If persistence of the same quarantine event is retried across attempts, it produces an identical `idempotency_key`, collapsing onto the existing row via `ON CONFLICT (idempotency_key) DO NOTHING` rather than duplicating records.

### Column Population Rules for `journal.records`

The NOT NULL columns of `journal.records` (`0001_initial_data_foundation.py:318-333`) are populated as follows:
- `record_type`: Literal `'quarantine'`.
- `idempotency_key`: 64-character lowercase SHA-256 hex digest derived above.
- `event_time`: Timezone-aware UTC datetime passed by the verification runner indicating when the corruption was discovered.
- `availability_time`: Set equal to `event_time` (the point-in-time at which the quarantine evidence was generated and became available to downstream queries).
- `schema_version_id`: UUID resolved from `system.schema_versions` for domain `'journal'`, version `'quarantine.v1'`.
- `correction_of_id`: `NULL` on initial insert; set to existing journal record UUID if explicitly correcting an earlier quarantine decision.
- `details`: The JSONB payload described above.

## Why

Phase 4 ruling R4: corruption and tamper evidence must survive process termination for reconciliation (per Phase 0 failure doctrine: preserve evidence, reconcile, alert). Storing into `journal.records` reuses the audited, append-only journal (`REVOKE UPDATE, DELETE ON journal.records FROM quantara_app`) without schema changes.

## Constraints & Separation of Concerns

- **Replay Stays Read-Only**: The `PinnedReader` and `verify_chain` replay components are strictly read-only and never write to the journal directly. Journal insertion is invoked explicitly by reconciliation / pipeline controllers.
- **Fail-Closed Gate**: Quarantined shards fail closed; unverified manifests cannot be replayed unless explicitly superseded via `supersedes_manifest_id`.
- **Review Gate**: Requires ARES approval and explicit founder (JAY) sign-off before writer integration is promoted.
