# ADR-33: Portfolio-Aware Selection, Volatility Regime Conditioning, Causal Features, and Forward Soak Quality

## Status
Accepted

## Context
Following the adversarial validation fixes in ADR-32, four structural limitations in the Alpha Factory and Forward Soak pipeline required institutional architectural standards:
1. **Isolated Strategy Optimization (Phase 5)**: Candidates were evaluated in isolation without considering portfolio-level covariance, marginal Sharpe contribution, tail-risk (CVaR) impact, or fleet archetype concentration. This permitted cluster risk (e.g. over 45% of fleet in Asian range limit fades) and redundant instrument-session collisions.
2. **Unconditioned Volatility Regimes (Phase 6)**: Strategies validated across aggregate multi-year WFO folds frequently failed during specific market regimes (e.g. high volatility breakouts or crisis liquidity shocks). Without causal regime conditioning, strategies were deployed blindly across incompatible regimes.
3. **Absence of Causal Macro & Microstructure Features (Phase 7)**: Strategies lacked causal calendar blackout signals, session spread/volatility profiles, and macro yield/DXY differentials. Furthermore, any newly introduced features had to strictly satisfy ADR-22 bit-for-bit parity between batch and streaming contexts.
4. **Forward Soak Feed Contamination & Track Mismatch (Phase 8)**: Soak trade counts could inadvertently incorporate simulated historical replay trades or mismatch the target deployment account parameters (e.g., assessing a $5,000 prop track on a $100,000 unconstrained balance), creating invalid graduation signals.

## Decisions

### 1. Portfolio-Aware Marginal Selection & Fleet Caps (Phase 5)
- **Marginal Fitness Scoring**: Candidates are scored by their marginal impact on the active portfolio:
  $$\Delta SR = SR_{\text{portfolio} + \text{candidate}} - SR_{\text{portfolio}}$$
  $$\Delta CVaR_{95\%} = CVaR_{95\%}(\text{portfolio}) - CVaR_{95\%}(\text{portfolio} + \text{candidate})$$
  $$\text{Marginal Score} = \Delta SR + 0.5 \cdot \Delta CVaR_{95\%}$$
- **Correlation Ceiling**: Candidates exhibiting Pearson correlation $> 0.60$ with any enrolled active strategy are strictly rejected.
- **Fleet Concentration Limits**:
  - Maximum 30% (`max_archetype_share = 0.30`) of active fleet allocated to any single strategy archetype.
  - Zero duplicate instruments per trading session (`instrument already active in session` rejection).
- **Risk-Parity Weighting Export**:
  - `compute_risk_parity_weights()` calculates inverse-volatility weights normalized to `target_gross_leverage` (quantized to `Decimal("0.0001")`).
  - Weights are consumed by `PortfolioCapitalGovernor.consume_risk_parity_weights()` as suggested targets without modifying any FORTRESS hard risk ceilings.

### 2. Causal Closed-Bar Volatility Regime Conditioning (Phase 6)
- **Causal Regime Classifier**: `VolatilityRegimeDetector` classifies candles into `LOW_VOL`, `NORMAL`, `HIGH_VOL`, and `CRISIS` based exclusively on closed bars using:
  - 50-bar rolling ATR percentile over a 200-bar window.
  - 50-bar rolling Bollinger bandwidth percentile over a 200-bar window.
  - Fails closed to `CRISIS` on insufficient history (< 200 bars).
- **WFO Regime Partitioning**:
  - Out-of-sample WFO test returns are causally partitioned by the historical regime snapshot at each bar.
  - A regime is designated `valid` if and only if out-of-sample trade count $\ge 5$ and out-of-sample Sharpe ratio $> 0.0$.
  - Candidates with zero valid regimes fail closed (`regime_gate_passed = False`).
- **Live Regime Execution Gate**:
  - `RegimeExecutionGate` intercepts strategy execution signals. If the current causal regime is not in `valid_regimes`, the signal is flattened to `FLAT`.

### 3. Causal Feature Registry & ADR-22 Parity (Phase 7)
- Three causal indicators registered under `BUILTIN_VERSION = "1.0.0"` in `default_registry()`:
  - `economic_calendar_blackout`: Evaluates to `Decimal("1.0")` during high-impact event blackouts, `Decimal("0.0")` outside.
  - `session_spread_volatility`: Produces `SessionProfileResult` containing causal rolling volatility ratio and spread expansion factor.
  - `dxy_yield_differential`: Institutional interface and reference stub for macro DXY momentum and yield spread z-scores.
- All indicators maintain exact mathematical parity across offline batch and online streaming engines per ADR-22.

### 4. Forward Soak Quality & Live-Feed Graduation (Phase 8)
- **Strict Exclusion of Replay Trades**:
  - `StrategyRealizedMetrics` explicitly tracks `is_replay: bool`, `live_trades_count: int`, and `replay_trades_count: int`.
  - `StrategyLifecycleMonitor` and `check_option_b_readiness.py` strictly require `not realized.is_replay` and $\ge 30$ verified live-feed soak trades for Option B graduation. Replay trades count for 0 graduation credit.
- **Deployment Track & Capital Matching**:
  - Forward soak runs must match the target track capitalization (`PROP_EVALUATION` at $5,000, `PERSONAL_LIVE` at $1,000). Account cash discrepancies block graduation.
- **Empirical Baseline Telemetry**:
  - Realized forward soak metrics are continuously benchmarked against WFO baseline packets via `/portfolio` and Discord command `/soak_vs_baseline`.

## Consequences
- The Alpha Factory transitions from independent single-strategy discovery to an ensemble portfolio optimizer.
- Fleet concentration risk in Asian range fade archetypes is permanently bounded at 30%.
- Strategies are prevented from trading during market volatility regimes where they lack verified out-of-sample edge.
- Option B graduation is hardened: only verified live-feed market execution on calibrated account sizes can graduate a strategy to production capital.
