# ADR-40: Cost Accounting, Fill Realism, and Evidence Grading (Phase 0)

- **Status:** Accepted
- **Date:** 2026-12-04
- **Branch:** `feat/accountability-learning-v11`

## Context
An audit of `quantara_dev` on 2026-12-04 identified three root-cause defects in paper execution and P&L accounting:
1. **Tick-size & Volume-participation truncation (`simulated.py`):** `SimulatedExecutionConfig.tick_size` defaulted to `Decimal("0.01")`, rounding 5-decimal FX prices (`EUR/USD`, `GBP/USD`) to `1.1000` / `1.3000`. Additionally, `run_paper_pipeline.py` passed MT5 tick counts as `bar_volume`, causing the 5% volume participation cap to partially fill micro FX orders (e.g., `87.85` units instead of `18,952.14`) and silently shrink risk.
2. **Asymmetric & Unconverted Fees (`simulated.py`, `pipeline.py`):** Entry orders charged `10 bps` in quote currency without `CurrencyConverter` (treating JPY fees on `USD/JPY` as USD), while exit paths in `pipeline.py` hardcoded `0.5 bps` (`Decimal("0.00005")`) without `contract_size`. `realized_pnl` on exits therefore reflected `gross_pnl - 0.5 bps` rather than `gross_pnl - entry_fee - exit_fee`.
3. **Pre-fix Contamination:** Mixing `HISTORICAL_REPLAY` and pre-fix `LIVE_FEED` executions into Option B statistics distorted per-strategy performance.

## Decision
1. **Fail-Closed Fill Realism (`SimulatedPaperAdapter`):**
   - `_quantize_price` uses `get_instrument_spec(symbol).tick_size`.
   - `submit_order` rejects missing, placeholder/default, invalid (`ask < bid` or `<= 0`), or stale (when `enforce_fresh_quotes=True`) quotes.
   - `min_fill_ratio = Decimal("1.0")` rejects underfilled orders rather than creating resting `PARTIALLY_FILLED` shrinkages. OTC FX/CFD orders are capped by `spec.max_order_units` unless `use_bar_volume_cap=True` is explicitly set.
2. **Symmetric Per-Instrument Cost Model (`currency.py`, `simulated.py`, `pipeline.py`):**
   - `compute_instrument_execution_cost` computes per-side commission from `InstrumentSpecification.commission_bps` and converts quote-currency fees to account currency (`USD`) via `CurrencyConverter.convert`.
   - Both entry and exit paths use the same model and record `entry_fee`, `exit_fee`, `slippage`, and `net_pnl = gross_pnl - entry_fee - exit_fee` separately.
3. **Non-Destructive Evidence Grading (`0022_phase0_pnl_truth_and_grading.py`):**
   - Cutover timestamp `fix_effective_at = 2026-12-04T12:45:00Z` stored in `system.evidence_config`.
   - Grades: `A` (live feed, full fill, verified fees, reconciled), `B` (live feed with one quality flag), `C` (replay/degraded/partial/unreconciled), `X` (excluded known-bad or pre-fix live).
   - Pre-fix `LIVE_FEED`/`UNKNOWN` rows are preserved and graded `X` via append-only `trading.execution_evidence_overrides`; pre-fix `HISTORICAL_REPLAY` rows are graded `C`.
   - Option B evaluation (`option_b_statistics.py`, `collect.py`) counts **Grade A** trades only and evaluates `net_pnl`.

## Before / After Impact (as of 2026-12-04 Cutover)
- **QUANTARA_PAPER_V2:** `153` fills (`103` `LIVE_FEED`, `50` `HISTORICAL_REPLAY`), `total_gross_pnl = -$761.70`, `total_realized_pnl = -$772.98`, `total_fees = $560.86`.
- **QUANTARA_PAPER_PRIMARY:** `63` fills (`63` `HISTORICAL_REPLAY`), `total_gross_pnl = $0.00`, `total_realized_pnl = $0.00`, `total_fees = $33.40`, `cash_balance = $84,160.83`.
- **Option B Grade-A Exit Counts After Cutover:** All `21` strategies with pre-fix exits (`46` pre-fix `LIVE_FEED` exits, `21` `HISTORICAL_REPLAY` exits) reset to **`0` Grade-A trades** (`X` = `46`, `C` = `21`). Zero rows were deleted.
