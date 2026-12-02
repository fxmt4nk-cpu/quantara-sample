# ADR-18: Deterministic Risk Authority (FORTRESS) & AI Lockout

Status: ACCEPTED (DEC-007)
Date: 2026-10-08 (Ratified 2026-10-25)

## Context

Phase 5 relied on static `RiskConstraints` verified during backtesting. In a real-time environment, dynamic portfolio state, cumulative daily losses, market dislocation, and account margin require continuous, deterministic enforcement. Allowing AI agents, discovery processes, or automated optimizers to relax risk constraints creates an existential capital risk.

## Decision

1. **Pre-Trade Risk Firewall:**
   FORTRESS is the sole deterministic risk authority standing between `OrderIntent` generation and `CERBERUS` execution.
2. **Total AI & Strategy Lockout:**
   - AI agents, prompt manifests, LLM gateways, and strategy DSLs possess **ZERO write access** to FORTRESS risk policies or runtime configuration.
   - Any attempt to bypass, modify, or monkey-patch risk parameters aborts execution and trips the system kill switch.
3. **Multi-Dimensional Pre-Trade Evaluation:**
   FORTRESS deterministically evaluates five independent risk vectors before emitting an `ApprovedOrderIntent`:
   - **Account Tier:** Equity, available margin, maximum daily loss limit, peak-to-trough drawdown threshold.
   - **Position Tier:** Maximum open gross notional, net instrument exposure, maximum leverage ratio.
   - **Order Tier:** Minimum/maximum quantity, price reasonableness (fat-finger band relative to L1 mid-price), minimum stop distance.
   - **Market Tier:** Maximum allowed spread, minimum volume/liquidity participation ceiling, data freshness threshold.
   - **System Tier:** Clock synchronization drift ($<50\text{ ms}$), broker reconciliation health, kill-switch status.
4. **Structured Decision Protocol:**
   Every evaluation yields a deterministic, signed verdict:
   - `decision ∈ {APPROVE, REJECT}`.
   - On `REJECT`: Includes explicit machine-readable `reason_code` (e.g., `MAX_DRAWDOWN_EXCEEDED`, `STALE_MARKET_DATA`, `SPREAD_TOO_WIDE`).
   - Rejected intents are written to the audit log and permanently discarded.

## Consequences

- Rogue algorithms or prompt injection attacks cannot force order placement or alter risk parameters.
- Rejections are completely auditable and deterministic.
