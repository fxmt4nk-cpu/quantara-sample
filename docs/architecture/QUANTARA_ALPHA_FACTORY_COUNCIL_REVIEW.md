# Architectural Council Review: 24/7 Autonomous Strategy Engine ("Quantara Alpha Factory")

**Date:** 2026-10-25  
**Convened by:** JAY (Founder/CEO)  
**Council Lead:** ATLAS (AI CTO & Chief Architect)  
**Council Members:** SENTINEL (Validation Lead & Overfitting Critic), PROMETHEUS (Hypothesis Architect), FORGE (DSL & Spec Compiler), JUDGE (Deterministic Holdout Gatekeeper)  
**Governance Scope:** Phase 5 Specification, ADR-10 through ADR-15, ADR-18 (Fortress Risk), ADR-23 (Role Isolation)  
**Council Verdict:** **APPROVED WITH STRICT ARCHITECTURAL CONSTRAINTS**

---

## 1. Executive Council Verdict & Feasibility Assessment

### Verdict: APPROVED UNDER GOVERNED FACTORY ARCHITECTURE
Founder Jay's vision of a **24/7 Autonomous Strategy Engine** that continuously hypothesizes, screens, backtests, validates, and surfaces the best contextual strategies is **100% architecturally feasible and commercially vital**. 

However, the Council issues a **mandatory architectural warning**:
> [!CAUTION]
> **The Data-Snooping Catastrophe (Lopez de Prado, 2014):**  
> If an autonomous AI loop runs unconstrained 24/7 testing millions of random combinations, by statistical certainty ($N \to \infty$) it will uncover "superstar" backtests with Sharpe > 4.0 that are **100% mathematical artifacts of noise**. In live trading, these strategies fail immediately with catastrophic losses.

### The Quantara Antidote: The Governed Alpha Factory
To achieve Jay's vision without blowing up capital, the 24/7 engine must operate as a **governed assembly line** with strict cryptographic and statistical firewalls:
1. **Hypothesis-Driven, Not Brute-Force**: PROMETHEUS must document economic rationale before any code runs.
2. **Combinatorial Search-Space Tax**: Every trial increments the hypothesis lineage penalty ($N_{\text{eff}} = \max(N_{\text{trials}}, N_{\text{space}}, 50)$) feeding Deflated Sharpe Ratio (DSR) and Probability of Backtest Overfitting (PBO).
3. **Single-Shot Destructive Holdouts**: Out-of-sample holdout data is sealed; evaluating it burns the ticket permanently for that lineage.
4. **Physical Infrastructure Isolation**: Research runs on a dedicated VPS or compute cluster with zero connection or risk to the live execution node (`[LIVE_GATEWAY_NODE]`).

---

## 2. End-to-End System Blueprint: The Alpha Factory

```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│                        QUANTARA ALPHA FACTORY (24/7 RESEARCH VPS)                      │
│                                                                                        │
│  [Market Data Pipeline] ──────► [Contextual Factor Engine]                             │
│   • 1m/5m/15m/1h/1d Parquet       • Session Kill Zones (Asia, London, NY)              │
│   • Multi-asset: FX, Crypto, Gold • Macro Events / News Blackout (NFP, CPI, FOMC)      │
│                                   • Regime Classifier (Trend, Volatility, Range)       │
│                                           │                                            │
│                                           ▼                                            │
│   ┌─────────────────────────────────────────────────────────────────────────────────┐  │
│   │ 1. PROMETHEUS (Hypothesis Agent - LLM)                                          │  │
│   │    • Formulates economic premise (e.g. "Post-London open liquidity sweep")      │  │
│   │    • Declares targeted context (Session + Regime + Pair)                        │  │
│   │    • Pre-registers hypothesis lineage & search-space bounds                     │  │
│   └───────────────────────────────────────┬─────────────────────────────────────────┘  │
│                                           ▼                                            │
│   ┌─────────────────────────────────────────────────────────────────────────────────┐  │
│   │ 2. FORGE (Specification Compiler - Deterministic)                               │  │
│   │    • Compiles premise into canonical JSON StrategySpec (schema_version: 1)      │  │
│   │    • Employs certified templates (EMA, Donchian, RSI, Bollinger) + DSL guards   │  │
│   │    • Binds exact parameter grid & generates immutable structure_hash            │  │
│   └───────────────────────────────────────┬─────────────────────────────────────────┘  │
│                                           ▼                                            │
│   ┌─────────────────────────────────────────────────────────────────────────────────┐  │
│   │ 3. SENTINEL (Adversarial Validator & Backtesting Node)                         │  │
│   │    • Authoritative Simulator: Exact Decimal, ADR-14 costs, 2% Fortress sizing   │  │
│   │    • Gate A: 5-Fold Purged & Embargoed WFO (OOS Efficiency >= 0.50)             │  │
│   │    • Gate B: 1,000-Trial Circular Block Shift Placebo Test (p <= 0.05)          │  │
│   │    • Gate C: Parameter Neighborhood Plateau Stress (+/-10%, +/-20%)             │  │
│   │    • Gate D: Deflated Sharpe Ratio (DSR) & PBO Multiplicity Penalty             │  │
│   │    • Emits cryptographically signed EvidencePacket                              │  │
│   └───────────────────────────────────────┬─────────────────────────────────────────┘  │
│                                           ▼                                            │
│   ┌─────────────────────────────────────────────────────────────────────────────────┐  │
│   │ 4. JUDGE (Cryptographic Holdout Authority - Deterministic State Machine)        │  │
│   │    • Verifies EvidencePacket hash and pre-registered ValidationPlan             │  │
│   │    • Single-use ticket burns to evaluate Sealed Holdout Partition               │  │
│   │    • PASS: Stores in registry.promoted_strategies (registry schema)             │  │
│   │    • FAIL: Destroys lineage permanently; marks REJECTED                         │  │
│   └───────────────────────────────────────┬─────────────────────────────────────────┘  │
└───────────────────────────────────────────┼────────────────────────────────────────────┘
                                            │ Encrypted Promotion Packet
                                            ▼
┌────────────────────────────────────────────────────────────────────────────────────────┐
│                        QUANTARA LIVE ENGINE ([LIVE_GATEWAY_NODE])                      │
│                                                                                        │
│  [Telegram Operations Console] ◄── Telegram Discovery Digest Alert Card               │
│   • Founder Jay reviews: [Strategy Card: London Open Donchian | Sharpe: 1.8 | DD: 6%] │
│   • One-Click HITL Approval: /enroll <strategy_id> or /reject <strategy_id>            │
│   • Auto-enrolled into Phase 6 Paper Trading (4 weeks paper trial before capital)      │
└────────────────────────────────────────────────────────────────────────────────────────┘
```

---

## 3. Contextual Factor Integration: Session, News, & Regimes

A core failure of naive backtesting is assuming market behavior is homogeneous across time. The Alpha Factory embeds contextual metadata directly into `StrategySpec`:

### 3.1 Session Timing ("Kill Zones")
Forex and commodities exhibit extreme regime shifts dictated by interbank liquidity sessions. The engine extends `StrategySpec.universe.sessions` using Quantara's existing `TradingSessionEvaluator`:
- **Asia Consolidation (Tokyo)**: 00:00 – 08:00 UTC (Low volatility, mean-reverting ranges).
- **London Open Kill Zone**: 07:00 – 10:00 UTC (Institutional liquidity sweeps, false breaks, trend initiation).
- **London / New York Overlap**: 12:00 – 16:00 UTC (Maximum volume, directional momentum, high breakout follow-through).
- **London Close**: 15:00 – 17:00 UTC (Profit-taking, sharp counter-trend reversals).
- **Weekend / Crypto Transition**: Friday 21:00 – Sunday 22:00 UTC (Crypto-only liquidity).

*Contract Implementation:*
Signals can require a session condition:
```json
"session_filter": {
  "allowed_sessions": ["LONDON_OPEN", "NY_OVERLAP"],
  "exit_on_session_close": true
}
```

### 3.2 Macro Events & High-Impact News Blackout
High-impact releases (US Non-Farm Payrolls, CPI, FOMC rate decisions, ECB announcements) produce catastrophic slippage, spread blowouts, and non-directional whipsaws.
- **Integration**: Pre-trade news calendar guard (`quantara.trading.news_guard.NewsCalendarGuard`) evaluated historically in backtesting.
- **Blackout Rule**:
  - `pre_event_window`: 30 minutes before high-impact release $\to$ zero new entries.
  - `post_event_window`: 15 minutes after release $\to$ allow spread normalization.
  - Existing positions: tighten trailing stop or hold depending on strategy spec.
- **Event Straddle Archetype**: For specialized volatility breakout strategies, entry permitted *only* after news spike consolidates (e.g. 15 minutes post-NFP breakout).

### 3.3 Market Regime Classification
Market features must dynamically tag the current state at bar close ($t_{\text{dec}}$):
1. **Trend Regime**:
   - `STRONG_TREND`: $\text{ADX}(14) \ge 25$ and directional moving average alignment ($\text{EMA}_{20} > \text{EMA}_{50} > \text{EMA}_{200}$).
   - `WEAK_TREND`: $20 \le \text{ADX}(14) < 25$.
   - `CHOP / RANGE`: $\text{ADX}(14) < 20$.
2. **Volatility Regime**:
   - `LOW_VOL`: ATR in bottom 25th percentile of trailing 90-day distribution.
   - `NORMAL_VOL`: ATR in 25th–75th percentile.
   - `HIGH_VOL`: ATR in top 25th percentile.
   - `EXTREME_VOL`: ATR $\ge 95$th percentile (black swan / panic; Fortress sizing scales down by 50%).
3. **Mean-Reversion Potential**:
   - Hurst Exponent $H < 0.45$ $\to$ persistent mean-reverting structure.
   - $H > 0.55$ $\to$ persistent trending structure.

---

## 4. Infrastructure & Security Isolation (Live vs Research)

### 4.1 Strict Physical & Network Isolation
Under ADR-10, ADR-15, and ADR-23, **live trading and autonomous strategy research must never share compute, database credentials, or memory space**.

| Dimension | Live Trading Environment | 24/7 Alpha Factory (Research) |
|---|---|---|
| **Host** | Dedicated Live Node (`[LIVE_GATEWAY_NODE]`) | Dedicated Research VPS (e.g., `Quantara-Lab-01`) |
| **Compute Profile** | Low latency, steady 2–4 vCPU, 8GB RAM | High-throughput 8–16 vCPU, 32–64GB RAM |
| **Database Role** | `quantara_trade` (orders, fills, MTM) | `quantara_lab` (experiments, metrics, runs) |
| **Broker Access** | Live MT5 bridge (`127.0.0.1:8001`) | **Zero broker access** (100% offline Parquet) |
| **Network** | Firewall locked to Founder & MT5 broker | Public data crawlers (Binance, OpenBB, FRED) |
| **Failure Blast Radius** | High priority: Zero downtime tolerated | Low priority: Process crash has 0 live risk |

### 4.2 Research Task & Worker Queue Architecture
To run 24/7 without memory leaks or zombie processes:
- **Supervisor**: Python daemon or Hermes agent runner executing continuous cycles.
- **Worker Execution Pool**: Native `ProcessPoolExecutor` or Ray Core task workers pinned to historical data in shared memory / memory-mapped Parquet.
- **Resource Management**: Each backtest executes in an isolated ephemeral sub-process with bounded memory ($< 2\text{ GB}$) and 60-second execution timeout. Runaway parameter sweeps are killed deterministically.
- **Promotion Interface**: When JUDGE approves a strategy, it writes an encrypted JSON payload into `registry.promoted_strategies`. The live daemon polls this read-only registry view or receives an authenticated Telegram alert.

---

## 5. Strategy Lab Council: Agent Role Division

```
  ┌────────────────────────────────────────────────────────────────────────┐
  │                    THE STRATEGY LAB COUNCIL (AGENTS)                   │
  └────────────────────────────────────────────────────────────────────────┘

    PROMETHEUS (Hypothesis Lead)
    ├── Role: Economic logic, market intuition, premise formulation
    ├── Input: Market history, macro trends, session behaviors
    └── Output: Pre-registered Hypothesis & Lineage Card (lineage_id)

    FORGE (Specification Engineer)
    ├── Role: Canonical DSL compilation, schema compliance, search space
    ├── Input: Hypothesis Card
    └── Output: Canonical StrategySpec JSON + Discrete ValidationPlan

    SENTINEL (Adversarial Critic & Overfitting Hunter)
    ├── Role: Ruthless quantitative audit, stress testing, DSR/PBO computation
    ├── Input: StrategySpec + ValidationPlan + Training/WFO Partition
    └── Output: Adversarial Audit Report + Signed EvidencePacket (or VETO)

    JUDGE (Deterministic Holdout Gatekeeper)
    ├── Role: State machine manager, single-shot holdout execution, promotion
    ├── Input: Signed EvidencePacket + Single-Use Holdout Ticket
    └── Output: Promotion to registry.promoted_strategies OR Lineage Burn
```

### Detailed Agent Responsibilities:
1. **PROMETHEUS (Hypothesis Lead - LLM / OmniRoute)**:
   - Prohibits "blind data mining". Must answer: *Why should this market inefficiency exist? Who is on the losing side of this trade?*
   - Categorizes premise by asset class, timeframe, session, and regime.
   - Emits a structured `HypothesisRecord` with unique `hypothesis_lineage_id`.
2. **FORGE (Spec Compiler - Deterministic + Schema Engine)**:
   - Compiles hypothesis into strict JSON conforming to `schema_version: strategy-spec/1`.
   - Reuses pre-audited indicators (`ema@1.0.0`, `rsi@1.0.0`, `atr@1.0.0`, `donchian@1.0.0`).
   - Defines discrete parameter search space (e.g., fast EMA: `[10, 15, 20]`, slow EMA: `[50, 75, 100]`). Calculates total cardinality $N_{\text{space}} = 3 \times 3 = 9$.
   - Has zero authority to execute backtests or access market data.
3. **SENTINEL (Validation Lead & Overfitting Critic - Tier-2 Auditor)**:
   - Executes authoritative simulation with exact `Decimal` arithmetic.
   - Enforces pre-trade Fortress sizing (2% equity risk cap, 10% max DD circuit breaker).
   - Executes 5-fold Purged/Embargoed Walk-Forward Optimization.
   - Executes 1,000-trial Circular Block Shift Placebo Test ($p \le 0.05$).
   - Calculates Deflated Sharpe Ratio (DSR) using cumulative trial count $N_{\text{eff}} = \max(N_{\text{trials}}, N_{\text{space}}, 50)$.
   - Perturbs parameters $\pm 10\%, \pm 20\%$ to verify plateau stability (rejects knife-edge peaks).
   - Has sole authority to issue `VETO` on data-snooping or overfit grounds.
4. **JUDGE (Gatekeeper - Pure Deterministic Code)**:
   - Contains **zero AI / LLM code**. Pure state machine.
   - Holds the cryptographic keys to the sealed out-of-sample holdout dataset.
   - Only unlocks holdout evaluation if SENTINEL's signed evidence packet is green.
   - **Destructive Holdout Rule**: The holdout ticket is burned permanently. If the strategy fails out-of-sample, the entire lineage is dead forever. No retries, no parameter tweaks allowed on that holdout slice.

---

## 6. Implementation Roadmap: Clean, Modular, Unbloated

To implement the 24/7 Alpha Factory cleanly without disrupting live trading:

### Phase A: Contextual Engine & DSL Extensions (Local Repo, 2–3 Days)
1. Add `SessionSchedule` filter conditions to `quantara.strategies.dsl` and `spec.py`.
2. Add `NewsBlackoutGuard` evaluator to `quantara.backtesting.engine`.
3. Add Regime classification indicators (ADX trend filter, ATR percentile bands) to `quantara.features`.
4. Verify 100% test pass on existing backtesting and validation suites.

### Phase B: Dedicated Research VPS Provisioning (1 Day)
1. Provision dedicated Research VPS (GCP `e2-standard-8` or Hetzner AX52, 8 vCPUs, 32GB RAM).
2. Configure automated cron / systemd service for historical data ingestion:
   - Daily Binance klines sync (`BTCUSDT`, `ETHUSDT`, `SOLUSDT`).
   - Daily Forex / Gold sync (`EURUSD`, `GBPUSD`, `USDJPY`, `XAUUSD`).
3. Set up isolated PostgreSQL database with `quantara_lab` role.

### Phase C: Autonomous Strategy Lab Orchestrator (3–4 Days)
1. Implement the autonomous discovery loop (`quantara.research.alpha_factory`):
   - Loop timer: Runs continuously or during market lulls.
   - PROMETHEUS generates hypothesis $\to$ FORGE compiles spec $\to$ SENTINEL validates $\to$ JUDGE seals/promotes.
2. Store all discovery artifacts in PostgreSQL `experiments` schema.

### Phase D: Telegram Alpha Digest & Founder HITL Promotion (1–2 Days)
1. Connect Alpha Factory notification bot to Founder Jay's Telegram.
2. Format discovery cards:
   ```
   💎 NEW VALIDATED STRATEGY DISCOVERED (#019234a5)
   Name: London Open Donchian Runner
   Symbol: EURUSD (M15) | Session: London Open
   WFO OOS Sharpe: 1.84 | Max DD: 6.2% | Placebo: 98.4th %ile
   DSR: 99.2% (Penalized for 180 Lineage Trials)
   
   Actions: [View Full Evidence] [Enroll to Paper] [Discard]
   ```
3. Founder retains 100% authority to enroll validated strategies into Phase 6 Paper Trading.

---

## 7. Architectural Council Summary

| Principle | Enforcement Mechanism |
|---|---|
| **No 24/7 Snooping Collapse** | Search-space cardinality tracking ($N_{\text{eff}}$) + Deflated Sharpe Ratio (DSR) |
| **No Live Trading Hazard** | Complete physical VPS isolation + read-only DB permissions |
| **No Curve-Fitting Hallucinations** | 1,000-trial circular block placebo + parameter plateau tests |
| **No Unchecked AI Promotions** | Deterministic JUDGE service + Founder Telegram HITL sign-off |
| **Exact Realism** | Exact Decimal money path (ADR-12) + institutional costs (ADR-14) |

**Conclusion:** The Alpha Factory gives Quantara an automated, relentless quantitative edge, transforming our strategy team into an autonomous 24/7 research lab while upholding mathematical and risk rigor.
