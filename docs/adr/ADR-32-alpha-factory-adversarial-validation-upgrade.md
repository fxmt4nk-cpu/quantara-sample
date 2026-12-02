# ADR-32: Alpha Factory Adversarial Validation and Fail-Closed Verification Upgrade

## Status
Accepted

## Context
Prior to this policy, several validation gates in `AlphaFactoryCycleRunner` evaluated to `True` by default when telemetry or configurations were omitted or incomplete:
1. `cross_instruments_passed` executed `all(...)` over an empty list when `instrument_validation_data` was omitted, allowing single-instrument overfitted candidates to pass cross-instrument evaluation.
2. `portfolio_passed` evaluated `True` when `self.portfolio_tracker is None`, allowing candidates to reach `OOS_VALIDATED` without any correlation check against existing fleet allocations.
3. Asian archetypes (e.g. `asian_range_limit_fade`) were granted a special bypass (`is_arlf_bypass`) permitting promotion with as few as 5 trades and a mean test Sharpe of 0.50, violating institutional parity.
4. `LifecyclePolicyConfig` docstrings cited 30 trades for Option B graduation while the code had 20 trades.
5. `StrategyBaselineMetrics` provided hardcoded defaults (win rate 0.55, Sharpe 1.5, max DD 5%) rather than enforcing empirical metrics from WFO/holdout evidence packets.
6. Multiplicity and small sample sizes inflated apparent Sharpe ratios without correcting for selection bias or estimating uncertainty bounds.
7. Cost stress testing allowed survival based on arbitrary profitable multipliers rather than enforcing positive expectancy at 1.5x stress and reporting 2.0x performance.

## Decision
1. **Mandatory Fail-Closed Cross-Instrument Validation**:
   - `cross_instruments_passed` requires at least $N$ validated instruments (`min_cross_instruments`, default `2`).
   - If `len(cross_instrument_wfo) < config.min_cross_instruments` or validation data is empty, the check fails closed (`cross_instruments_passed = False`).

2. **Required Portfolio Tracker for OOS_VALIDATED**:
   - Any cycle attempting to reach `OOS_VALIDATED` requires an active `portfolio_tracker`.
   - If `portfolio_tracker is None`, `portfolio_passed` evaluates to `False` unless explicitly overridden by `config.allow_missing_portfolio_check = True` (strictly reserved for isolated unit tests).

3. **Complete Elimination of Asian/ARLF Bypass**:
   - The `is_arlf_bypass` branch is permanently removed.
   - All archetypes must satisfy identical mathematical, out-of-sample, and robustness gates. No exceptions.

4. **Option B Graduation Threshold Single Source of Truth**:
   - `LifecyclePolicyConfig.min_trades_for_graduation` is locked at `30` forward soak trades across both documentation and implementation.

5. **Empirical Baseline Requirement**:
   - Default arguments removed from `StrategyBaselineMetrics`.
   - Missing baselines (`baseline is None`) trigger an explicit `flag_missing_baseline` decision with `WARNING` health status, blocking autonomous decay-checking and Option B promotion.

6. **Deflated Sharpe Ratio (DSR) & Small-Sample Confidence Intervals**:
   - Multiplicity ledger $N_{eff}$ is coupled to Bailey & López de Prado (2014) Deflated Sharpe calculation:
     $$E[\max_N] = \sigma_{SR} \cdot \left( \sqrt{2 \ln N_{eff}} + \frac{\gamma_{EM}}{\sqrt{2 \ln N_{eff}}} \right)$$
   - Deflated Sharpe $SR - E[\max_N]$ must be $> 0$ for `OOS_VALIDATED`.
   - For trade counts $< 100$, Sharpe is evaluated on its 95% confidence interval lower bound ($SR_{lower} = SR - 1.645 \cdot SE$).

7. **Cost Stress Expectancy Gate**:
   - Re-evaluation under 1.5x execution cost multiplier must produce strictly positive expectancy ($\text{expectancy}_{1.5x} > 0$).
   - Performance at 1.5x and 2.0x is recorded immutably on `CandidateCard` (`cost_stress_expectancy_1_5x`, `cost_stress_expectancy_2_0x`).

## Consequences
- Weak, overfitted, or un-diversified strategies are rejected at the factory boundary.
- Zero silent passes from empty lists or unconfigured trackers.
- All candidate validations are fail-closed, reproducible, and verifiable.
