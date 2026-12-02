# ADR-38: Cross-Instrument Statistical Power & Pooled Peer Evidence Evaluation

- **Status:** IMPLEMENTED BEHIND FEATURE FLAG (DEFAULT `OFF` — `QUANTARA_CROSS_INSTRUMENT_POOLED_ENABLED=0`)
- **Date:** 2026-11-26
- **Author:** Quantara Engineering
- **Related ADRs:** ADR-12 (Decimal), ADR-14 (Closed-Bar Causality), ADR-15 (Sealed Holdout), ADR-32 (Adversarial Validation), ADR-37 (Fast-Screen vs Full Promotion)

---

## 1. Context & Problem Statement

In Stage-2 full validation (`src/quantara/factory/stage2_validator.py` and `src/quantara/factory/cycle.py`), cross-instrument robustness currently enforces a conjunctive gate:
- At least `min_cross_instruments = 2` same-class peers must be loaded and evaluated using identical `StrategySpec` rules and parameter search space.
- **Every** peer must independently pass Walk-Forward Optimization (`passes_walk_forward == True`) AND achieve `mean_test_sharpe >= Decimal("0.5")`.
- For Gold (`XAU/USD`), `SAME_CLASS_CANDIDATES["commodity"]` pairs `["XAU/USD", "EUR/USD", "USD/JPY"]` (since `XAU/USD` is the sole commodity in the allowed universe, USD macro pairs are used as peers).

Live database telemetry from `registry.factory_funnel_events` and `experiments.strategy_knowledge_base` (2026-11-19 to 2026-11-26) shows why this conjunctive gate suffers from severe statistical under-powering and structural mismatch:
1. **Small per-peer sample sizes on 14k–26k bars:** On `M15` and `H1` WFO evaluations across `EUR/USD`, `GBP/USD`, `USD/JPY`, `XAU/USD`, `BTC/USD`, and `ETH/USD`, median OOS trade counts per cycle range from `6` to `49` trades (with `GBP/USD H1` WFO passes having median `18` OOS trades, and `EUR/USD H1` WFO passes median `33` OOS trades). Divided across 5 WFO folds, individual folds frequently evaluate `3–10` trades.
2. **Compounded false rejection across independent noisy peers:** Under a true Sharpe of $S = 0.80$ evaluated over $T \approx 1.5\text{–}2.0$ years of sparse OOS trades, $\text{SE}(\hat{S}) \approx \sqrt{(1 + S^2 / 2)/T} \approx 0.70\text{–}0.85$. Requiring two independent peers to BOTH clear $\hat{S} \ge 0.50$ AND clear all fold-level decay heuristics simultaneously drops true-edge pass probability below $45\%$ purely from finite-sample variance.
3. **Structural regime mismatch for Gold (`XAU/USD`):** Gold exhibits distinct commodity/safe-haven volatility scaling, Asian/London fix liquidity spikes, and sustained macro trends that do not map cleanly to `EUR/USD` or `USD/JPY` pip-calibrated parameters (especially strategies with fixed ATR multipliers, session breakouts, or carry filters). Requiring Gold setups to achieve `Sharpe >= 0.50` on `USD/JPY` (which frequently moves inversely during risk-on carry regimes) rejects genuine Gold-specific structure.

---

## 2. Options Considered

### Option A: Status Quo (Keep Conjunctive Per-Peer `WFO Pass` AND `Mean Sharpe >= 0.50`)
- Preserves strict invariance at zero engineering risk.
- Retains near-0% Stage-2 throughput for commodity (`XAU/USD`) and lower-frequency pairs due to under-powered per-peer fold variance.

### Option B: Pooled Cross-Instrument Statistical Evidence (Proposed, Feature-Flagged)
Instead of treating each peer's 5 noisy folds independently as hard pass/fail cutoffs, evaluate **pooled peer evidence**:
1. Keep evaluation of `>= 2` peers mandatory (fail-closed if peer data is missing).
2. Require non-catastrophic individual peer sanity (`worst_peer_mean_sharpe >= Decimal("0.0")` or `>= Decimal("-0.25")` — no catastrophic structural inverse blowup on any peer).
3. Pool bar-aligned / trade OOS returns across all evaluated peers and test **pooled OOS Sharpe lower confidence bound / pooled t-stat** (`pooled_peer_sharpe >= Decimal("0.50")` with minimum combined peer OOS trades `>= 60`).
4. For `XAU/USD` specifically, allow testing asset-class-appropriate stress checks (e.g. `EUR/USD` and inverse `-USD/JPY` USD-index proxy, or separate Gold-regime sub-period split validation) rather than requiring identical raw un-normalized edge on carry FX (`USD/JPY`).

---

## 3. Decision & Governance

**No runtime threshold or gate is altered without explicit Founder sign-off.**  
Current code continues enforcing `res.passes_walk_forward and res.mean_test_sharpe >= Decimal("0.5")` on all peers (`min_cross_instruments = 2`). Implementation of Option B should be gated behind a default-OFF configuration flag (`cross_instrument_pooled_enabled: bool = False`) and benchmarked on planted-edge vs noise synthetic datasets before enabling.

---

## 4. Consequences & Implementation Status (2026-11-27)
- **Implementation:** Option B is implemented in `evaluate_cross_instrument_gate(...)` (`src/quantara/validation/statistics.py`) and wired behind `FactoryCycleConfig.cross_instrument_pooled_enabled` / `QUANTARA_CROSS_INSTRUMENT_POOLED_ENABLED` (default `False` / `"0"`). When enabled, it preserves `min_cross_instruments` fail-closed loading, requires `total_test_trades >= 30 * peers`, non-negative `worst_peer_sharpe >= 0.0`, `pooled_peer_sharpe >= 0.50`, and a 99% moving-block bootstrap lower confidence bound (`ci_alpha=0.01`) strictly `> 0`.
- **Default Behavior:** Strict conjunctive rule (`passes_walk_forward` and `mean_test_sharpe >= 0.50` per peer) remains active by default until explicitly toggled in runtime config after the 48h B2 soak.
- **Safety:** Fail-closed guarantee preserved; zero-trade, negative-peer, or missing-peer conditions always reject.
