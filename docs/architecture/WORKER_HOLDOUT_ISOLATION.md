# Worker Holdout Isolation — ADR-15 Compliance

**Code status:** A PostgreSQL worker console entrypoint is available; database execution remains unverified here.  
**Date:** 2026-11-07  
**Context:** PostgreSQL worker durability with cryptographic holdout protection

---

## Problem

`AlphaFactoryWorker.process_one_job()` previously called `run_cycle()` with `job.sealed_holdout_candles`, but the PostgreSQL persistence layer (`PostgresJobLeaseManager`) intentionally returns empty holdout candles per ADR-15. This created a non-runnable worker path that would fail or loop.

**Core Conflict:**
- Worker needs to execute durable, restartable research cycles
- ADR-15 requires holdout data never be exposed to worker-accessible persistence
- Prior `run_cycle()` API required `sealed_holdout_candles` as mandatory parameter

---

## Solution

### 1. Optional Holdout Evaluation in `run_cycle()`

**File:** `src/quantara/factory/cycle.py`

```python
def run_cycle(
    self,
    scope: ResearchScopeManifest,
    hypothesis: HypothesisRegistration,
    config: FactoryCycleConfig,
    train_and_val_candles: Sequence[NormalizedCandle],
    sealed_holdout_candles: Sequence[NormalizedCandle] | None = None,  # Made optional
    instrument: InstrumentSpecification | None = None,
    search_space: SearchSpace | None = None,
    llm_config: LLMModelConfig | None = None,
    instrument_validation_data: Mapping[...] | None = None,
) -> FactoryCycleOutput:
```

**Changes:**
- `sealed_holdout_candles` now optional (`None` or empty list)
- `instrument` made optional with runtime validation (raises `ValueError` if `None`)
- When holdout candles are absent/empty, the cycle runs without holdout promotion; the worker does not retrieve or persist holdout candles
- WFO validation executes normally; holdout evaluation skipped
- `CandidateCard` emitted with `holdout_trades=0`, `holdout_sharpe=Decimal("0")`

### 2. Worker Executes WFO Only

**File:** `src/quantara/factory/worker.py`

```python
future = executor.submit(
    self.cycle_runner.run_cycle,
    scope=job.scope,
    hypothesis=job.hypothesis,
    config=job.config,
    train_and_val_candles=job.train_and_val_candles,
    sealed_holdout_candles=None,  # ADR-15: Holdout data excluded
    instrument=job.instrument,
    search_space=job.search_space,
)
```

**Worker Path:**
1. Acquires lease from `PostgresJobLeaseManager`
2. Receives `ResearchJob` with `sealed_holdout_candles=[]` (empty per ADR-15)
3. Passes `None` to `run_cycle()`, explicitly signaling no holdout evaluation
4. Executes full WFO validation (SENTINEL gates A/B)
5. Completes with `cycle_id` reference in `FactoryCycleOutput`

### 3. Holdout Evaluation Delegation

**Separate JUDGE Service Invocation Required:**

```python
# After worker completes WFO cycle
output: FactoryCycleOutput = worker.process_one_job()

# Separately invoke JUDGE enclave for holdout evaluation
enclave = HoldoutEnclaveService(
    ticket_issuer=ticket_issuer,
    holdout_store={partition_epoch: actual_holdout_candles},
    signing_key=judge_key,
    key_id=judge_key_id,
)

ticket = ticket_issuer.issue_ticket(...)
proof = enclave.evaluate_holdout(
    ticket=ticket,
    spec=output.compiled_spec,
    instrument=job.instrument,
)
```

**Enclave Service:**
- Maintains holdout candles in isolated memory/encrypted storage
- Issues single-use tickets for holdout evaluation
- Burns ticket after use (prevents replays)
- Emits cryptographically signed `HoldoutEvaluationProof`

---

## Persistence Layer Behavior

**File:** `src/quantara/factory/persistence.py`

### Job Submission
```python
def serialize_research_job_for_worker(job: ResearchJob) -> dict:
    # Holdout metadata persisted for verification
    holdout_metadata = {
        "candle_count": len(job.sealed_holdout_candles),
        "partition_epoch": job.config.partition_epoch,
    }
    # CRITICAL: Holdout candles NOT included in serialized dict
```

### Lease Acquisition
```python
def acquire_lease(...) -> tuple[ResearchJob, UUID] | None:
    # Reconstructs job from database row
    job = _deserialize_partial_job(row, key_provider)
    # Returns job with sealed_holdout_candles=[] (empty)
    return job, lease_token
```

### Completion
```python
def complete_job(..., result: FactoryCycleOutput) -> None:
    # Persists a versioned factory-cycle-summary/v1 record, not FactoryCycleOutput
    # get_cycle_result_metadata() recovers that summary for reporting, not rehydration
```

---

## ADR-15 Compliance Guarantees

| Requirement | Implementation |
|------------|----------------|
| **No holdout in worker DB** | `serialize_research_job_for_worker()` excludes candles; only metadata persisted |
| **No holdout in worker memory** | `_deserialize_partial_job()` returns empty list; worker receives `sealed_holdout_candles=[]` |
| **Runtime key injection** | `KeyProvider` injects signing keys at lease acquisition; keys never persisted |
| **Holdout execution isolation** | Worker calls `run_cycle(sealed_holdout_candles=None)`; enclave service invoked separately |
| **Single-use tickets** | `HoldoutTicketIssuer` burns ticket after evaluation; replay prevention |
| **Cryptographic proof** | `HoldoutEvaluationProof` HMAC-SHA256 signed; verification via `verify_enclave_proof()` |

---

## Test Coverage

### Fast Unit Tests (No DB)
**File:** `tests/test_worker_persistence_integration.py`

- `test_run_cycle_requires_instrument_parameter` — validates runtime check
- `test_worker_executes_wfo_without_holdout_data` — full worker↔cycle integration (marked `@pytest.mark.slow`)
- `test_run_cycle_with_none_holdout_candles` — explicit `None` handling
- `test_run_cycle_with_empty_holdout_candles` — empty list handling

### Database Integration Tests
**File:** `tests/test_factory_persistence.py`

Require `QUANTARA_TEST_DATABASE_URL`:
- `test_submit_job_excludes_holdout_candles` — DB storage verification
- `test_acquire_lease_returns_job_with_runtime_keys` — key injection
- `test_complete_job_accepts_factory_cycle_output` — completion path

---

## Migration Review

Migration `0013_alpha_factory_worker_durability.py` stores only training candles and holdout metadata. Its application-role grants are limited to job submission, lifecycle-column updates, result insertion, and result metadata reads. The migration has not been applied or verified against PostgreSQL in this task.

## Runtime Integration Blocker

`quantara-factory-worker` is the runnable console entrypoint backed by `create_durable_worker()`. It requires `QUANTARA_DATABASE_URL`, research/JUDGE key environment variables, and migration `0013`. Worker leases transition durably from `ACQUIRED` to `RUNNING`; heartbeats renew active, unexpired leases during execution. Timeout jobs are marked terminal before return because Python worker threads cannot be safely terminated, and the worker stops accepting jobs after a timeout or lost lease.

The result recovery contract is intentionally narrowed: `factory.cycle_results.output_manifest` stores `factory-cycle-summary/v1`, not a serialized `FactoryCycleOutput`. `get_cycle_result_metadata()` recovers summary metadata only; full output rehydration is not supported.

---

## Limitations & Future Work

### Current Limitations
1. **Manual Holdout Invocation:** JUDGE enclave service must be explicitly invoked after worker completion
2. **Two-Phase Completion:** WFO results and holdout proof stored separately
3. **No Automatic Retry:** Holdout failures require manual resubmission

### Planned Improvements
1. **Orchestrator Service:** Coordinates worker WFO + automatic enclave invocation
2. **Result Aggregation:** Single durably stored record combining WFO + holdout
3. **Enclave Health Checks:** Monitor ticket issuer and holdout store availability

---

## References

- **ADR-13:** Validation Partitioning and Sealed Holdout (`docs/adr/ADR-13-validation-partitioning-sealed-holdout-multiplicity.md`)
- **ADR-15:** Cryptographic Holdout Enclave (referenced but file not present)
- **Worker Implementation:** `src/quantara/factory/worker.py:279-293`
- **Cycle Runner:** `src/quantara/factory/cycle.py:101-432`
- **Persistence:** `src/quantara/factory/persistence.py:90-412`
- **Enclave Service:** `src/quantara/judge/enclave.py:91-247`
