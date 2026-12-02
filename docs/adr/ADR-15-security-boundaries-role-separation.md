# ADR-15: Security Boundaries & Role Separation (`quantara_lab` vs `quantara_judge`)

Status: ACCEPTED
Approved: 2026-10-07 by JAY (Founder/CEO) — DEC-006

## Decision

Quantara enforces strict role separation between backtest execution and strategy promotion:

### 1. Database Schema & Role Permissions
- **`quantara_lab` (Runner Role):**
  - Read access to `market` datasets and `experiments` records.
  - Write access to `experiments.experiments`, `experiment_metrics`, and `experiment_artifacts`.
  - Zero access to `registry` schema (`REVOKE ALL ON SCHEMA registry FROM quantara_lab`).
  - Access to sealed holdout partitions requires a time-bounded, single-use `HoldoutTicket`.
- **`quantara_judge` (Gate & Promotion Role):**
  - Sole writer to `registry` schema (`registry.holdout_tickets`, `strategy_state_transitions`, `sealed_holdouts`, `promoted_strategies`).
  - Evaluates signed `EvidencePackets` emitted by runners against immutable `JudgePolicy` criteria.
  - Manages holdout ticket issuance and state machine transitions.

### 2. Cryptographic Evidence Handover
The backtest runner emits a content-hashed, signed `EvidencePacket`:
$$\text{packet\_hash} = \text{sha256}(\text{strategy\_id} + \text{plan\_hash} + \text{ledger\_hash} + \text{metrics\_hash})$$
The `quantara_judge` service verifies the packet signature, confirms execution against the pre-registered plan, and records transitions in `registry.strategy_state_transitions` with append-only immutability triggers.

### 3. AI Critic Authority & HOLD Semantics
- AI agents and LLM gateways possess zero database access.
- AI provides an independent `CriticReview`: `verdict ∈ {PASS_REVIEW, WARN, VETO, HOLD}`.
- AI can issue a `VETO` to reject a strategy, but cannot override quantitative gates or promote strategies.
- Missing, failed, or invalid AI reviews result in **`HOLD`** (`REVIEW_PENDING`). Strategies stay in their current state and are prevented from advancing.

## Why

Defense-in-depth requires that no single compromised research process or prompt injection can promote a strategy, fabricate backtest results, or exfiltrate holdout data. Structural database permissions and cryptographic evidence verification guarantee gate independence.
