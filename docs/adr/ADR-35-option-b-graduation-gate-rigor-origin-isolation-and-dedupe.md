# ADR-35: Option B Graduation Gate Rigor, Origin Isolation, and Hash Deduplication

## Status
Accepted

## Context
During forensic inspection of the Quantara Alpha Factory on 2026-11-21, several critical validation and state integrity gaps were identified:
1. **Losing Strategy Eligible for Review**: `strat_reversal` displayed `option_b_graduation_status = ELIGIBLE_FOR_REVIEW` despite having 22 executions, 0 winning trades, 7 losing trades, and negative net PnL. The telemetry module in the observability MCP gateway evaluated eligibility using a naive `trades >= 20` threshold, ignoring win rate, net expectancy, Sharpe ratio, Kelly fraction, System Quality Number (SQN), and max drawdown.
2. **Duplicate Strategy Promotion & Enrollment**: 8 dogfood strategies (`promoted_dogfood_*`) were promoted by JUDGE with identical structure hashes (`hash_dogfood`) and enrolled by `quantara_cio` onto the paper soak account `QUANTARA_PAPER_V2`, running in parallel with identical PnL (3.7347).
3. **Default Pass Traps in Validation Gates**:
   - `cross_instruments_passed` evaluated `all(...)` over an empty list when no validation data was provided, evaluating to `True`.
   - `portfolio_passed` evaluated to `True` when `portfolio_tracker` was `None`.
   - ARLF / Asian session archetypes had a lower-bar bypass (`Sharpe >= 0.5, trades >= 5`).
   - `LifecyclePolicyConfig` stated 20 graduation trades in code but 30 in documentation.
   - `StrategyBaselineMetrics` used generic fallback defaults (win rate 0.55, Sharpe 1.5, max DD 5%).
4. **Unregulated Bulk Enrollment**: `quantara_cio` bulk-enrolled 60+ strategies into paper trading without founder authorization or daily quota caps.

## Decision
1. **Option B Institutional Graduation Rigor & strat_reversal Invalidation**:
   - `strategy_performance` in `/opt/quantara-observability-mcp/modules/trading_telemetry.py` is upgraded to calculate exact individual trade PnL distributions, excluding non-entry zero PnLs and replay trades.
   - `ELIGIBLE_FOR_REVIEW` requires ALL 5 locked institutional Option B gates:
     1. Minimum 30 completed forward soak trades ($N \ge 30$).
     2. Positive net expectancy ($\text{total\_realized\_pnl} > 0$ and $N_{\text{wins}} > 0$).
     3. 95% Confidence Interval Sharpe lower bound $\ge 1.30$ for $N < 100$ ($\text{Sharpe}_{\text{lower}} = \text{Sharpe} - 1.96 \times \text{SE}$).
     4. Realized Kelly fraction $f^* \ge 0.05$.
     5. Van Tharp $\text{SQN} \ge 2.00$ ($\text{SQN} = \sqrt{N} \times \frac{\mu}{\sigma}$).
     6. Realized Max Drawdown $\le 4.00\%$.
     7. Strategy origin must be `production`. Non-production origins are marked `INELIGIBLE_NON_PRODUCTION`.
   - Any failing criterion marks the strategy as `INELIGIBLE: <deficiencies>` or `PENDING_SOAK (N/30)`. Under no circumstances can a losing or test strategy become eligible.
2. **Single Source of Truth for Graduation Trades**:
   - `LifecyclePolicyConfig.min_trades_for_graduation` is locked at 30. All docstrings and tests are aligned.
3. **Fail-Closed Validation Gates**:
   - `cross_instruments_passed`: requires at least $N \ge 2$ other authorized instruments actually validated; empty input rejects with `False`.
   - `portfolio_passed`: `portfolio_tracker` is strictly required for any run reaching `OOS_VALIDATED`; `None` rejects unless `allow_missing_portfolio_check=True` (unit tests only).
   - ARLF / Asian Lower-Bar Bypass: completely removed. Asian archetypes are held to identical institutional thresholds as all other strategies.
   - `StrategyBaselineMetrics`: generic defaults removed. Baseline metrics must originate strictly from empirical WFO/holdout evidence packets.
   - Statistical Honesty: deflated Sharpe ratio (DSR) using lineage multiplicity ledger ($N_{\text{eff}}$) and small-sample confidence interval lower bound.
   - Cost Stress Testing: WFO re-evaluated at 1.5x and 2.0x spread and slippage. Positive expectancy at 1.5x is required for candidate validation.
4. **JUDGE Origin & Deduplication Enforcement**:
   - JUDGE rejects promotion of `test` and `dogfood` origins to non-test accounts with `NON_PRODUCTION_ORIGIN_PROMOTION_BLOCKED`.
   - JUDGE rejects duplicate `(structure_hash, params_hash)` with `DUPLICATE_STRATEGY_HASHES`.
5. **Bulk Enrollment Quota & Founder Authorization**:
   - Bulk enrollment via `bulk_enroll_strategies()` requires explicit `founder_authorized=True`, a non-empty `authorization_reason`, and enforces a configurable daily cap (`max_daily_enrollments=5`).

## Consequences
- **Positive**: Complete elimination of false positive graduations, accidental duplicate strategy promotions, and test strategy pollution. The Option B gate operates with complete mathematical rigor.
- **Negative / Constraints**: Candidates require more rigorous cross-instrument and cost stress validation; throughput of candidates reaching OOS_VALIDATED is reduced to only genuinely robust alphas.

---

## Addendum (2026-11-21): Gate 2 Evidence Integrity, Historical Replay Cutover Isolation, and Statistical Methodology

### Context
Following the switch of the paper trading pipeline to `LIVE_FEED` via the SSH tunnel (`127.0.0.1:8002` -> Gateway VPS `203.0.113.10:8001`), forensic audit revealed that:
1. All executions recorded prior to the cutover (`2026-11-21 06:50:47 UTC`) were generated in historical parquet replay mode. Because previous filtering only rejected `market_state_id LIKE 'replay_%'`, replay trades were contaminating forward soak counts.
2. The legacy Sharpe ratio calculation multiplied per-trade returns by $\sqrt{252}$ assuming every trade was a daily observation, yielding absurd Sharpe metrics (e.g., 2,363 on 6 trades).
3. Live forward soak evidence was artificially inflated, potentially misrepresenting strategies as ready for capital deployment.

### Decisions & Invariants Enforced
1. **Canonical Cutover Constant & Alembic Migration 0020**:
   - `LIVE_FEED_CUTOVER_TIMESTAMP = datetime(2026, 11, 21, 6, 50, 47, tzinfo=UTC)` is locked in `src/quantara/trading/cutover.py`.
   - Migration `0020` adds `data_mode VARCHAR(32) NOT NULL DEFAULT 'HISTORICAL_REPLAY'` along with `decision_bar_close_at` and `broker_tick_at` to `trading.executions`.
   - Only executions with `data_mode = 'LIVE_FEED'` occurring strictly on or after `LIVE_FEED_CUTOVER_TIMESTAMP` may count toward Option B graduation.
   - Any trade before the cutover, with `HISTORICAL_REPLAY` mode, or with `UNKNOWN` mode fails closed and is excluded from graduation evidence.

2. **Daily-Return Statistical Methodology (`option_b_statistics.py`)**:
   - Trade PnLs are strictly aggregated into distinct calendar trading days: $R_d = \frac{\sum \text{PnL}_d}{\text{Nominal Equity}}$.
   - Mean and standard deviation are computed across trading days and annualized with $\sqrt{252}$.
   - Standard Error is calculated using Lo (2002) and Mertens (2002) formulation adjusting for higher moments (skewness, kurtosis) and first-order autocorrelation ($\rho_1$).
   - Bootstrap 95% Confidence Interval (1,000 resamples) is computed; the conservative minimum of the asymptotic Lo lower bound and bootstrap percentile lower bound is required to exceed 1.30.
   - SQN: $\text{SQN} = \sqrt{\min(N_{\text{trades}}, 100)} \times \frac{\mu}{\sigma} \ge 2.00$.
   - Kelly Fraction: $f^* = \frac{p \cdot b - q}{b} \ge 0.05$. On zero wins or zero losses, Kelly returns N/A (cannot evaluate edge).
   - Realized Max Drawdown: computed on cumulative realized equity curve, strictly required $\le 4.00\%$.

3. **Degenerate Sample & Distribution Guards**:
   - Near-zero variance ($\sigma < 10^{-6}$), equal wins, trading days $< 10$, or trades $< 30$ fails closed with `INSUFFICIENT_EVIDENCE` or `DEGENERATE`.
   - Single trade outlier guard: any trade contributing $> 50\%$ of cumulative net PnL triggers immediate rejection as `DEGENERATE`.
   - For $N < 30$, reports must state explicitly: `"insufficient evidence (N/30 trades, D/10 trading days)"`.

4. **Closed-Bar Causality & Live Feed Offset Locking**:
   - Slicing broker bars with `offset > 0` in `LIVE_FEED` mode is strictly prohibited (raises `ValueError`). Live soak must evaluate only the latest closed bar.
   - Still-forming bars (`bar_close > broker_tick + 2s`) and stale bars (`broker_tick - bar_close > 2 \times 900s` during open market hours) are rejected.
   - Fallback to historical parquet data during `LIVE_FEED` is strictly prohibited.

5. **Tunnel & Bridge Read-Only Security (ADR-23)**:
   - Client-side method and path allow-list implemented in `VantageDemoBridgeQuoteSource` permitting ONLY `GET` on `/tick/{symbol}`, `/candles/{symbol}`, and `/health`. All order dispatch, position modification, cancellation, closure, or account endpoints raise `PermissionError`.
   - Tunnel binds strictly to `127.0.0.1:8002` (local loopback).
   - Founder action runbook established in `docs/runbooks/bridge_tunnel_readonly_audit.md`.
