# ADR-36: Prop Firm Sandbox Isolation, Auto-Throttle Drawdown Steps, and Realized Execution Cost Feedback

## Status
Accepted

## Date
2026-11-21

## Context
As Quantara scales toward institutional capital allocation and external prop firm evaluation programs (FTMO, 5%ers, Topstep, etc.), several critical operational and execution risk factors require formal architectural guarantees:
1. **Prop Credential & Capital Boundary Isolation**: Prop firm credentials and evaluation environments must never touch live proprietary capital broker keys or unverified execution paths.
2. **Contractual vs Internal Risk Limits**: Prop firm challenges enforce strict contract limits (e.g. 5% daily loss, 10% maximum trailing/static drawdown). Operating at the contract limit guarantees eventual breach due to market noise or execution slippage. An internal safety threshold must trigger before the contractual limit is ever approached.
3. **Continuous Drawdown Throttling**: Rather than operating at full position sizing until an abrupt account halt, position sizing must dynamically step down as peak-to-trough drawdown accumulates.
4. **Execution Cost & Adverse Slippage Drift**: In backtests and offline WFO, spread and slippage are assumed constant. In live paper and prop execution, market liquidity shocks cause realized slippage to widen. If the factory uses an uncalibrated cost model, strategies with negative true expectancy after slippage pass validation.

## Decisions

### 1. Isolated Prop Broker Adapter Interface (`IPropBrokerAdapter`)
- Authored `quantara.trading.prop_adapter.IPropBrokerAdapter` and `MockPropBrokerAdapter`.
- Enforces strict credential namespace isolation (`quantara.credentials.prop.sandbox`). Attempting to configure or run live credentials via the prop adapter immediately raises a `PermissionError`.
- Unconditionally enforces the non-negotiable **Absolute SOL Ban** across all submitted order intents. Any symbol containing `SOL` is rejected fail-closed.
- ADR-12 (pure `Decimal(str(...))`) and ADR-14 (closed-bar causal fills) compliance enforced throughout.

### 2. Auto-Throttle Drawdown Step Policy in `UniversalPositionSizer`
- Integrated into `UniversalPositionSizer.calculate_lot_size(..., current_drawdown_pct)`:
  - $\text{DD} < 1.0\%$: $100\%$ nominal risk allocation ($1.00\times$).
  - $1.0\% \le \text{DD} < 2.0\%$: $90\%$ nominal risk allocation ($0.90\times$).
  - $2.0\% \le \text{DD} < 3.0\%$: $75\%$ nominal risk allocation ($0.75\times$).
  - $3.0\% \le \text{DD} < 4.0\%$: $50\%$ nominal risk allocation ($0.50\times$).
  - $\text{DD} \ge 4.0\%$: $0.0$ lots (trading halted, preserving Option B 4.0% max DD gate).

### 3. Execution Cost Tracking & Stress Multiplier Feedback (`ExecutionCostTracker`)
- Implemented `ExecutionCostTracker` to record realized fill prices vs expected order prices, actual spread, and cash slippage cost.
- Provides dynamic feedback to the Alpha Factory: if mean adverse slippage exceeds $0.2$ pips, the WFO cost stress multiplier automatically expands from $1.0\times$ to $1.25\times$ or higher, penalizing fragile scalping strategies.

### 4. Architectural Boundary Enforcement
- Relocated core currency conversion (`CurrencyConverter`, `get_instrument_spec`, `STANDARD_SPECS`) to `quantara.market_data.currency`, removing `quantara.trading` dependencies from broker adapters (`quantara.cerberus`).
- Relocated account classification (`is_explicit_test_account`) to `quantara.accounts.isolation`, removing `quantara.trading` dependencies from `quantara.judge.policy`.
- Replaced automatic paper enrollment in `tool_bridge.py` with strict zero-automated enrollment invariant, requiring founder authorization for all paper promotions.

## Consequences
- Prop firm evaluations are completely insulated in verified sandboxes with zero live broker cross-contamination.
- Strategy lot sizing gracefully contracts during drawdowns, preventing abrupt margin calls or hard breaches.
- Realized fill slippage continuously hardens the Alpha Factory validation filter against market regime shifts.
