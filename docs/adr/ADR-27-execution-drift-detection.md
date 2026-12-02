# ADR-27: Execution Drift Detection & Automated Suspension Policy

Status: ACCEPTED (DEC-007)
Date: 2026-10-08 (Ratified 2026-10-25)

## Context

A strategy may demonstrate stellar historical backtest metrics (Phase 5) but suffer from severe slippage, unmodelled market impact, latency decay, or adverse selection during real-time forward paper testing (Phase 6). Continuing to trade a drifting strategy wastes resources and obscures model degradation.

## Decision

1. **Continuous Multi-Metric Drift Tracking:**
   The validation engine continuously compares empirical paper metrics against Phase 5 backtest distributions across five primary dimensions:
   - **Slippage Drift:** Mean observed slippage vs. modeled backtest slippage ($\Delta_{\text{slip}} > 2.0\sigma$).
   - **Spread Drift:** Observed bid-ask spread at fill vs. assumed historical spread ($\Delta_{\text{spread}} > 2.5\sigma$).
   - **Fill Probability Drift:** Percentage of limit orders filled vs. expected fill rate ($\Delta_{\text{fill}} < -20\%$).
   - **Trade Frequency & Holding Time:** Number of trades per day and average holding time divergence ($> 30\%$ variance).
   - **Realized P&L Skew:** Cumulative paper Sharpe/returns versus the lower $95\%$ confidence interval of the Phase 5 WFO distribution.
2. **Deterministic Suspension Policy:**
   If any drift metric breaches configured safety thresholds over a 30-day rolling window:
   ```
   PAPER -> DRIFT_DETECTED -> SUSPENDED_FROM_PAPER
   ```
   - Strategy is immediately detached from active execution; open positions are managed to neutral.
   - The strategy state in `registry.strategy_state_transitions` transitions to `SUSPENDED`.
3. **Prohibition of In-Flight Tuning:**
   AI models or optimization algorithms are strictly prohibited from dynamically "tweaking" or recalibrating strategy parameters to hide drift. A suspended strategy must return to Phase 5 research for full re-evaluation.

## Consequences

- Objective, automated decommissioning of failing or degraded strategies.
- Eliminates confirmation bias and over-fitting in paper validation.
