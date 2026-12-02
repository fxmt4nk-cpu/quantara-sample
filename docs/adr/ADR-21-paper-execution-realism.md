# ADR-21: Paper Execution Realism & Execution Model Inheritance

Status: PROPOSED (Pending DEC-007)
Date: 2026-10-08

## Context

Naive paper trading simulators instantly fill limit and market orders at the current mid-price with zero latency, zero slippage, and zero liquidity friction. This produces severe forward survivorship bias, inflating simulated returns and misleading capital allocation decisions.

## Decision

1. **Inheritance of Phase 5 Realism Core:**
   The paper execution engine directly inherits and enforces the execution realism models formalized in Phase 5 (`ADR-14`):
   - **Spread Crossing:** Market orders cross the full prevailing bid-ask spread ($P_{\text{fill}} = P_{\text{ask}}$ for BUY, $P_{\text{bid}}$ for SELL).
   - **Dimensional Slippage:** Applies volatility-scaled basis point slippage:
     $$\text{slippage\_bps} = \text{base\_slippage\_bps} \times \left(1 + \frac{\text{ATR}}{P_{\text{mid}}}\right)$$
   - **Volume Participation Limit:** Volume participation is capped at $\le 5\%$ of observable bar volume.
2. **Dynamic In-Flight Latency Modeling:**
   Paper broker adapters inject simulated network transport and matching engine latency ($T_{\text{transit}} \sim \mathcal{N}(\mu=50\text{ms}, \sigma=15\text{ms})$) before matching. If the price moves past a limit order during the latency window, the order rests in the book rather than filling immediately.
3. **Queue Priority & Partial Fill Simulation:**
   Limit orders placed at the bid/ask join the tail of the synthetic order book. They do not fill until volume traded at that price level exceeds the simulated queue size.
4. **Explicit Documentation of Phase 5 vs Phase 6 Divergence:**
   Any divergence between backtest assumptions (Phase 5) and paper execution dynamics (Phase 6)—such as true live exchange queue latency versus discrete bar simulation—must be explicitly declared and tracked in the drift journal.

## Consequences

- Paper trading results reflect true institutional market microstructures.
- Strategies dependent on unrealistic zero-latency fills fail early in paper trading rather than in live capital.
