# ADR-13: Validation Partitioning, Sealed Holdout Lifecycle & Search Space Multiplicity

Status: ACCEPTED
Approved: 2026-10-07 by JAY (Founder/CEO) — DEC-006

## Decision

Quantara validation governs evaluation integrity through three structural mechanisms:

### 1. Partition Epochs & Single-Use Sealed Holdout
Historical market data is divided into Development (IS), Purged Walk-Forward (WFO), and Sealed Holdout (Lockbox) sets:
- The holdout represents the most recent contiguous $\ge 20\%$ of data, sealed under `seal_hash`.
- Holdout access requires a single-use `HoldoutTicket` issued exclusively by `quantara_judge`:
  $$\text{UNISSUED} \longrightarrow \text{ISSUED} \longrightarrow \text{CONSUMED} \; (\text{or REVOKED})$$
- A ticket is consumed immediately upon `HoldoutReader` initialization.
- A holdout epoch can be evaluated **at most once per `hypothesis_lineage_id`**. Once evaluated, the holdout is permanently burned for all descendants of that lineage.

### 2. Hypothesis Lineage Governance
A `HypothesisLineage` represents the complete research lineage descending from one pre-registered root economic premise ($H_0$):
- Parameter grid sweeps, indicator tuning, stop-loss adjustments, and structural DSL variants inherit the root `hypothesis_lineage_id`.
- Multiple-testing adjustments (DSR/PBO) aggregate cumulative search space cardinality across all descendant plans:
  $$N_{\text{space, lineage}} = \sum_{\text{plans} \in \text{lineage}} \text{cardinality}(\text{ValidationPlan.search\_space})$$
- Effective trials for multiple-testing adjustments:
  $$N_{\text{eff}} = \max(N_{\text{ledger\_runs}}, N_{\text{space, lineage}}, 50)$$
- Submitting an ad-hoc point candidate without a pre-registered search plan incurs a mandatory penalty ($N_{\text{eff}} \ge 1,000$).

### 3. Leakage Canaries & Placebo Proofs
- **Observable State Canaries:** $K=5$ random cut points $T_{\text{cut}}$. Signals, fills, cash, and open position states (stop/trail levels) must match full-run state at $T_{\text{cut}}$ bit-for-bit.
- **Placebo Test:** 1,000 circular block shifts and matched-frequency random entries preserving empirical price return distributions. Strategy must beat $\ge 95\text{th}$ percentile of the placebo distribution ($p \le 0.05$).

## Why

Uncontrolled multiple testing, shadow backtesting, and holdout snooping guarantee false discovery. Structurally binding holdout destruction and search space penalties to hypothesis lineages mathematically prevents researchers or autonomous agents from evading anti-overfitting controls.
