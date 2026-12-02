# ADR-37: Validation Integrity: Fast-Screen vs Full Promotion, Cryptographic Scopes, and Multiplicity Tracking
*(Referenced in Alpha Factory v5 specification as Validation Integrity ADR)*

- **Status**: ACCEPTED
- **Date**: 2026-11-21
- **Deciders**: Jay (CIO & Founder), Hermes Quant Core Architecture Team
- **Scope**: Alpha Factory, Hermes Orchestrator, JUDGE Validation Enclave, Option B Graduation Pipeline

---

## 1. Context & Problem Statement
Prior to this enhancement, the Alpha Factory had several critical statistical and operational vulnerabilities:
1. **Screening vs Validation Confusion**: Research sprints operated with `--fast-mode` (`min_placebo_trials=100`, `allow_test_shortfall=True`, mock holdouts) yet were eligible to produce `OOS_VALIDATED` and `PROMOTED` strategy candidate cards. This allowed noisy, under-tested candidates to leak into forward soak review.
2. **Hardcoded Mock Keys & Commit Placeholders**: `run_research_cycle` executed with hardcoded mock cryptographic keys (`research-secret-signing-key-test-32b!`, `judge-secret-kms-enclave-key-test-32b!`) and static string commit hashes (`"hermes_alpha_bridge_v1"`), bypassing enclave verification in production.
3. **Unbound Holdout Evaluation Budget**: The sealed holdout set was susceptible to repeated data peeking (information leakage), allowing multiple testing without tracking cumulative holdout degradation.
4. **Isolated Multiplicity Ledger**: `LineageMultiplicityTracker` was instantiated fresh per research cycle in memory, resetting the effective trial count $N_{\text{eff}}$ to 1 and invalidating the Deflated Sharpe Ratio calculation across cycles.

---

## 2. Decision & Architectural Changes

### 2.1 Fast-Screening Pass vs Full Validation Mode
- **Fast-Screening Mode (`--fast-mode`, default for research exploration)**:
  - Executes causal closed-bar pre-flight signal check.
  - Limits placebo permutation trials to 100 for rapid throughput.
  - Bypasses holdout evaluation (`sealed_holdout_candles=None`) to preserve the precious holdout data budget.
  - **Inviolable Invariant**: Fast-mode runs can **NEVER** result in `OOS_VALIDATED` or `PROMOTED`. Successful screening runs receive the outcome classification `SCREENING_PASSED` and remain in `ROBUSTNESS_TESTED` state.
- **Full Validation Mode (`--no-fast-mode`)**:
  - Full institutional verification with `min_placebo_trials=1000`, `allow_test_shortfall=False`.
  - Sealed holdout evaluated inside JUDGE Enclave memory using single-use cryptographic tickets.
  - Only candidates passing this mode can advance to `OOS_VALIDATED` for Founder Human-In-The-Loop review.

### 2.2 Removal of Hardcoded Test Keys & Scope Cryptography
- Hardcoded test signing keys are strictly forbidden when `QUANTARA_ENV != "test"`. Running in production without configured `QUANTARA_RESEARCH_SIGNING_KEY` and `QUANTARA_JUDGE_ENCLAVE_KEY` raises a fatal `PermissionError`.
- Git commit hash must be dynamically derived from `git rev-parse HEAD`.
- Dataset manifest hash is computed deterministically via SHA-256 over candle bar start timestamps and closed prices.
- Founder authorization requires an offline HMAC-SHA256 signature produced by Jay via `scripts/founder_sign_scope.py` saved in `config/active_research_scope.json`.

### 2.3 Cumulative Multiplicity Ledger & 50-Look Holdout Budget
- Multiplicity tracking is managed via a shared, persistent global ledger (`get_global_multiplicity_tracker()`, backed by `data/multiplicity_ledger.json`).
- Total trial counts across the active partition epoch feed into $N_{\text{eff}}$ for Deflated Sharpe calculation ($N_{\text{eff}} = \max(N_{\text{lineage}}, N_{\text{epoch}}, 50)$).
- **Holdout Budget Enforcement**: A partition epoch allows a maximum of **50 holdout looks**. Upon reaching look 50, the epoch is permanently retired (`_retired_epochs.add(partition_epoch)`) and subsequent ticket issuance is blocked until a new epoch is provisioned.

---

## 3. Consequences
- **Positive**: Complete elimination of false promotions from fast-mode exploration runs. Real statistical protection against overfitting. Cryptographic verification of research boundaries.
- **Operational**: Founder Jay signs research scopes every 30 days using `python scripts/founder_sign_research_scope.py`.

---

## 4. Addendum: Cryptographic Key Hygiene, Separation & Non-Crashing Integrity States (2026-11-22)

### 4.1 Storage & Secret Hygiene
- All cryptographic keys reside exclusively outside the version-controlled repository at `~/.config/quantara/research.env` (permissions `0600`, owned by the service user).
- Git repository tracking strictly excludes `*.env`, `research.env`, `~/.config/quantara/`, and key files.
- Automated secret scanning (`scripts/secret_scan.py`) runs in CI/pre-commit to prevent accidental key commitments. All logs, exceptions, and MCP tools (`config_view`, `factory_status`) strictly redact key material and high-entropy secrets.

### 4.2 Key Separation & Isolation Boundary
- Two distinct cryptographic keys are required:
  1. `QUANTARA_RESEARCH_SIGNING_KEY`: Used by research workers to authenticate WFO and robustness proof packets.
  2. `QUANTARA_JUDGE_ENCLAVE_KEY`: Used by the Judge Enclave to seal holdout datasets and generate single-use proof tickets.
- **Isolation Scope**: Reading both keys from the same process environment provides **dev-level (logical/cryptographic) separation only**, not hardware/process security isolation.
- **Future Roadmap (Needs Founder)**: The judge enclave key must migrate to a truly isolated physical or process boundary (e.g., AWS KMS / Nitro Enclave / dedicated Gateway VPS enclave service).

### 4.3 Controlled Non-Crashing `INTEGRITY_BLOCKED` State
- `validate_integrity_config()` is executed at startup and before every promotable sprint.
- Invariants enforced:
  - Both keys present, non-empty, and decode to $\ge 32$ bytes of entropy (hex, base64, or raw bytes).
  - Keys must be distinct (`hmac.compare_digest` must return False).
  - Test constants are rejected outside `QUANTARA_ENV=test`.
- If integrity checks fail:
  - The orchestrator **does not crash-loop**. It enters a controlled `INTEGRITY_BLOCKED` state.
  - Promotable cycles (`fast_mode=False`) are blocked/paused.
  - Screening-only exploration cycles continue, strictly labeled `UNSIGNED_SCREEN` with zero promotion eligibility.
  - State is recorded in `data/factory_heartbeat.json` and exposed via MCP `factory_status`.
  - Rate-limited alerts (maximum 1 per hour) notify Telegram Admin and Discord with missing variable names only.
