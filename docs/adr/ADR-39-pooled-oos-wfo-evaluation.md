# ADR-39: Pooled Out-of-Sample Walk-Forward Evaluation Under Small Fold Samples

- **Status:** ACCEPTED BEHIND FEATURE FLAG — KEPT `OFF` BY FOUNDER DECISION (2026-11-26)
- **Date:** 2026-11-26
- **Author:** Quantara Engineering
- **Related ADRs:** ADR-12 (Decimal), ADR-13 (DSR/WFO), ADR-14 (Closed-Bar Causality), ADR-32 (Adversarial Validation), ADR-37 (Fast-Screen vs Full Promotion)

---

## 1. Context & Evidence

In `src/quantara/validation/orchestrator.py::WalkForwardOrchestrator.evaluate_strategy`, Walk-Forward Optimization splits training data into 5 purged/embargoed folds, selects parameters on each training fold, evaluates frozen parameters on the OOS fold, and computes:
$$\text{mean\_test\_sharpe} = \frac{1}{K}\sum_{k=1}^{K} \hat{S}_k^{\text{OOS}}, \qquad \text{wfo\_efficiency\_ratio} = \frac{\text{mean\_test\_sharpe}}{\text{mean\_train\_sharpe}}$$
requiring `mean_test_sharpe > 0` and `wfo_efficiency_ratio >= 0.50` (`src/quantara/judge/policy.py`).

Empirical audit of `4,471` trials (`docs/audits/wfo_statistical_power_2026-11-26.md`) reveals:
- Non-zero OOS trial median is `30.0` trades total (`6.0` trades/fold).
- **`85.7%` (`2,530 / 2,953`)** of `WFO_DECAY_FAILED` rejections occur when folds average `< 15` OOS trades/fold.
- Unweighted averaging of per-fold Sharpes treats a 2-trade quiet fold identically to a 30-trade active fold, creating extreme estimator variance while obscuring aggregate OOS evidence.

---

## 2. Proposed Architecture (Behind `pooled_oos_enabled: bool = False`)

1. **Always Preserve Hard Gate When Folds Are Powered:**  
   When every fold has `>= 15` OOS trades (`underpowered_fold_count == 0`), preserve the strict per-fold decay gate (`mean_test_sharpe > 0` and `wfo_efficiency_ratio >= 0.50`) and additionally verify `pooled_oos_ci_lower >= 0`.
2. **Pooled OOS Evaluation + Block Bootstrap CI When Any Fold Has `< 15` Trades:**  
   - Reconstruct chronological daily OOS return stream from all purged OOS test folds (`test_period_returns`).
   - Compute `pooled_oos_sharpe` and deterministic 95% moving-block bootstrap lower confidence bound `pooled_oos_ci_lower` (`block_size=5`, `num_resamples=500`, fixed seed `42`).
   - Compute `pooled_oos_efficiency_ratio = pooled_oos_sharpe / mean_train_sharpe` (`0` if `mean_train_sharpe <= 0`).
   - Enforce ALL four gates fail-closed:
     1. `total_test_trades >= 30` (preserving `min_signals_total=30`).
     2. `pooled_oos_sharpe > Decimal("0")`.
     3. `pooled_oos_efficiency_ratio >= Decimal("0.5")`.
     4. `pooled_oos_ci_lower > Decimal("0")` (rejects zero-edge random walks where confidence interval crosses zero).
   - Keep `fold_mean_test_sharpe` and per-fold Sharpes logged as diagnostic fields.

---

## 3. Benchmark Results (`scripts/factory_benchmark.py`: Flag `OFF` vs Flag `ON`)

| Benchmark Config | Regime | Flag `OFF` (`wfo_passed` / `promoted`) | Flag `ON` (`wfo_passed` / `promoted`) |
| --- | --- | --- | --- |
| 15 trials × 1,500 bars | `PURE_NOISE` | `1/15` WFO / **`0/15` (0.0%)** | **`0/15` WFO / `0/15` (0.0%)** |
| 15 trials × 1,500 bars | `PLANTED_EDGE` (25 OOS trades) | `15/15` WFO / `0/15` (placebo) | `0/15` WFO (enforced `>= 30` trades) |
| 15 trials × 1,500 bars | `DECAYING_EDGE` | `0/15` WFO / `0/15` (100% rej) | `0/15` WFO / `0/15` (100% rej) |
| 10 trials × 2,500 bars | `PURE_NOISE` | `0/10` WFO / **`0/10` (0.0%)** | `0/10` WFO / **`0/10` (0.0%)** |
| 10 trials × 2,500 bars | `PLANTED_EDGE` (40 OOS trades) | `0/10` WFO (`eff=0.193 < 0.5`) | `0/10` WFO (`eff=0.323 < 0.5`, `ci_low=19.2`) |
| 10 trials × 2,500 bars | `DECAYING_EDGE` | `0/10` WFO / `0/10` (100% rej) | `0/10` WFO / `0/10` (100% rej) |

Key observations:
- False-promotion rate on `PURE_NOISE` remains **0.0% (<= 1.0%)** in both `OFF` and `ON`, and WFO false-passes on noise fell from `1/15` (`OFF`) to `0/15` (`ON`).
- On `PLANTED_EDGE`, `ON` enforces `total_test_trades >= 30` strictly (blocking 25-trade `1,500`-bar trials that previously slipped past WFO under `OFF`) and lifts pooled Sharpe/efficiency on `2,500`-bar trials (`17.93 -> 29.94`, `eff 0.193 -> 0.323`) while still preserving the `0.50` efficiency gate.

---

## 4. Feature Flag & Governance

- **Flag:** `pooled_oos_enabled: bool = False` (env `QUANTARA_POOLED_OOS_ENABLED`, default `"0"`).
- **Founder Ruling (2026-11-26):** Keep `QUANTARA_POOLED_OOS_ENABLED=0` (status quo per-fold WFO evaluation active) in live production while running a 48-hour sprint soak with the new B2/B3 historical depth caps (`M5: 60k`, `M15: 65k`, `H1: 60k`). Revisit activation only after verifying WFO pass rates on deeper samples and calibrated `PLANTED_EDGE >= 50%` benchmarks.
