# Quantara Alpha Factory Implementation Plan

**Document Version:** 2.0.0-AUTHORITATIVE  
**Status:** Conditionally Approved for Stage 0 & Offline Stage 1 Only  
**Authors:** Founder JAY, ATLAS, SENTINEL, FORGE, JUDGE, PROMETHEUS  
**Live Safety Contract:** ZERO impact, ZERO network exposure, and ZERO compute contention with live trading soak on `[LIVE_GATEWAY_NODE]`

---

# 1. Final Architecture Decisions

These decisions are fixed prior to implementation:

1. **Separate governance gates from strategy states**:
   - Governance gates control what the system is allowed to do (`ARCHITECTURE_FROZEN`, `PROTOTYPE_APPROVED`, etc.).
   - Strategy states control an individual strategy (`DRAFT`, `CANDIDATE`, `OOS_VALIDATED`, `PAPER`, etc.).
   - Never combine both into one state machine.

2. **The Alpha Factory ends at `OOS_VALIDATED`**:
   - Discovers, validates, and registers strategies.
   - Zero automated enrollment into paper or live trading.
   - Founder approval required for `/enroll`.

3. **JUDGE alone controls the sealed holdout**:
   - Research workers receive zero holdout data or decryption keys.
   - JUDGE executes holdout evaluation inside the isolated validation boundary.
   - Consuming a ticket never implies a successful holdout.

4. **Use a read-only promotion pull**:
   - Paper/live runtime reads approved immutable artifacts.
   - Research never sends execution commands.
   - Council document's research-to-live push model is discarded.

5. **Extend existing repository components**:
   - Extend existing modules instead of creating parallel implementations.
   - Zero second DSL, second multiplicity ledger, second drift engine, or second pipeline.

6. **Use finite research leases**:
   - "24/7" means repeated, bounded research cycles.
   - Every cycle has a registered hypothesis, search space, compute budget, trial budget, and stop condition.
   - Zero unrestricted adaptive search loops.

7. **Capital approval is outside this plan**:
   - Alpha Factory approval ends at validated research and paper evidence.
   - Live capital requires a separate Phase 7 decision and founder DEC authorization.

---

# 2. Corrected Staged Delivery

## Stage 0: Architecture and Source-of-Truth Freeze

### Objective
Resolve all documentation and contract contradictions before writing Alpha Factory code.

### Decisions to Freeze
- MT5 versus cTrader as the active execution path.
- Final status of ADR-18, ADR-23, and ADR-27.
- Whether new contextual strategy fields require `strategy-spec/2`.
- Exact JUDGE and holdout deployment model.
- Role ownership and database grants.
- Read-only promotion transport.
- Paper enrollment and capital approval boundaries.
- Final lifecycle states and transition authority.
- Historical news and macro data source.
- Research-node network egress policy.

### Repository Reconciliation
- Migration path: `src/quantara/migrations/versions/` (head: `0008`).
- Roles `quantara_research`, `quantara_lab`, `quantara_judge`, and `quantara_trade` already exist in prior migrations.
- Align Phase 5 specification with JUDGE-only holdout access.
- Reconcile broker execution provider assumptions across Phase 6 docs.

### Exit Gate
```text
ARCHITECTURE_FROZEN
```
No unattended service or holdout promotion work begins before this gate.

---

## Stage 1: Deterministic Mathematical and Data Contracts

### Objective
Make the offline validation path statistically and temporally trustworthy.
*Execution:* 100% local and offline ($0 cost). Zero VPS, Telegram, broker access, or live credentials.

### 1.1 Strategy Specification
Extend [`src/quantara/strategies/spec.py`](file:///opt/quantara/src/quantara/strategies/spec.py) and [`src/quantara/strategies/dsl.py`](file:///opt/quantara/src/quantara/strategies/dsl.py):
- Introduce `strategy-spec/2` for contextual fields; preserve backward readability for `strategy-spec/1`.
- Define exact hash semantics (`structure_hash`, `params_hash`, `strategy_id`).
- Strict schema validation for session filters, news filters, regime filters, allowed features/timeframes/templates.
- Zero executable code, callbacks, or dynamic imports accepted from LLMs.

### 1.2 Point-in-Time Data
Extend [`src/quantara/research/asof.py`](file:///opt/quantara/src/quantara/research/asof.py) and [`src/quantara/replay/reader.py`](file:///opt/quantara/src/quantara/replay/reader.py):
- Include: effective timestamp, known-at timestamp, source, revision ID, dataset manifest hash, availability policy, timezone.
- Strict queries: specify `as_of`, `dataset_manifest`, `partition_epoch`.
- Fail-closed if data is missing, revised, or unavailable at decision bar close.

### 1.3 Historical News and Session Context
- Do not use live [`src/quantara/trading/news_guard.py`](file:///opt/quantara/src/quantara/trading/news_guard.py) for historical replay.
- Create versioned historical event contract: release timestamp, known-at timestamp, original unrevised print, currency impact, dataset hash.
- Integrate explicit DST, holiday, exchange calendar, and session-close exit semantics.
- Review and declare `exchange-calendars` in `pyproject.toml` only after dependency approval.

### 1.4 Separate Alpha Quality from Sizing
Two-stage simulation in [`src/quantara/backtesting/engine.py`](file:///opt/quantara/src/quantara/backtesting/engine.py):
- **Stage A (Alpha Evaluation)**: Fixed 1-unit normalized returns, hit rate, expectancy, signal alignment, pooled OOS Sharpe.
- **Stage B (Portfolio Evaluation)**: Decimal money path, spread, adverse slippage, commissions, volume caps, Fortress constraints.
- Sizing must never rescue a failed alpha signal.

### 1.5 Real Nested Walk-Forward Optimization
Extend [`src/quantara/validation/orchestrator.py`](file:///opt/quantara/src/quantara/validation/orchestrator.py) and [`src/quantara/validation/types.py`](file:///opt/quantara/src/quantara/validation/types.py):
1. Register complete search space.
2. For each fold, evaluate only registered candidates on the training window.
3. Select parameter candidate using pre-registered metric.
4. Freeze selected parameters.
5. Evaluate frozen candidate once on untouched test window.
6. Record all candidate evaluations (including timeouts/failures) into performance matrix for PBO/CSCV.
- Hardcode policy minimum: **5 folds minimum**, **WFO efficiency $\ge 0.50$**.

### 1.6 Multiplicity and Trial Accounting
Extend [`src/quantara/validation/ledger.py`](file:///opt/quantara/src/quantara/validation/ledger.py):
- Durable accounting: counts candidate trials, failed trials, timeouts, retries, neighborhood variants, cost stress, descendant plans.
- Full plan hash binds parameters, ranges, folds, purge/embargo, selection metric, data manifest, seeds.
- Cumulative formula:
  $$N_{\text{space, lineage}} = \sum_{\text{plans} \in \text{lineage}} \text{cardinality}(\text{ValidationPlan.search\_space})$$
  $$N_{\text{eff}} = \max(N_{\text{ledger\_runs}}, N_{\text{space, lineage}}, 50)$$
- Mandatory severe penalty ($N_{\text{eff}} \ge 1,000$) for ad-hoc candidate submissions.

### 1.7 DSR and PBO
Implement Bailey & Lopez de Prado (2014) DSR and CSCV/PBO functions in validation suite. Evidence packets bind sample size, skewness, kurtosis, return series, effective trial count, seeds, and selection method.

### 1.8 Placebo Testing
Replace current implementation in [`src/quantara/validation/placebo.py`](file:///opt/quantara/src/quantara/validation/placebo.py):
- Exactly 1,000 trials.
- Freeze candidate trade schedule.
- Circular block shifts or matched-frequency random entries.
- Preserve trade count, side balance, and exit rules.
- Count ties against the strategy.

### 1.9 Canaries and Robustness
Extend [`src/quantara/validation/canaries.py`](file:///opt/quantara/src/quantara/validation/canaries.py):
- Bit-for-bit state comparison at each cut point: signals, fills, prices, quantities, cash, position side/size, stops, trailing stops, equity.
- Robustness gates require passing across all required stress levels (neighborhood, cost, volume, placebo, canaries, DSR/PBO).

### Exit Gate
```text
PROTOTYPE_APPROVED
```

---

## Stage 2: Durable JUDGE and Holdout Authority

### Objective
Turn JUDGE from an in-memory helper into an actual isolated validation authority.

### 2.1 Database Migration
Create migration `0009` under `src/quantara/migrations/versions/` with `0008` as `down_revision`. Add missing durable structures:
- `experiments.hypotheses_lineage`
- `experiments.lineage_hierarchy`
- `experiments.validation_plans`
- `experiments.trial_ledger`
- `registry.evidence_packets`
- `registry.holdout_epoch_metadata`
- `registry.holdout_access_log`
- `registry.governance_approvals`
- Append-only immutability triggers on holdout and state tables.

### 2.2 Role Model
- `quantara_research`: Read-only historical research data.
- `quantara_lab`: Automated research worker (writes to `experiments.*`, zero grants on `registry.*` or `trading.*`, zero broker access).
- `quantara_judge`: Holdout authority and sole writer to `registry.*`.
- `quantara_trade`: Paper/live execution only.
- `quantara_app`: Read-only reporting.
- Credentials provisioned externally; zero plaintext passwords in migration SQL.

### 2.3 Holdout Enclave Service
Bound around [`src/quantara/judge/policy.py`](file:///opt/quantara/src/quantara/judge/policy.py) and [`src/quantara/judge/tickets.py`](file:///opt/quantara/src/quantara/judge/tickets.py):
1. JUDGE confirms lineage and plan eligibility.
2. JUDGE issues one internal holdout authorization.
3. JUDGE loads sealed lockbox via KMS key.
4. JUDGE evaluates frozen candidate in ephemeral container.
5. JUDGE stores holdout metrics and pass/fail state.
6. JUDGE burns lineage ticket permanently.
7. JUDGE emits signed result. Only then may candidate become `OOS_VALIDATED`.
- Research worker receives zero holdout data, zero keys, zero holdout DB access.

### 2.4 Evidence Authenticity
`EvidencePacket` cryptographically binds strategy hash, plan hash, lineage ID, dataset manifest hash, partition epoch, feature versions, code revision, lockfile hash, seeds, metrics, critic review, signer key ID, and signature.
- Remove automated `PASS_REVIEW` fabrication from pipeline.

### Exit Gate
```text
VALIDATION_AUTHORITY_APPROVED
SECURITY_ENCLAVE_APPROVED
```

---

## Stage 3: One Deterministic Factory Cycle

### Objective
Prove exactly one complete Alpha Factory cycle end-to-end before running continuous background processes.

### Cycle Steps
1. Founder-approved research scope.
2. Durable lineage registration.
3. Immutable context manifest.
4. PROMETHEUS produces one economic hypothesis.
5. FORGE compiles hypothesis into strict `StrategySpec`.
6. FORGE creates finite `ValidationPlan`.
7. Plan and budget registered before execution.
8. SENTINEL runs nested WFO and robustness tests.
9. Evidence packet generated and signed.
10. JUDGE independently verifies evidence and plan.
11. JUDGE executes single-shot holdout pass.
12. JUDGE registers `OOS_VALIDATED` if all gates pass.
13. Strategy surfaced as candidate for founder review.
14. Zero automated paper enrollment.

### Exit Gate
```text
SINGLE_CYCLE_APPROVED
```
Bit-for-bit replay of the exact same cycle from manifests, seeds, and commit hash.

---

## Stage 4: Paper Enrollment and Runtime Boundary

### Objective
Connect validated strategies to paper trading without allowing research to execute.

### Required Implementations
- Extend existing [`src/quantara/trading/enrollment.py`](file:///opt/quantara/src/quantara/trading/enrollment.py), [`pipeline.py`](file:///opt/quantara/src/quantara/trading/pipeline.py), [`drift.py`](file:///opt/quantara/src/quantara/trading/drift.py), [`control/router.py`](file:///opt/quantara/src/quantara/control/router.py), and [`control/views.py`](file:///opt/quantara/src/quantara/control/views.py).
- Dedicated enrollment commands: `/review_strategy <id>`, `/enroll <id>`, `/reject <id>` (separate from order `/approve`).
- **FORTRESS Safety Check**: Verify every paper order path invokes FORTRESS. Close any router intent path that bypasses fresh FORTRESS evaluation.
- **Authoritative Drift Policy (ADR-27)**: Realized tracking $> 2.5\sigma$ from simulation or 6% strategy DD creates durable `SUSPENDED` transition and halts entries.

### Exit Gate
```text
PAPER_RUNTIME_APPROVED
```

---

## Stage 5: Unattended Research Node

### Objective
Deploy continuous research loop on dedicated compute node only after offline layers and single-cycle proof are complete.

### Infrastructure & Guardrails
- Dedicated Research Node (`[RESEARCH_NODE_01]`).
- Allowlisted egress only (approved market data providers and JUDGE mTLS).
- Zero broker credentials, zero routes to broker ports or live gateway node.
- Durable worker controls: job leases, heartbeats, idempotency keys, bounded retries, 60s task timeouts, 2GB RAM limits, factory-wide kill switch.

### Exit Gate
```text
RESEARCH_NODE_APPROVED
```
Verified via 48-hour headless smoke run with failure-injection drills (DB outage, worker crash, network denial, duplicate job, firewall audit).

---

## Stage 6: Supervised Paper Soak

### Objective
Gather empirical forward performance in Phase 6 paper engine without live capital.
- Minimum **30 days** continuous paper trading.
- Zero unresolved reconciliation events, zero drift suspensions, zero risk violations.

### Exit Gate
```text
PAPER_SOAK_APPROVED
```

---

## Stage 7: Separate Live-Capital Decision

*Scope:* Completely outside the Alpha Factory implementation plan.
- Requires accepted final ADR-18, ADR-23, ADR-27, 30-day paper evidence, and formal Founder DEC sign-off.
- Gate: `CAPITAL_APPROVED`. No Alpha Factory agent may issue this approval.

---

# 3. Components to Extend vs Avoid Duplicating

| Extend Existing Modules | Add Only Where Necessary | Strictly Avoid |
|---|---|---|
| `strategies/spec.py` | Standalone JUDGE service facade | Second multiplicity engine |
| `strategies/dsl.py` | Holdout enclave container adapter | Second strategy DSL |
| `research/asof.py` | Durable Alpha Factory supervisor | Second drift engine |
| `validation/types.py` | Migration `0009` (additive after `0008`) | Second validation pipeline |
| `validation/ledger.py` | Research-node service unit | Direct Telegram-to-broker routing |
| `validation/orchestrator.py` | Dedicated Alpha Factory unit tests | Research access to live trading |
| `validation/placebo.py` | | Plaintext passwords in SQL |
| `validation/canaries.py` | | Automatic paper enrollment |
| `judge/types.py`, `policy.py`, `tickets.py` | | Treating ticket consumption as holdout pass |
| `trading/drift.py` | | Dropping data gaps >5 bars |
| `control/router.py`, `views.py` | | Silent default test counts (3 folds / 20 placebos) |

---

# 4. Final Council Verdict & Next Action

> **APPROVED FOR STAGE 0 (ARCHITECTURE FREEZE) AND OFFLINE STAGE 1 (MATH CONTRACTS) ONLY.**

Do not approve Stage 5 (unattended 24/7 research) or Stage 7 (live capital) until all 5 core blockers are resolved.
