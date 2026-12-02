# ADR-31: Hard Drawdown Policy (FORTRESS)

## Status
Accepted

## Context
With real capital on the line, AI or system errors can lead to rapid financial loss. We need a deterministic, mathematically unassailable boundary preventing unbounded losses.

## Decision
The FORTRESS risk engine will enforce a hardcoded absolute drawdown limit of -10% equity (e.g., max $100 loss on a $1,000 allocation). This check will intercept and block any `OrderIntent` if the breach condition is met, engaging a system-wide halt.

## Consequences
- Live equity tracking becomes a critical dependency for order routing.
- This is a terminal state; once -10% equity is hit, the system transitions to a halted state requiring manual human intervention (JAY) to reset or investigate.
- Strongly aligns with business constraints preventing catastrophic tail risk.
