# ADR-14: Execution Realism — Dimensional Slippage, Volume Participation & CostModel

Status: ACCEPTED
Approved: 2026-10-07 by JAY (Founder/CEO) — DEC-006

## Decision

The backtesting engine enforces strict execution realism through three core models:

### 1. Dimensionally Consistent Slippage & Spread
Signals generated at bar close ($t = \text{bar\_end}$) are filled at the **next bar's Open** ($t = \text{next\_bar\_start}$). Fill prices apply adverse spread and dynamic slippage:
- Volatility ratio: $R_{\text{vol}} = \frac{\text{BarATR}}{P_{\text{ref\_close}}}$ (dimensionless).
- Slippage bps: $\text{SlippageBps} = \text{BaseSlippageBps} + \Gamma_{\text{bps}} \times R_{\text{vol}}$ (basis points).
- Price adjustment: $\text{SlippagePrice} = P_{\text{open}} \times \frac{\text{SlippageBps}}{10\,000}$ (quote currency).
- Buy Fill: $P_{\text{fill}} = P_{\text{open}} + \frac{\text{SpreadPrice}}{2} + \text{SlippagePrice}$
- Sell Fill: $P_{\text{fill}} = P_{\text{open}} - \frac{\text{SpreadPrice}}{2} - \text{SlippagePrice}$
- Quantization: $P_{\text{fill}}$ is quantized to `InstrumentSpecification.tick_size` with adverse rounding (`ROUND_UP` for Buys, `ROUND_DOWN` for Sells).

### 2. Volume-Unit Inheritance & Participation Caps
The engine models finite liquidity by capping order size against bar volume:
- Inherits ADR-06 volume semantics. The cap is valid **only** when `NormalizedCandle.volume_unit` matches the order quantity denomination (`BASE` for crypto spot).
- Orders exceeding the participation ceiling are clipped deterministically:
  $$\text{MaxAllowedQty} = \text{BarVolume} \times \text{max\_volume\_participation\_pct}$$
- Excess quantity is cancelled. Incompatible units (`TICK`, `PROVIDER_DEFINED`) fail closed or fall back to an explicit static `fixed_max_order_qty`.

### 3. Extensible CostModel Protocol
The engine evaluates costs via an extensible protocol:
```python
class CostModel(Protocol):
    def calculate_costs(
        self,
        order_side: str,
        order_qty: Decimal,
        open_price: Decimal,
        bar: NormalizedCandle,
        instrument: InstrumentSpecification,
    ) -> ExecutionCost: ...
```
- `StaticCostProfile`: Baseline Phase 5 implementation using versioned configuration tables.
- `HistoricalCostModel`: Architectural extension point for historical quote spreads and time-varying intraday liquidity tables.

## Why

Unrealistic assumptions (same-bar execution, dimensionless slippage additions, infinite liquidity) yield fantasy backtests. Next-open fills, dimensionally consistent slippage, and volume clipping prevent strategies from reporting edges that cannot be monetized in live trading.
