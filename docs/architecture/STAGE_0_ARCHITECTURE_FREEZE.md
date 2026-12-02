# Stage 0: Architecture and Source-of-Truth Freeze

**Document Version:** 1.0.0-RATIFIED  
**Date:** 2026-10-25  
**Ratified by:** JAY (Founder/CEO), ATLAS (AI CTO & Chief Architect), SENTINEL (Validation Lead), FORGE (DSL Engineer), JUDGE (Holdout Gatekeeper), PROMETHEUS (Hypothesis Lead)  
**Governance Scope:** Pre-implementation binding freeze for the Quantara Alpha Factory  
**Exit Gate:** `ARCHITECTURE_FROZEN`

---

## 1. Executive Summary & Purpose

Before writing code for the Quantara Alpha Factory (Stage 1 onwards), Stage 0 freezes all open architectural decisions, reconciles contradictions between historical specifications and the current codebase, and establishes an immutable source of truth.

---

## 2. The 10 Immutable Architectural Decisions

### Decision 1: Active Execution Path is MetaTrader 5 (MT5)
- **Status:** FROZEN
- **Context:** Historical documents (`PHASE_7_CONTROLLED_LIVE_CAPITAL_SPEC.md` and `ADR-28`) previously considered cTrader Open API.
- **Resolution:** MetaTrader 5 (MT5) is the authoritative, active execution venue for Quantara.
  - Implemented via the `Cerberus` MetaTrader 5 Adapter (`src/quantara/cerberus/adapters/mt5.py`) communicating with the Wine MT5 headless bridge on Linux (`127.0.0.1:8001`).
  - Successfully running the 48-hour soak test on `[LIVE_GATEWAY_NODE]` across Vantage FX / prop demo accounts.
  - `ADR-28` is formally updated to **SUPERSEDED by MT5 Transition (`docs/phases/MT5_MICRO_LIVE_TRANSITION.md`)**.

### Decision 2: ADR Status Reconciliation (ADR-18, ADR-23, ADR-27)
- **Status:** FROZEN
- **Resolution:**
  - **ADR-18 (Deterministic Risk Authority - FORTRESS):** Formally updated from `PROPOSED` to **ACCEPTED (DEC-007)**. Hardcoded 10% total drawdown limit, 4% daily drawdown halt, adverse slippage quantization, and AI lockout are binding.
  - **ADR-23 (Account & Role Isolation - `quantara_trade`):** Formally updated from `PROPOSED` to **ACCEPTED (DEC-007)**. Physical and schema isolation between trading execution and research is binding.
  - **ADR-27 (Execution Drift Detection & Automated Suspension):** Formally updated from `PROPOSED` to **ACCEPTED (DEC-007)**. Real-time paper drift monitoring and automated `SUSPEND` state transitions are binding.

### Decision 3: Strategy Specification Schema Versioning (`strategy-spec/2`)
- **Status:** FROZEN
- **Resolution:**
  - Adding contextual factors (session kill zones, news blackout guards, market regime tags) introduces **`strategy-spec/2`**.
  - **Backward Compatibility:** Existing `strategy-spec/1` specifications remain readable and valid. Evaluators default missing contextual fields to unconstrained execution.
  - **Identity Hashing Semantics:**
    - `structure_hash` = SHA-256(canonical JSON of inputs, entry rule, exit rule, and contextual filters).
    - `params_hash` = SHA-256(canonical JSON of numeric strategy parameters).
    - `strategy_id` = SHA-256(`structure_hash` + `params_hash`).
  - Zero dynamic code, executable callbacks, or arbitrary imports accepted from LLMs.

### Decision 4: Standalone JUDGE and Isolated Holdout Enclave
- **Status:** FROZEN
- **Resolution:**
  - Research workers (`quantara_lab`) have access **only** to Training (IS) and Purged Walk-Forward (WFO) data partitions.
  - Research compute nodes have **zero access** to sealed holdout Parquet files or KMS decryption keys.
  - JUDGE operates as a physically decoupled micro-service / secure enclave:
    1. Research sends a signed, content-hashed `EvidencePacket` over internal mTLS.
    2. JUDGE verifies the packet against the pre-registered `ValidationPlan` and cumulative lineage trial ledger.
    3. If and only if all gates pass, JUDGE launches an ephemeral, memory-scrubbed container to execute the single-shot holdout pass.
    4. JUDGE writes holdout metrics to `registry.sealed_holdouts`, burns the lineage ticket, and marks `OOS_VALIDATED` (pass) or `REJECTED` (fail).
  - Ticket consumption alone never implies a successful holdout.

### Decision 5: Role Ownership & Database Grants
- **Status:** FROZEN
- **Resolution:** Canonical role taxonomy ratified:
  - `quantara_research`: Read-only historical analyst role (defined in migration `0005`). Read access to `research`, `experiments`, `journal`, `system`, `audit`. Zero write grants.
  - `quantara_lab`: Automated research worker role (defined in migration `0006`). Write access to `experiments.*` and `experiments.hypotheses_lineage`. Read access to `market` manifests. Strictly `REVOKE ALL ON SCHEMA registry, trading`. Zero broker credentials.
  - `quantara_judge`: Validation gatekeeper role (defined in migration `0006`). Sole writer to `registry.*`. Read access to `experiments.*`. Exists exclusively on the JUDGE enclave.
  - `quantara_trade`: Paper/live execution engine (defined in migration `0007`). Read/write access to `trading.*`. Read-only view on `registry.promoted_strategies`. Zero access to `experiments.*`.
  - `quantara_app`: Read-only reporting and dashboard views.
  - **Migration Standard:** Migration `0009` will be added under `src/quantara/migrations/versions/` with `down_revision = "0008_mt5_exit_journal"`. Production credentials managed externally via KMS/Vault; zero plaintext passwords in migration SQL.

### Decision 6: Read-Only Promotion Pull Architecture
- **Status:** FROZEN
- **Resolution:**
  - Unidirectional data flow. Research pushes signed evidence to JUDGE. JUDGE writes approved strategy artifacts to `registry.promoted_strategies`.
  - The live/paper trading runtime reads from this view.
  - Research nodes have zero network path or authority to send execution commands or push orders to the trading engine.

### Decision 7: Two-Stage Founder HITL Boundaries
- **Status:** FROZEN
- **Resolution:**
  - The Alpha Factory's automated authority terminates strictly at `OOS_VALIDATED`.
  - **Gate 1 (Paper Trading Enrollment):** Founder Jay receives a Telegram discovery card and must execute an explicit `/enroll <strategy_id>` command. Zero automatic paper enrollment.
  - **Gate 2 (Live Capital Allocation):** Minimum 30 days continuous paper trading with zero drift suspension + formal signed Founder DEC approval file before allocating $1 live capital.

### Decision 8: Decoupled Governance Gates vs Strategy Lifecycle States
- **Status:** FROZEN
- **Resolution:**
  - **System Governance Gates (What the platform is authorized to do):**
    `ARCHITECTURE_FROZEN` $\to$ `PROTOTYPE_APPROVED` $\to$ `SECURITY_ENCLAVE_APPROVED` $\to$ `SINGLE_CYCLE_APPROVED` $\to$ `PAPER_RUNTIME_APPROVED` $\to$ `RESEARCH_NODE_APPROVED` $\to$ `PAPER_SOAK_APPROVED` $\to$ `CAPITAL_APPROVED`.
  - **Strategy Lifecycle States (What an individual strategy candidate is):**
    `DRAFT` $\to$ `CANDIDATE` $\to$ `BACKTESTED` $\to$ `VALIDATED` $\to$ `ROBUSTNESS_TESTED` $\to$ `OOS_VALIDATED` $\to$ `PAPER` $\to$ `PROMOTED` / `SUSPENDED` / `REJECTED` / `HOLD`.

### Decision 9: Point-in-Time (PIT) Bi-Temporal Data Contract
- **Status:** FROZEN
- **Resolution:**
  - Every historical macroeconomic and news record uses bi-temporal timestamps:
    - $t_{\text{effective}}$: The reference period being measured.
    - $t_{\text{known}}$: The exact public release timestamp, plus a mandatory 60-second vendor latency buffer.
  - Strategies evaluate strictly where $t_{\text{known}} \le t_{\text{dec}}$ (bar close timestamp).
  - Only first unrevised prints are visible at decision time; subsequent revisions are quarantined until their actual historical release dates.
  - The live `NewsCalendarGuard` module (`src/quantara/trading/news_guard.py`) fetches live feeds and is prohibited in historical backtests.

### Decision 10: Research Node Network Egress Policy
- **Status:** FROZEN
- **Resolution:**
  - **Allowlisted Outbound Traffic:**
    1. Approved public historical market data endpoints (e.g., Binance klines, exchange history).
    2. Authenticated internal mTLS endpoint to the standalone JUDGE service.
  - **Strictly Blocked Traffic (Drop & Log):**
    1. Port `8001` (MT5 bridge port) completely blocked by iptables/firewall.
    2. Zero network route to `[LIVE_GATEWAY_NODE]`.
    3. Zero network route to live trading database schemas.

---

## 3. Repository Reconciliation Audit

| Requirement | Implementation Baseline in Repository |
|---|---|
| **Migration Folder** | `src/quantara/migrations/versions/` (Alembic configuration verified) |
| **Migration Head** | `0008_mt5_exit_journal.py` |
| **Next Migration** | `0009_alpha_factory_lineage_and_evidence.py` |
| **Existing Multiplicity Engine** | Extend `src/quantara/validation/ledger.py` (Zero duplicate files) |
| **Existing PIT Reader** | Extend `src/quantara/research/asof.py` and `replay/reader.py` |
| **Existing Drift Monitor** | Extend `src/quantara/trading/drift.py` |
| **Existing Discovery Boundary** | Preserve AST boundary: `python -m quantara.research.boundary` (0 violations) |
| **Live VPS Protection** | `[LIVE_GATEWAY_NODE]` runs MT5 soak test undisturbed |

---

## 4. Stage 0 Exit Declaration

The Strategy Lab Council and Founder Jay hereby declare that all architectural ambiguities, conflicting specifications, and repository alignment items have been formally reconciled.

```text
================================================================================
GATE STATUS: ARCHITECTURE_FROZEN
Ratified: 2026-10-25
Next Action: Proceed to Stage 1 (Deterministic Math & Offline Data Contracts)
================================================================================
```
