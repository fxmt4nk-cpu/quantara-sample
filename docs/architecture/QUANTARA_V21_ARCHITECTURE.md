# QUANTARA v2.1 DUAL-TRACK PRODUCTION ARCHITECTURE
## Master Engineering Specification

**Document Version:** 2.1.0  
**Effective Date:** 12 November 2026  
**Target Live Activation:** 1 December 2026  
**Status:** Approved & Implemented  
**Classification:** Confidential — Quantitative Systems Architecture  

---

### Executive Summary

Quantara v2.1 transforms the platform from a single-broker live/paper setup into an institutional-grade **Dual-Track Production System**. The architecture operates two completely decoupled execution tracks alongside the existing paper-trading research harness, while enforcing strict mathematical, regulatory, and risk invariants across all paths.

```
+---------------------------------------------------------------------------------------------------------+
|                                        QUANTARA v2.1 ARCHITECTURE                                       |
+---------------------------------------------------------------------------------------------------------+
|                                                                                                         |
|  +---------------------------------------------------------------------------------------------------+  |
|  |                            ALPHA FACTORY & CHRONOS MARKET DATA PIPELINE                           |  |
|  |           (Parquet Store, Real-Time Tick/Bar Aggregation, 21 Deterministic Features)             |  |
|  +-------------------------------------------------+-------------------------------------------------+  |
|                                                    |                                                    |
|                                                    v                                                    |
|  +---------------------------------------------------------------------------------------------------+  |
|  |                         PORTFOLIO CAPITAL GOVERNOR & INSTRUMENT NORMALIZER                        |  |
|  |      - Max 2.0% Aggregate Open Risk  - Max 1.0% Single Instrument  - Correlation Scaling (0.75/0.50) |  |
|  +-----------------------+---------------------------------------------------+-----------------------+  |
|                          |                                                   |                          |
|                          | Dispatches Unapproved Intents                     |                          |
|                          v                                                   v                          |
|  +-----------------------------------------------+   +-----------------------------------------------+  |
|  |         TRACK 1: PERSONAL LIVE CAPITAL        |   |       TRACK 2: PROP FIRM EVALUATION           |  |
|  |           Account ID: c0000000-...-0001       |   |           Account ID: b0000000-...-0005       |  |
|  +-----------------------------------------------+   +-----------------------------------------------+  |
|  | Nominal Capital: $1,000                       |   | Nominal Capital: $5,000                       |  |
|  | Broker: Vantage Markets MT5                   |   | Broker / Adapter: Dedicated Prop Evaluation   |  |
|  | Risk Profile: Compounding, 0.50% risk/trade   |   | Risk Profile: Strict Prop Contract (FTMO-spec)|  |
|  +-----------------------------------------------+   +-----------------------------------------------+  |
|  |           FORTRESS RISK FIREWALL              |   |               FORTRESS-PROP                   |  |
|  | - Max Daily Drawdown: 3.0% ($30.00)           |   | - Internal Daily Loss Buffer: 2.50% ($125.00) |  |
|  | - Max Total Drawdown: 6.0% ($60.00)           |   |   (vs Contractual 5.0% / $250.00 limit)       |  |
|  | - Overnight / Weekend Swap optimization       |   | - Internal Max Trailing DD: 5.00% ($250.00)   |  |
|  | - ADR-18 Bit-Exact Mathematical Stamps        |   |   (vs Contractual 10.0% / $500.00 limit)      |  |
|  |                                               |   | - News Blackout: +/- 2 min on High Impact     |  |
|  |                                               |   | - Weekend Flat: Mandatory Friday 20:45 UTC    |  |
|  +-----------------------------------------------+   +-----------------------------------------------+  |
|  |             INDEPENDENT EXECUTION             |   |             INDEPENDENT EXECUTION             |  |
|  | - Gateway Node (Port 8001)                    |   | - Dedicated Sandbox / Prop Gateway Bridge     |  |
|  | - Account State: c0000000-...-0001            |   | - Account State: b0000000-...-0005            |  |
|  | - Kill-Switch: Scope: PERSONAL                |   | - Kill-Switch: Scope: PROP_EVALUATION         |  |
|  | - Journal: trading.execution_journal (Track 1)|   | - Journal: trading.execution_journal (Track 2)|  |
|  +-----------------------------------------------+   +-----------------------------------------------+  |
+---------------------------------------------------------------------------------------------------------+
```

---

### 1. Dual-Track Operational Objectives

| Attribute | Track 1: Personal Live Capital | Track 2: Prop Firm Evaluation |
| :--- | :--- | :--- |
| **Primary Mandate** | Capital preservation, asymptotic compounding, zero ruin risk. | Passing Phase 1/Phase 2 targets without breach; qualifying for funded payouts. |
| **Account Identity** | `QUANTARA_PERSONAL_VANTAGE` (`c0000000-0000-4000-8000-000000000001`) | `QUANTARA_PROP_5000` (`b0000000-0000-4000-8000-000000000005`) |
| **Capital Allocation** | \$1,000 USD initial equity. | \$5,000 USD nominal challenge size. |
| **Broker Interface** | Gateway Node MT5 Bridge (Port 8001). | Dedicated Prop Execution Adapter / Bridge. |
| **Execution Policy** | Standard ECN/STP execution, closed-bar causality. | Contractual prop compliance, mandatory weekend flatten, high-impact news filter. |
| **Risk Multiplier** | 0.50% base risk per trade (\$5.00 initial). | 0.50% base risk per trade (\$25.00 initial). |
| **Daily Loss Limit** | 3.00% (\$30.00) hard cutoff. | 2.50% (\$125.00) internal buffer (contractual ceiling is 5.00% / \$250.00). |
| **Max Drawdown Limit**| 6.00% (\$60.00) hard static drawdown. | 5.00% (\$250.00) internal trailing equity buffer (contractual ceiling 10.00% / \$500.00). |
| **Weekend Policy** | Swing holding permitted if spread < 2.5x. | Strictly forbidden; force flat every Friday at 20:45 UTC. |
| **News Policy** | Normal execution with adverse slippage cap. | Zero new orders within $\pm 2$ minutes of High-Impact releases. |
| **Kill-Switch Scope** | Independent hardware/software trigger `KILL_SWITCH_PERSONAL`. | Independent hardware/software trigger `KILL_SWITCH_PROP`. |

---

### 2. Core Architectural Pillars

#### 2.1 ADR Compliance & Air-Gapping
1. **ADR-12: Decimal(38,18) Bit-Exact Arithmetic:** All balance calculations, lot sizings, price tick rounding, and commission deductions are computed using fixed-point `Decimal` arithmetic. Zero standard floating-point representation (`float`) is permitted in critical financial paths.
2. **ADR-14: Closed-Bar Causality:** Trade signals are evaluated strictly at the close of an interval $T$, with dispatch scheduled for the open of interval $T+1$. Live intraday ticks never trigger premature entries.
3. **ADR-18: Deterministic FORTRESS Risk Authority:** No order may reach any broker adapter or execution node without a cryptographically sealed `ApprovedOrderIntent` emitted by the authoritative FORTRESS engine.
4. **ADR-23: Node & State Isolation:** Research, paper trading, Track 1 execution, and Track 2 execution reside in isolated security contexts. Failure or liquidation in one track cannot trigger state transitions or order executions in the other.
5. **ADR-24: Independent Emergency Kill-Switch Hierarchy:** Global kill-switch halts all systems; Track-specific kill switches halt only their designated account.
6. **ADR-26: Append-Only Immutable Journals:** All order intents, approved stamps, rejections, fills, slippages, and reconciliation audits are written to append-only PostgreSQL ledger tables.

---

### 3. Account Isolation Layer (`src/quantara/accounts/`)

The isolation layer enforces strict structural barriers between accounts at runtime and database persistence levels.

```
       Incoming Order Intent (Target Account UUID)
                           |
                           v
           +-------------------------------+
           |    AccountIsolationGuard      |
           +-------------------------------+
            /              |              \
           /               |               \
          v                v                v
  Track 1 (Vantage)   Track 2 (Prop)    Paper Research
  [c0000000-...-0001] [b0000000-...-0005] [a0000000-...-0001]
          |                |                |
          v                v                v
   FORTRESS Engine   FORTRESS-PROP    Mock Fill Engine
          |                |                |
   Gateway Node MT5  Prop Firm Bridge  Virtual Ledger
```

#### 3.1 Database Schema (`trading.account_profiles`, `trading.account_rule_profiles`)
- **`trading.account_profiles`**: Tracks account identification, broker account number, broker server, active status, nominal initial balance, current balance, high-water mark, and current drawdown.
- **`trading.account_rule_profiles`**: Maps each account to its deterministic risk rule set (Drawdown Type: `STATIC`, `TRAILING_EQUITY`, `TRAILING_BALANCE`; Max Daily Loss Pct; Max Drawdown Pct; Max Concurrent Risk; News Blackout Mins; Weekend Flattening Flag).
- **`trading.prop_lifecycle_events`**: Immutable audit log of prop challenge transitions (`CHALLENGE_CREATED` $\rightarrow$ `EVALUATION_PHASE_1` $\rightarrow$ `VERIFICATION_PHASE_2` $\rightarrow$ `FUNDED_ACCOUNT` $\rightarrow$ `PAYOUT_ELIGIBLE` $\rightarrow$ `PAYOUT_CONFIRMED`).

---

### 4. FORTRESS-PROP Risk Engine (`src/quantara/fortress/prop_policy.py`)

Prop firm evaluation rules are notoriously unforgiving; contractual limits are fail-instant conditions. `FORTRESS-PROP` implements a 50% safety buffer architecture:

$$\text{Daily Loss Limit}_{\text{internal}} = \frac{1}{2} \times \text{Daily Loss Limit}_{\text{contractual}} = 2.50\% \quad (\$125.00 \text{ on } \$5,000)$$

$$\text{Max Drawdown Limit}_{\text{internal}} = \frac{1}{2} \times \text{Max Drawdown Limit}_{\text{contractual}} = 5.00\% \quad (\$250.00 \text{ on } \$5,000)$$

#### 4.1 Evaluation Rules Matrix

| Rule Check | Contractual Condition | Internal FORTRESS-PROP Barrier | Action on Breach |
| :--- | :--- | :--- | :--- |
| **Daily Loss Limit** | Daily Equity Loss $\ge \$250.00$ ($5.0\%$) | Daily Closed + Floating Loss $\ge \$125.00$ ($2.5\%$) | Halt all trading for calendar day; auto-flatten open trades. |
| **Maximum Drawdown** | Trailing Equity DD $\ge \$500.00$ ($10.0\%$) | Trailing Equity DD $\ge \$250.00$ ($5.0\%$) | Permanent suspension of account; lock execution daemon. |
| **Weekend Holding** | Open positions past Friday 21:00 UTC | Mandatory Flatten at Friday 20:45 UTC; reject new orders after 20:00 UTC | Immediate market close of all open prop positions. |
| **Economic News** | Execution during high-impact news | Block all entries $\pm 2$ minutes around High-Impact USD/EUR/GBP/JPY releases | Reject OrderIntent (`REJECTED_NEWS_BLACKOUT`). |
| **Lot Size Consistency** | Extreme volume spikes | Enforce max 0.50% risk per trade and adverse lot rounding | Reject OrderIntent (`REJECTED_POSITION_SIZING`). |

---

### 5. Universal Instrument-Aware Position Sizer (`src/quantara/trading/position_sizing.py`)

To eliminate retail sizing errors across disparate asset classes, `UniversalPositionSizer` standardizes risk calculation using point values, contract sizes, tick values, and currency normalization:

$$\text{Lot Size} = \left\lfloor \frac{\text{Risk Capital}}{\text{SL Distance (price)} \times \frac{\text{Contract Size}}{\text{Quote-to-Account Rate}}} \times \frac{1}{\text{Lot Step}} \right\rfloor \times \text{Lot Step}$$

- **Adverse Rounding:** Always rounded down (`ROUND_DOWN`) to the nearest allowable broker lot step (e.g., 0.01 lots), ensuring risk never exceeds the budgeted limit by even one cent.
- **Pre-Configured Canonical Specs:**
  - `EURUSD`: Contract Size 100,000, Min Lot 0.01, Max Lot 100.0, Pip Value \$10.00 / lot.
  - `GBPUSD`: Contract Size 100,000, Min Lot 0.01, Max Lot 100.0, Pip Value \$10.00 / lot.
  - `USDJPY`: Contract Size 100,000, Quote Currency JPY, Dynamic Conversion Rate.
  - `XAUUSD`: Contract Size 100 oz, Point Value \$1.00 / 0.01 move, \$100.00 / \$1.00 move.
  - `BTCUSD`: Contract Size 1.0 BTC, Min Lot 0.01, Point Value \$1.00.

---

### 6. Portfolio Capital Governor (`src/quantara/portfolio/governor.py`)

Prevents strategy overcrowding and correlated currency blowups:
1. **Aggregate Risk Ceiling:** Total simultaneous open risk across all running strategies cannot exceed **2.00%** of account equity.
2. **Instrument Concentration Cap:** No single currency pair or instrument may command more than **1.00%** open risk.
3. **Correlation De-Biasing:** When multiple strategies trade instruments sharing a common base or quote currency (e.g., EURUSD long + GBPUSD long, both shorting USD):
   - Two concurrent positions in USD pairs: Scale position size by **$0.75\times$** ($75\%$).
   - Three or more concurrent positions in USD pairs: Scale position size by **$0.50\times$** ($50\%$).

---

### 7. Champion Strategy Allocation Matrix

Based on rigorous 28-strategy forward soak audit under Vantage Standard STP spreads:

| Strategy ID | Pair | Session Window | Edge Mechanics | Max Risk | Allocation (Personal) | Allocation (Prop) |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `asian_reversion_eurusd` | EURUSD | Tokyo (00:00–06:00 UTC) | Bollinger / RSI mean reversion in range | 0.50% | \$5.00 (0.02L) | \$25.00 (0.12L) |
| `london_orb_gbpusd` | GBPUSD | London (07:00–10:00 UTC) | 15-min range breakout + volume impulse | 0.50% | \$5.00 (0.02L) | \$25.00 (0.10L) |
| `sweep_break_xauusd` | XAUUSD | London/NY (12:00–16:00 UTC) | Liquidity sweep + displacement break | 0.40% | \$4.00 (0.01L) | \$20.00 (0.13L) |
| `ny_silverbullet_eurusd` | EURUSD | New York (14:00–15:00 UTC) | ICT Fair Value Gap impulse in session | 0.50% | \$5.00 (0.02L) | \$25.00 (0.12L) |
| `asian_reversion_usdjpy` | USDJPY | Tokyo (00:00–07:00 UTC) | Micro-structure boundary retest | 0.50% | \$5.00 (0.02L) | \$25.00 (0.12L) |

Because these champions trade across disjoint temporal windows (Asian $\rightarrow$ London Open $\rightarrow$ New York Session), correlation overlap is structurally minimized.

---

### 8. Verification & Defense

- **Total Unit & Integration Tests:** 1,040 tests covering models, registry, isolation guards, prop policy, simulator, position sizer, and governor.
- **Fail-Closed Guarantee:** Any unexpected exception, timeout, or missing quote immediately causes FORTRESS to fail-closed, blocking order transmission and alerting the operators via Discord.
- **Air-Gap Invariant:** Track 1 and Track 2 share zero state, zero accounts, zero credentials, and zero risk budgets.
