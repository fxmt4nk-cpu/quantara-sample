# ADR-08: Experiment Metrics Table

Status: ACCEPTED
Approved: 2026-10-06 by JAY (Founder/CEO)

## Decision

Run metrics live in a dedicated, normalized `experiments.experiment_metrics` table:

```sql
CREATE TABLE experiments.experiment_metrics (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    experiment_id UUID NOT NULL REFERENCES experiments.experiments(id),
    metric_name TEXT NOT NULL,
    metric_value NUMERIC(38,18) NOT NULL,
    tolerance NUMERIC(38,18) NOT NULL,
    correction_of_id UUID REFERENCES experiments.experiment_metrics(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (length(trim(metric_name)) > 0),
    CHECK (metric_value <> 'NaN'),
    CHECK (tolerance >= 0 AND tolerance <> 'NaN')
);

CREATE INDEX ix_experiment_metrics_experiment
    ON experiments.experiment_metrics (experiment_id, metric_name);

REVOKE UPDATE, DELETE ON experiments.experiment_metrics FROM quantara_app;
```

Replay tolerance is strictly **absolute** (`abs(actual - expected) <= tolerance`) with no DEFAULT; exact matches must declare `tolerance = 0`.

## Why

Phase 4 ruling R7: the promotion/JUDGE gate must query and compare metrics with typed tolerances. JSONB blobs cannot be reliably verified or compared by gate SQL queries.

Using `NUMERIC(38,18)` guarantees exact representation matching the Python `Decimal` contract in `quantara.research.runlog` without IEEE 754 float rounding drift.

## Constraints & Security

- **Strict Append-Only**: Unlike `experiments.experiments` (which is mutable by design for execution state transitions: `status`, `started_at`, `completed_at`), `experiments.experiment_metrics` is strictly append-only. `UPDATE` and `DELETE` are explicitly revoked from `quantara_app`.
- **Corrections**: Corrections insert a new row referencing `correction_of_id`. Because corrections exist, there is no bare `UNIQUE (experiment_id, metric_name)` constraint.
- **PostgreSQL NaN Rejection**: PostgreSQL `NUMERIC` permits `'NaN'` and sorts it above all numbers. `CHECK (metric_value <> 'NaN')` and `CHECK (tolerance >= 0 AND tolerance <> 'NaN')` prevent silent fail-open validation.
- **RunRecord Mapping**: A research `RunRecord` carries a SHA-256 fingerprint and multiple `data_version_ids`. The current `experiments.experiments` table requires `strategy_version_id` and a single `dataset_manifest_id`, and currently lacks a `fingerprint` column. A subsequent schema ADR (covering the follow-up from ARES P4-1 Issue 3) will add `fingerprint CHAR(64)` and many-to-many manifest linkage to `experiments.experiments`. For test fixtures, experiments are seeded with synthetic UUIDs.
- **Migration Gate**: No migration is written until this ADR receives ARES review and explicit founder (JAY) approval.
