# Ledger Reconciliation Audit (2026-12-04)

**Scope:** `QUANTARA_PAPER_V2` and `QUANTARA_PAPER_PRIMARY` in `quantara_dev` prior to Phase 0 cutover (`2026-12-04T12:45:00Z`).

## Reconciliation Identity
For each paper account:
$$\text{expected\_cash} = \text{opening\_balance} + \sum \text{net\_realized\_pnl} - \text{open\_fees}$$
$$\text{expected\_equity} = \text{expected\_cash} + \text{unrealized\_pnl}$$

## Account Findings

### 1. `QUANTARA_PAPER_V2` (`purpose = paper_soak`)
- **Opening Balance:** `$100,000.00`
- **Reported Cash Balance:** `$100,070.41298364`
- **Executions:** `153` (`103` `LIVE_FEED`, `50` `HISTORICAL_REPLAY`)
- **DB Sums:** `gross_pnl = -$761.69992666`, `realized_pnl = -$772.97743987`, `fees = $560.85549881`
- **Open Positions (`2`):**
  - `USD/JPY`: `qty = 70.75`, `entry = 160.98`, `unrealized_pnl = -$0.04155673`
  - `XAU/USD`: `qty = -6.33`, `entry = 3652.93`, `unrealized_pnl = -$12.50175000`
- **Root Causes of Gap:**
  1. `USD/JPY` entry fees were computed in JPY (`qty * price * 0.0010`) without `CurrencyConverter` conversion to USD, inflating recorded `fees` (`$560.86`).
  2. Exit paths in `pipeline.py` deducted `0.5 bps` (`Decimal("0.00005")`) without `contract_size` and did not include `entry_fee` in `realized_pnl`.
  3. `SimulatedPaperAdapter` maintained an in-memory `_balances` dict separate from `trading.paper_accounts.cash_balance`, while `cash_balance` was also reset/adjusted during prior soak runs.

### 2. `QUANTARA_PAPER_PRIMARY` (`purpose = paper_primary`)
- **Opening Balance:** `$100,000.00`
- **Reported Cash Balance:** `$84,160.83365700`
- **Executions:** `63` (`63` `HISTORICAL_REPLAY`, `0` `LIVE_FEED`)
- **DB Sums:** `gross_pnl = $0.00`, `realized_pnl = $0.00`, `fees = $33.40354300` (`55` buys notional `32,744.702`, `8` sells notional `658.841`)
- **Open Positions (`3`):**
  - `EUR/USD`: `qty = 263.50`, `entry = 1.1200`, `unrealized_pnl = -$1.48087000`
  - `GBP/USD`: `qty = -231.90`, `entry = 1.34275`, `unrealized_pnl = $0.00`
  - `USD/JPY`: `qty = 98.35`, `entry = 158.04`, `unrealized_pnl = -$9.93335000`
- **Root Causes of Gap (`-$15,839.17` vs `opening_balance`):**
  - Prior spot-notional accounting (before CFD margin accounting was enforced) debited buy notional from `cash_balance` (`~$15,805.76` net) plus `$33.40` in fees, with zero realized exits recorded.

## Remediation Implemented (Phase 0.3)
- `AccountReconciler.reconcile_ledger` and `AccountReconciler.reconcile_account_in_db` verify the cash and equity identity against PostgreSQL and set `trading.paper_accounts.ledger_flag` (`CLEAN` vs `LEDGER_UNRECONCILED`) with rate-limited alerting.
- `trading.paper_accounts.cash_balance` is updated atomically from DB-persisted executions as the single source of truth.
