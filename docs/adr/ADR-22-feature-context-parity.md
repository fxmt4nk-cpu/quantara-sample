# ADR-22: Phase 5 / Phase 6 Feature Context Parity Invariant

Status: PROPOSED (Pending DEC-007)
Date: 2026-10-08

## Context

A primary cause of quantitative failure in production is "train-serve skew," where the online feature generation engine calculates indicators differently from the offline backtesting engine (e.g., subtle differences in lookback windows, handling of unclosed bars, or floating-point rounding).

## Decision

1. **Single Feature Engine Architecture:**
   Quantara forbids the creation of an independent "real-time" feature calculation engine. Both historical backtesting (Phase 5) and real-time execution (Phase 6) share the exact same underlying codebase in `src/quantara/features/`:
   - Exact same indicator implementations (`indicators.py`).
   - Exact same feature context rules and Decimal series types (`series.py`).
   - Exact same versioned registry specifications (`registry.py`).
2. **Identical Timestamp & Bar-Close Semantics:**
   In real-time CHRONOS processing, an indicator value for bar $B_t$ is computed and exposed to the strategy **only** after the bar close is authoritatively finalized ($T \ge \text{bar\_end}$). Real-time evaluation matches discrete historical stepping bit-for-bit.
3. **Automated Parity Verification Gate:**
   Milestone M2 must include a suite of automated parity tests:
   - Feed identical raw historical tick streams into CHRONOS real-time pipe and Phase 5 Parquet reader.
   - Compare the resulting `FeatureContext` records across all registered indicators.
   - Require bit-for-bit identity ($\text{max\_absolute\_error} = 0$). Any divergence trips a CI quality gate failure.

## Consequences

- Completely eliminates train-serve skew and subtle feature calculation discrepancies.
- Any improvement or fix in `quantara/features/` automatically benefits both backtesting and paper trading.
