# ADR-12: Numerical Policy — Exact Decimal Money Path with Float64 Statistical Inference

Status: ACCEPTED
Approved: 2026-10-07 by JAY (Founder/CEO) — DEC-006

## Decision

Quantara enforces a strict two-domain numerical policy:

### 1. Monetary and Order State (Exact Decimal)
All financial and order execution logic uses Python `Decimal` evaluated inside an isolated `feature_context`:
- **Context Configuration:** Precision 50 digits (`DECIMAL_PRECISION = 50`), Rounding `ROUND_HALF_EVEN`.
- **Price Quantization:** Quantized to `InstrumentSpecification.tick_size`. Order fills apply adverse rounding (`ROUND_UP` for Buys, `ROUND_DOWN` for Sells).
- **Quantity Quantization:** Position sizes are quantized down to the instrument quantity step (`ROUND_DOWN`), preventing unintentional risk expansion.
- **Currency & Cash Ledgers:** Cash, equity, margin, and commissions are tracked in `Decimal` in account base currency (`USD`), quantized to 8 decimal places for balances and 18 decimal places (`NUMERIC(38,18)`) for persistence.
- **Prohibition of Binary Float:** Binary `float` is strictly forbidden in monetary states, fills, cash balances, and equity curves. `_validate_decimal` (reused from `quantara.research.runlog`) rejects `float` and `bool`.
- **Replay Invariance:** Replay verification requires **zero tolerance** on all monetary metrics, fills, and ledger hashes.

### 2. Statistical Inference (Deterministic float64)
Deterministic `float64` arithmetic is permitted **only** for high-dimensional statistical metrics:
- Deflated Sharpe Ratio (DSR), Probability of Backtest Overfitting (PBO), CSCV splits, and bootstrap confidence intervals.
- Must use Python standard library `math.fsum` with canonical data ordering (`(bar_start_ns, bar_end_ns, instrument_id)`).
- Persisted as quantized `NUMERIC(38,18)` with an explicit absolute replay tolerance (e.g., $10^{-9}$) to absorb platform C-library transcendental differences.
- Undefined operations (zero trades, zero variance) emit explicit sentinel values (`None` or structured `UndefinedMetric`). `NaN` and `Inf` are rejected by database CHECK constraints (ADR-08).

## Why

Binary floating-point arithmetic causes cumulative rounding drift across platforms, breaking ledger hashing and bit-exact reproducibility. However, pure Decimal high-dimensional statistics (e.g. 1,000 bootstrap resamples) are computationally prohibitive. This clean separation gives exactness where money is involved and performance where statistical inference is required.
