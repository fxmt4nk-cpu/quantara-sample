# QUANTARA SYSTEM HANDBOOK
## Autonomous Quantitative Trading & Institutional Alpha Architecture
**Document Version:** 3.0 (Phase 8 Institutional Production Operations)  
**Security Classification:** Redacted & Sanitized for External AI Audits & Institutional Compliance  
**Governing Standard:** 37 Binding Architectural Decision Records (ADR-01 through ADR-37)  
**Target Architecture:** Dual-Node Cloud VPC (Research Cluster + Gateway VPS)

---

## Table of Contents
1. [Executive Summary & Core Philosophy](#1-executive-summary--core-philosophy)
2. [Non-Negotiable Core Trading Invariants](#2-non-negotiable-core-trading-invariants)
3. [Dual-Node Topology & Network Architecture](#3-dual-node-topology--network-architecture)
4. [Relational Database Architecture (PostgreSQL 16)](#4-relational-database-architecture-postgresql-16)
5. [Market Data Engine & High-Resolution Parquet Archives](#5-market-data-engine--high-resolution-parquet-archives)
6. [Real-Time Feature Engine (CHRONOS) & Indicator Math](#6-real-time-feature-engine-chronos--indicator-math)
7. [The Autonomous 24/7 Alpha Factory & WFO Lab](#7-the-autonomous-247-alpha-factory--wfo-lab)
8. [The 5-Gate Statistical Validation Council (ADR-14 & ADR-37)](#8-the-5-gate-statistical-validation-council-adr-14--adr-37)
9. [Pre-Trade Risk Fortress & Capital Preservation (ADR-18)](#9-pre-trade-risk-fortress--capital-preservation-adr-18)
10. [Forward Soak Execution Cockpit & Paper Pipeline ($100k Portfolio)](#10-forward-soak-execution-cockpit--paper-pipeline-100k-portfolio)
11. [Option B Institutional Graduation Engine (ADR-35)](#11-option-b-institutional-graduation-engine-adr-35)
12. [Live Execution Gateway & Headless MT5 Architecture](#12-live-execution-gateway--headless-mt5-architecture)
13. [Institutional Observability, Discord & Telegram Consoles](#13-institutional-observability-discord--telegram-consoles)
14. [Complete Architectural Decision Records Matrix (ADR-01 to ADR-37)](#14-complete-architectural-decision-records-matrix-adr-01-to-adr-37)
15. [Engineering & Quantitative Challenges, Institutional Solutions, and Strategic Growth Roadmap](#15-engineering--quantitative-challenges-institutional-solutions-and-strategic-growth-roadmap)
16. [Operational Runbook & Emergency Response](#16-operational-runbook--emergency-response)
17. [Multi-Agent Governance & Organization Roster](#17-multi-agent-governance--organization-roster)

---

## 1. Executive Summary & Core Philosophy

Quantara is an institutional-grade, event-driven quantitative trading platform, autonomous alpha research laboratory, and execution system. Built from first principles, Quantara replaces heuristic, discretionary human trading and ungrounded LLM hallucinations with formal mathematical validation, bit-exact arithmetic, causal state machines, and air-gapped risk governance.

The system is governed by a strict functional separation principle:

$$\begin{aligned}
\mathbf{AI} &\longrightarrow \text{Researches, Formulates Hypotheses, and Synthesizes DSL Logic.} \\
\mathbf{Python} &\longrightarrow \text{Measures, Simulates, and Statistically Rejects.} \\
\mathbf{Risk\ (Fortress)} &\longrightarrow \text{Governs Allocation, Preserves Capital, and Enforces Boundaries.} \\
\mathbf{Execution} &\longrightarrow \text{Dispatches and Manages Live Orders Causal to the Tick.} \\
\mathbf{State\ Ledger} &\longrightarrow \text{Audits Everything Permanently and Immutably.}
\end{aligned}$$

No LLM, autonomous loop, or heuristic algorithm has direct access to broker API keys or execution pathways. Strategy concepts are treated as unproven hypotheses until they survive exhaustive deterministic walk-forward optimization (WFO), combinatorial cross-validation (CPCV), 1,000-iteration Monte Carlo placebo tests, cryptographic sealed holdout burns, and multi-week forward soak testing on live institutional feeds.

---

## 2. Non-Negotiable Core Trading Invariants

Every agent, developer, and service operating within Quantara must adhere strictly to these fundamental invariants:

```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│                          CORE TRADING INVARIANTS CHECKLIST                             │
├────────────────────────────────────────────────────────────────────────────────────────┤
│ 1. Absolute SOL Ban: Zero occurrences of SOL/USD or SOLUSDT in code, data, or orders. │
│ 2. Allowed Universe: EUR/USD, GBP/USD, USD/JPY, AUD/USD, USD/CAD, XAU/USD, BTC, ETH.   │
│ 3. ADR-12 Pure Decimal Math: Decimal(str(...)) exclusively; zero float representation. │
│ 4. ADR-14 Causal Closed-Bar: Decisions on bar t close; execution on bar t+1 open.      │
│ 5. ADR-18 Fortress Pre-Trade Authority: 5-tier evaluation before order issuance.       │
│ 6. ADR-23 VPC Air-Gap: Research Node strictly read-only to Gateway VPS.               │
│ 7. Option B Graduation: Minimum 20 live soak trades, Sharpe ≥ 1.30, SQN ≥ 2.0.       │
│ 8. Dynamic Risk Sizing: Position Size = (Equity × Risk%) / (SL Distance × Pip Value). │
│ 9. Weekend Flatten Policy: Flat Friday 21:00 UTC for FX & Gold; Crypto trades 24/7.    │
└────────────────────────────────────────────────────────────────────────────────────────┘
```

### Invariant 1: Absolute SOL Ban (Permanent & Unconditional)
`SOL/USD` and `SOLUSDT` are permanently and unconditionally prohibited across all configurations, data ingestion feeds, prompts, strategies, execution orders, and paper soak portfolios. Any attempt to introduce SOL fails closed immediately.

### Invariant 2: Allowed Instrument Universe
Trading and alpha discovery are restricted strictly to high-liquidity institutional assets:
* **Forex Majors**: `EUR/USD`, `GBP/USD`, `USD/JPY`, `AUD/USD`, `USD/CAD`.
* **Commodities**: `XAU/USD` (Spot Gold).
* **Cryptocurrency**: `BTC/USD` (or `BTCUSDT`), `ETH/USD` (or `ETHUSDT`) operating 24/7.

### Invariant 3: Pure Decimal Financial Arithmetic (ADR-12)
* **Zero Float Policy**: Native Python `float` is strictly forbidden in financial paths (prices, lots, cash balance, equity, commissions, margins, PnL, drawdowns).
* **Explicit Precision**: Quantized via `Decimal(str(...))`. Adverse rounding is enforced on all trade actions: `ROUND_UP` for Buys, `ROUND_DOWN` for Sells.
* **Risk Allocation Quantization**: Sizing calculations quantize with `ROUND_DOWN` (floor) to ensure portfolio risk never secretly expands past nominal limits.

### Invariant 4: Closed-Bar Causality & Zero Lookahead (ADR-14)
* **Signal Generation**: Strategy signal evaluation occurs strictly upon the closed bar timestamp $t_{\text{decision}} = \text{bar\_end}$.
* **Execution Realism**: Orders are executed at the Open of bar $t+1$ ($t_{\text{fill}} = \text{next\_bar\_start}$). Zero intrabar lookahead.
* **Pessimistic Resolution**: In backtests and simulation, if both Stop-Loss and Take-Profit price levels are crossed within the same bar, the simulator assumes the Stop-Loss was struck first.

### Invariant 5: Dynamic Percentage Risk Sizing
Position sizing is dynamically calculated based on live equity and stop-loss distance:
$$\text{Position Size (Lots/Units)} = \left\lfloor \frac{\text{Equity} \times \text{Risk}\%}{\text{Stop Loss Distance} \times \text{Pip Value}} \right\rfloor_{\text{step}}$$
Hardcoded lot caps and arbitrary sizing heuristics are prohibited.

### Invariant 6: Weekend Risk Mitigation (Hybrid A+B)
* **Forex & Gold**: Automated forced liquidation and cancellation of all open orders at **Friday 21:00 UTC** (1 hour prior to market close). Zero weekend gap risk exposure.
* **Crypto**: Trades uninterrupted 24 hours a day, 7 days a week.

---

## 3. Dual-Node Topology & Network Architecture

Quantara is physically partitioned across two cloud virtual machines residing inside an internal Google Cloud Virtual Private Cloud (VPC), connected via private encrypted tunnels. Public IP addresses and external endpoints are fully sanitized:

```
┌──────────────────────────────────────────────────────────────────────────┐
│                   RESEARCH & ALPHA NODE [Node-01]                        │
│                   VPC Internal: <RESEARCH_VPC_IP>                               │
│                                                                          │
│  [Alpha Factory Lab]       [Paper Soak Cockpit]   [Observability]        │
│  • Hermes Orchestrator     • Paper Pipeline ($100k) • Discord Bot         │
│  • Walk-Forward Engine     • Lifecycle Supervisor • StrategyBot (@quant2)│
│  • Judge Enclave           • Thompson Bandit      • Health Telemetry     │
│                                                                          │
│  [Database & Storage]                             [Tunnel Client]        │
│  • PostgreSQL 16 Dev/Test                         • SSH Tunnel Client    │
│  • Parquet Archive Lake                           • Port 8002 Forward    │
└────────────────────────────────────┬─────────────────────────────────────┘
                                     │ Encrypted Private Tunnel
                                     │ (ADR-23: Strictly Read-Only)
                                     ▼
┌──────────────────────────────────────────────────────────────────────────┐
│                   GATEWAY EXECUTION VPS [Node-02]                        │
│                   VPC Internal: <GATEWAY_VPC_IP>                               │
│                                                                          │
│  [Tunnel Server]           [Execution Core]       [Broker Runtime]       │
│  • SSH Tunnel Gateway      • Cerberus Gateway     • Headless MT5 (Wine)  │
│  • Port 8001 Endpoint      • Atlas Execution Core • Vantage Demo/Live    │
│  • Physical Read Guard     • Watchdog Monitor     • Real-time Ticks/Bars │
│                                                                          │
│  [Spec Pull-Sync Engine]                          [Admin Console]        │
│  • quantara-spec-sync                              • AtlasBot (@quant0)   │
│  • Telemetry Push                                 • Direct Trade Control │
└──────────────────────────────────────────────────────────────────────────┘
```

### Network Hardening & Isolation Measures
1. **ADR-23 Strict Read-Only Tunnel**: The Research Node connects to the Gateway VPS through `127.0.0.1:8002` (forwarded to internal `<GATEWAY_VPC_IP>:8001`). The Research Node holds zero trading authorization keys; requests are restricted exclusively to `GET /tick`, `GET /candles`, and `GET /health`.
2. **Reverse Pull Synchronization**: The Gateway VPS executes a systemd timer (`quantara-spec-sync.timer`) that pulls approved strategy specs from the Research Node and returns live telemetry (`soak_metrics.json`) via authorized rsync over SSH.
3. **Bot Instance Separation**: Telegram bot tokens are strictly isolated per node to avoid long-polling `409 Conflict` errors:
   - `@quantara2_bot` (StrategyBot): Runs exclusively on the Research Node, connected to the research database.
   - `@quantara0_bot` (Atlas AdminBot): Runs exclusively on the Gateway VPS inside `quantara-gateway.service`, interfacing directly with live MT5 execution.

---

## 4. Relational Database Architecture (PostgreSQL 16)

Quantara utilizes PostgreSQL 16 configured with pure UUID primary keys, UTC timestamps, JSONB metadata, and strict schema isolation.

```
PostgreSQL Cluster: quantara_dev (Production) & quantara_test (Isolated Sandbox)
 ├── market_data        -> Ingestion manifests, tick anomalies, provider benchmarks
 ├── chronos            -> Real-time feature cache, multi-timeframe bar summaries
 ├── experiments        -> Strategy knowledge base, AI failure analyses, learned rules
 ├── fortress           -> Pre-trade risk evaluation audits, kill-switch transitions
 ├── cerberus           -> Order intents, broker state records, execution journals
 └── trading            -> Live positions, paper accounts, forward soak performance
```

### Core Database Schemas & Schemas Map
* `experiments.strategy_knowledge_base`: Append-only repository of all formulated hypotheses, compile outcomes, WFO fold metrics, Monte Carlo results, and distilled LLM diagnostic rules.
* `cerberus.order_records`: Immutable ledger of every order intent dispatched to MT5, containing client order IDs, broker ticket numbers, Adverse Quantized prices, and slippage records.
* `fortress.risk_evaluations`: Comprehensive pre-trade logs recording exact pass/reject status across all 5 risk tiers, capturing rejection reasons and metric snapshots.
* `trading.soak_metrics`: Persistent real-time performance telemetry tracking forward soak days, trade counts, realized Sharpe ratios, Kelly fractions, and drawdowns.

---

## 5. Market Data Engine & High-Resolution Parquet Archives

Quantara enforces institutional data integrity. All walk-forward research and backtesting are backed by local Snappy-compressed columnar Parquet files stored in `data/historical/`.

### Parquet Archive Schema Specification
```
Field               Type               Description
--------------------------------------------------------------------------------------
timestamp           INT64 (ns/ms)      Bar start time in UTC Epoch
open                DECIMAL(18,8)      Bar open price
high                DECIMAL(18,8)      Bar high price
low                 DECIMAL(18,8)      Bar low price
close               DECIMAL(18,8)      Bar close price
volume              DECIMAL(18,4)      Tick volume / traded contracts
bar_end             INT64 (ns/ms)      Bar close time (exact decision boundary)
```

### Data Quality & Elimination of External Contamination
* **Complete Removal of Unreliable Scrapers**: `yfinance` is fully eradicated from all critical paths to eliminate unadjusted splits, timezone shifts, and synthetic futures pricing.
* **Institutional Spot Parity**: Gold (`XAU/USD`) uses pure OTC spot pricing; Forex pairs use interbank tick streams matching Vantage execution conditions.
* **Continuous Integrity Verification**: Parquet archives undergo automated checks verifying monotonicity of timestamps, zero negative volume, high $\ge \max(\text{open}, \text{close})$, and low $\le \min(\text{open}, \text{close})$.

---

## 6. Real-Time Feature Engine (CHRONOS) & Indicator Math

The CHRONOS feature engine (`src/quantara/features/`) computes multi-timeframe signals deterministically. Builtin indicators are vectorized and cached bar-by-bar:

### Feature Registry Specifications
```
Indicator Key               Subfields Exposed                               Mathematical Basis
------------------------------------------------------------------------------------------------------------------
ema                         val, fast, slow                                 Exponential smoothing with multiplier k = 2/(N+1)
rsi                         val                                             Wilder's smoothed relative strength index
atr                         val                                             True Range: max(H-L, |H-Cp|, |L-Cp|)
bollinger                   upper, lower, middle, stddev                    SMA ± k * sample standard deviation
donchian                    upper, lower, middle                            N-bar rolling highest high and lowest low
liquidity_sweep             sweep_high, sweep_low, swing_high, swing_low     Liquidity run beyond N-bar extreme with fast reclaim
asian_range_fade            asian_high, asian_low, asian_mid, buy_l1, sell_l1 Asian session (00:00-08:00 UTC) range boundary fade
order_block                 is_ob, ob_high, ob_low, mean_threshold          Institutional displacement candle with unmitigated zone
fvg                         is_fvg, bullish_gap, bearish_gap, consequent_enc 3-bar price imbalance gap and 50% equilibrium
mtf_bias                    val (+1, -1, 0)                                 Higher-timeframe EMA trend alignment proxy
mtf_consensus               alignment, score, divergence, trend_strength    Multi-timeframe momentum consensus voting
```

---

## 7. The Autonomous 24/7 Alpha Factory & WFO Lab

The Alpha Factory operates continuously under the direction of **Hermes** (`hermes-orchestrator`), systematically generating hypotheses, compiling domain-specific strategy specifications, and running adversarial statistical evaluations.

### The Autonomous Research Cycle Flow
```
┌────────────────────────────────────────────────────────────────────────┐
│                        HERMES RESEARCH SPRINT                          │
│                                                                        │
│  1. Macro Context & Intel Ingestion (News Calendar, Events)            │
│  2. Thompson Sampling Multi-Armed Bandit Selects Asset & Theme         │
│  3. Past Institutional Failure Memory Ingestion (Learned Rules)        │
│  4. Structured Hypothesis Synthesis (LLM Structured Output)            │
│  5. Deterministic Compilation into StrategySpec (AST Validation)       │
│  6. Causal Closed-Bar Pre-Flight Signal Density Test                   │
│  7. 5-Fold Walk-Forward Optimization (WFO) Engine                      │
│  8. 1,000-Trial Monte Carlo Permutation Placebo Test                   │
│  9. Cryptographic Holdout Evaluation (JUDGE Enclave)                   │
│ 10. Automated Failure Diagnosis & Knowledge Base Ingestion            │
│ 11. Multi-Channel Alert Dispatch (Discord & Telegram)                  │
└────────────────────────────────────────────────────────────────────────┘
```

### Thompson Sampling Multi-Armed Bandit
Allocation of research compute across `(Symbol, Timeframe, Theme)` tuples is guided by an adaptive Bayesian Thompson Sampling engine:
$$\theta_k \sim \text{Beta}(\alpha_k, \beta_k)$$
Arms that yield positive walk-forward Sharpe ratios and low decay are reinforced ($\alpha \leftarrow \alpha + r$), while overfitted or stagnant regimes are penalized ($\beta \leftarrow \beta + (1-r)$).

---

## 8. The 5-Gate Statistical Validation Council (ADR-14 & ADR-37)

A strategy hypothesis must pass all 5 gates sequentially to earn promotion into forward soak testing:

```
┌────────────────────────────────────────────────────────────────────────┐
│                   5-GATE VALIDATION COUNCIL GATES                      │
├────────────────────────────────────────────────────────────────────────┤
│ GATE 1: Deterministic Compilation & AST Schema Invariant Gate          │
│   • Typed operator verification; no circular or boolean-as-numeric     │
│   • Parameter bounds validation (bounded search space)                 │
├────────────────────────────────────────────────────────────────────────┤
│ GATE 2: Closed-Bar Pre-Flight Signal Density Gate                      │
│   • Must generate ≥ 30 raw trade signals over the dataset              │
│   • Fail-closed short-circuit prevents wasting WFO compute on dead code│
├────────────────────────────────────────────────────────────────────────┤
│ GATE 3: 5-Fold Walk-Forward Optimization (WFO) Decay Gate              │
│   • Anchored / Rolling out-of-sample test across 5 chronological folds │
│   • Generalization Ratio: OOS Sharpe / IS Sharpe ≥ 0.50                │
│   • Out-of-sample Sharpe Ratio ≥ 1.00 (≥ 1.30 for Gold/Crypto)         │
├────────────────────────────────────────────────────────────────────────┤
│ GATE 4: 1,000-Iteration Monte Carlo Placebo Gate                       │
│   • Bar-order permutation test destroys serial correlation             │
│   • Strategy must outperform 95% of placebo distributions (p < 0.05)   │
├────────────────────────────────────────────────────────────────────────┤
│ GATE 5: Cryptographic Holdout Verification Gate (JUDGE Enclave)        │
│   • Single-shot sealed holdout burn authenticated via HMAC-SHA256      │
│   • Maximum 50 holdout looks per partition epoch (ADR-37)              │
│   • Deflated Sharpe Ratio (DSR) corrected for effective trials N_eff   │
└────────────────────────────────────────────────────────────────────────┘
```

---

## 9. Pre-Trade Risk Fortress & Capital Preservation (ADR-18)

Every paper and live order intent is scrutinized by the **FORTRESS** pre-trade risk engine before touching any execution interface:

```
Order Intent ──► [ Tier 1: System Level ] ──► Kill-switch check & emergency stop
                     │ PASS
                 [ Tier 2: Market Level ] ──► Data freshness & maximum spread check
                     │ PASS
                 [ Tier 3: Account Level ] ──► Drawdown cap (≤4%) & daily loss (≤2.5%)
                     │ PASS
                 [ Tier 4: Order Level ]  ──► Notional min/max bounds & price bands
                     │ PASS
                 [ Tier 5: Position Level ] ──► Correlation limit & max leverage
                     │ PASS
             ApprovedOrderIntent (Cryptographically Signed Token)
```

---

## 10. Forward Soak Execution Cockpit & Paper Pipeline ($100k Portfolio)

Quantara operates a live paper execution pipeline (`quantara-paper-pipeline.service`) executing across a \$100,000 baseline capital pool:

```
Account Snapshot:       QUANTARA_PAPER_V2
Target Track:           PAPER_RESEARCH (Option B Forward Soak)
Active Fleet:           56 Active Enrolled Strategy Models (49 Promoted)
Feed Mode:              LIVE_FEED (Streaming Vantage MT5 Ticks & Closed Bars)
Evaluation Cadence:     Every 60 Seconds
Nominal Starting Equity: $100,000.00 USD
```

### Forward Soak Invariants
1. **Live Feed Strictness**: Forward soak telemetry strictly counts trades executed under `LIVE_FEED` mode. Replay trades are permanently excluded from Option B graduation metrics.
2. **Causal Order Matching**: Signals evaluate on closed bars; limit and stop orders simulate adverse slippage with tick-level verification against live broker prices.
3. **Automated Risk Reconciliation**: Account equity, margin utilization, and floating P&L reconcile against the broker state on every cycle.

---

## 11. Option B Institutional Graduation Engine (ADR-35)

Strategies operating in the forward soak cockpit are continuously evaluated by the **Lifecycle Supervisor** (`quantara-lifecycle-supervisor.service`) against the locked **Option B Graduation Gate**:

$$\begin{aligned}
\text{Requirement 1: Completed Forward Trades} &\ge 20 \text{ trades under LIVE\_FEED} \\
\text{Requirement 2: Calendar Distribution} &\ge 10 \text{ distinct trading days} \\
\text{Requirement 3: Out-of-Sample Sharpe Ratio} &\ge 1.30 \text{ (Conservative Lower Bound)} \\
\text{Requirement 4: Realized Kelly Fraction} &f^* = \frac{p \cdot b - q}{b} \ge 0.05 \\
\text{Requirement 5: Van Tharp System Quality} &\text{SQN} = \sqrt{\min(N, 100)} \times \frac{\mu}{\sigma} \ge 2.00 \\
\text{Requirement 6: Realized Drawdown} &\le 4.00\% \text{ (and } \le 0.8\times \text{backtest max DD)}
\end{aligned}$$

Strategies that breach drawdown limits or experience severe performance decay are automatically transitioned into `QUARANTINE` or `RETIRED` status.

---

## 12. Live Execution Gateway & Headless MT5 Architecture

The live execution gateway runs on the isolated Gateway VPS, hosting MetaTrader 5 inside an optimized, headless Wine 9.0 environment:

```
                      Gateway VPS Execution Core
┌────────────────────────────────────────────────────────────────────────┐
│  quantara-gateway.service (Quantara Live Daemon)                       │
│    ├── Cerberus Gateway & Order Router                                │
│    ├── Live Watchdog & Capital Protection Engine                       │
│    └── Telegram AtlasBot (@quantara0_bot)                              │
├────────────────────────────────────────────────────────────────────────┤
│  quantara-mt5-bridge.service (FastAPI Wine-Python Bridge)              │
│    ├── Windows MetaTrader 5 Python Library (Wine 9.0)                  │
│    ├── Unix Socket / HTTP Server (Port 8001)                           │
│    └── Direct Vantage Markets Live/Demo Connector                      │
├────────────────────────────────────────────────────────────────────────┤
│  quantara-spec-sync.timer (ADR-23 Pull-Sync Engine)                    │
│    ├── Pulls approved Strategy Specs from Research Node (<RESEARCH_VPC_IP>)   │
│    └── Pushes soak_metrics.json telemetry to Research Node             │
└────────────────────────────────────────────────────────────────────────┘
```

---

## 13. Institutional Observability, Discord & Telegram Consoles

Quantara provides complete multi-channel transparency for operations, risk monitoring, and strategic decisions:

### Discord Telemetry Cockpit
* `#judge-verdicts`: Real-time cryptographic verdicts from the 5-Gate Validation Council.
* `#hypothesis-intake`: Stream of formulated strategy hypotheses, economic rationales, and parameters.
* `#system-health`: Automated heartbeat telemetry, VPC tunnel status, and latency benchmarks.
* `#sentinel-alerts`: High-priority operational notifications (kill-switch trips, drawdown warnings).

### Telegram Bot Architecture
* **`@quantara0_bot` (Atlas Admin Console)**: Hosted on Gateway VPS. Provides administrative commands (`/status`, `/balance`, `/positions`, `/kill`, `/pause`, `/resume`).
* **`@quantara2_bot` (Alpha Factory Strategy Bot)**: Hosted on Research Node. Provides real-time strategy queries, Option B graduation status, and Thompson bandit telemetry.

---

## 14. Complete Architectural Decision Records Matrix (ADR-01 to ADR-37)

| ADR ID | Title | Core Architectural Mandate |
| :--- | :--- | :--- |
| **ADR-01** | Historical Market Data Provider | Primary institutional feed with Parquet storage; yfinance removed. |
| **ADR-02** | Initial Market Universe | Universe restricted strictly to FX Majors, Gold, BTC, ETH. |
| **ADR-03** | Canonical Instrument Identity | Immutable UUID mapping per symbol and asset class. |
| **ADR-04** | Time & Calendar Semantics | Nanosecond UTC timestamps; market session calendars. |
| **ADR-05** | Native vs Resampled Timeframes | Raw ticks resampled to standard M5, M15, H1 closed bars. |
| **ADR-06** | Volume Semantics | Explicit separation of tick volume vs real contract volume. |
| **ADR-07** | Raw Data Retention | Unmodified raw broker tick feeds stored in append-only storage. |
| **ADR-08** | Experiment Metrics | Standardized evaluation metrics: Sharpe, Sortino, SQN, Max DD. |
| **ADR-09** | Quarantine Journal | Systematic isolation of underperforming or degraded models. |
| **ADR-10** | Research Isolation | Sandboxed execution preventing test state contamination. |
| **ADR-11** | Strategy JSON Specification | Declarative, versioned JSON DSL specifications for all models. |
| **ADR-12** | Pure Decimal Numerical Policy | Strict `Decimal(str(...))` math; zero float representation. |
| **ADR-13** | Validation Partitioning | Chronological walk-forward splits; sealed holdout protection. |
| **ADR-14** | Causal Execution Realism | Closed-bar decision at $t$, fill on bar $t+1$ open. Adverse rounding. |
| **ADR-15** | Role Separation & Security | Strict RBAC for automated agents and operational roles. |
| **ADR-16** | Realtime Market State Chronos | Unified live quote and feature cache state machine. |
| **ADR-17** | Canonical Order Intent | Deterministic order intent generation with UUID tracking. |
| **ADR-18** | Pre-Trade Fortress Risk Authority | 5-tier pre-trade risk evaluation with automated rejection. |
| **ADR-19** | Idempotency Architecture | Unique deduplication keys prevent accidental double-execution. |
| **ADR-20** | Unknown State Reconciliation | Automated crash recovery and broker position reconciliation. |
| **ADR-21** | Paper Execution Realism | Forward soak execution simulating realistic slippage and spread. |
| **ADR-22** | Feature Context Parity | Identical feature math across backtest, paper, and live. |
| **ADR-23** | Dual-Node VPS Air-Gap Isolation | Gateway VPS strictly read-only from Research Node. |
| **ADR-24** | Kill-Switch Semantics | Multi-stage kill switches with automated circuit breakers. |
| **ADR-25** | Broker Adapter Abstraction | Pluggable interface isolating core trading from broker APIs. |
| **ADR-26** | Execution Journaling Causality | Append-only event store for every order, quote, and fill. |
| **ADR-27** | Execution Drift Detection | Real-time tracking of fill discrepancies against backtest expectations. |
| **ADR-28** | Live Broker Integration | Headless MetaTrader 5 bridge running under Wine. |
| **ADR-29** | Live Credentials Vault | Encrypted credential storage separated from version control. |
| **ADR-30** | Telegram Alerting | Instant multi-channel alerts for risk events and daily digests. |
| **ADR-31** | Hard Drawdown Policy | Hard 10% account stop; automated 4% internal risk throttling. |
| **ADR-32** | Adversarial Validation Upgrade | 5-Gate Validation Council with 1,000-trial Monte Carlo placebos. |
| **ADR-33** | Portfolio Selection & Soak Quality | Multi-asset regime conditioning and soak distribution rules. |
| **ADR-34** | Test Database Isolation | Strict separation between `quantara_dev` and `quantara_test`. |
| **ADR-35** | Option B Graduation Rigor | Locked 6-criteria graduation gate; exclusion of replay trades. |
| **ADR-36** | Prop-Firm Sandbox & Auto-Throttle | Contractual drawdown compliance (5% daily, 10% max). |
| **ADR-37** | Validation Integrity & Scopes | Fast-screening vs full promotion; 50-look holdout budget. |

---

## 15. Engineering & Quantitative Challenges, Institutional Solutions, and Strategic Growth Roadmap

### Comprehensive Challenges & Institutional Solutions Matrix

| Domain | Operational / Quantitative Challenge | Root Cause Analysis | Institutional Solution Implemented | Future Scaled Enhancement |
| :--- | :--- | :--- | :--- | :--- |
| **Execution** | **Forward Soak Trade Accumulation (Gate 02)** | Strategies with strict multi-filter rules execute infrequently in low-volatility regimes. | Enrolled 56 diverse strategies across 6 pairs; dynamic spread verification; active live-feed soak. | Implement adaptive volatility thresholding to maintain steady trade frequency across quiet regimes. |
| **Simulation** | **Execution Realism & Slippage Underestimation** | Naive backtests assume mid-price fills with zero slippage and zero spread expansion. | Implemented Adverse Quantized Pricing (`ROUND_UP`/`ROUND_DOWN`) and $1.5\times$ spread stress testing. | Integrate dynamic L2 order book depth models and realized broker slippage feedback loops. |
| **Alpha Research** | **Holdout Budget Peeking & Multiplicity Leakage** | Repeated hypothesis evaluation against holdout data creates false discovery ($p$-hacking). | ADR-37 sealed holdout budget (50 looks max per epoch); global trial tracking for Deflated Sharpe Ratio. | Automate partition epoch rotation and synthetic market data generation for out-of-sample holdout renewal. |
| **Risk Control** | **Regime Shift & Macro Shock Dislocations** | High-impact events (FOMC, CPI, NFP) trigger extreme volatility spikes causing slippage blowout. | Automated news blackout filter; FinRL turbulence index; Al Brooks 3-stage market cycle regime gate. | Ingest real-time Polymarket macroeconomic event probabilities to dynamically adjust pre-event margin buffers. |
| **Architecture** | **Dual-Node VPS Air-Gap Integrity** | Research Node requires live data feeds without possessing live broker execution rights. | ADR-23 encrypted tunnel with client-side read-only guard; rsync pull-sync driven by Gateway VPS timer. | Deploy physical reverse-proxy on Gateway VPS rejecting all mutating HTTP routes from the tunnel IP. |
| **Portfolio** | **Single-Theme Correlation Concentration** | Multiple strategies concurrently generating signals on correlated pairs (e.g. EUR/USD + GBP/USD). | Implemented pairwise correlation matrix pruning ($\rho < 0.60$) and multi-asset diversification rules. | Deploy Phase 8 Multi-Asset Risk Parity engine weighting allocations by rolling inverse realized volatility. |

### Strategic Perspective on Growth & Capital Scaling

```
                         THE QUANTARA CAPITAL SCALING ROADMAP
┌─────────────────────────────────────────────────────────────────────────────────┐
│ STAGE 1: $100k Live Paper Forward Soak (Current Phase)                          │
│   • Objective: Accumulate ≥ 20 live trades per strategy under LIVE_FEED         │
│   • Capital: $100,000 Simulated Paper Pool on live Vantage MT5 pricing          │
│   • Milestone: Option B Graduation (Sharpe ≥ 1.30, SQN ≥ 2.0, Drawdown ≤ 4%)     │
├─────────────────────────────────────────────────────────────────────────────────┤
│ STAGE 2: Controlled Micro-Live Capital Deployment ($1k – $5k)                   │
│   • Objective: Verify live broker fill mechanics, slippage drift, and latency   │
│   • Capital: $1,000 to $5,000 real capital on Vantage Markets live account      │
│   • Allocation: Conservative 0.25% risk per trade across graduated strategies   │
├─────────────────────────────────────────────────────────────────────────────────┤
│ STAGE 3: Prop-Firm Evaluation Fleet ($500k – $1M+ Allocation)                   │
│   • Objective: Exploit external evaluation challenge capital with zero balance  │
│     sheet downside                                                              │
│   • Engine: PropSimulator sandbox enforcing 2.5% daily loss and 4% total DD     │
│   • Fleet: Multi-account deployment across tier-1 prop firms (FTMO, etc.)       │
├─────────────────────────────────────────────────────────────────────────────────┤
│ STAGE 4: Institutional Multi-Asset Fund Scaling ($5M – $25M)                    │
│   • Objective: Full institutional deployment with continuous autonomous alpha   │
│   • Engine: Phase 8 Multi-Asset Risk Parity & Autonomous Hypothesis Sprints     │
│   • Universe: Fully diversified Forex, Gold, and Crypto portfolio               │
└─────────────────────────────────────────────────────────────────────────────────┘
```

---

## 16. Operational Runbook & Emergency Response

### Process Inspection & Daemon Control
```bash
# Check status of all active background user daemons
systemctl --user status quantara-paper-pipeline.service \
                        quantara-lifecycle-supervisor.service \
                        quantara-gateway-tunnel.service \
                        quantara-strategy-bot.service \
                        quantara-discord.service

# Inspect live paper trading execution logs
tail -f /opt/quantara/log/paper_pipeline.log

# Monitor continuous Hermes Alpha Orchestrator sprints
tmux attach-session -t hermes-orchestrator

# Verify end-to-end MT5 Gateway connectivity via tunnel
curl -s http://127.0.0.1:8002/health
curl -s http://127.0.0.1:8002/tick/EURUSD
curl -s http://127.0.0.1:8002/tick/XAUUSD
curl -s http://127.0.0.1:8002/tick/BTCUSD
```

### Emergency Incident Response (Kill Switch)
In the event of market dislocation or anomalous broker behavior:
1. **Immediate Execution Freeze (Telegram)**: Send `/kill` or `/pause` to `@quantara0_bot` to trigger the Fortress emergency stop.
2. **Emergency Position Flattening**: Send `/flatten` to `@quantara0_bot` to instantly close all open exposures at market.
3. **Gateway Emergency Stop**:
   ```bash
   ssh <GATEWAY_VPC_IP> "sudo systemctl stop quantara-gateway.service"
   ```

---

## 17. Multi-Agent Governance & Organization Roster

```
                           👔 Jay (Founder & CIO)
               Sets Targets, Approves Policies, Monitors Dashboard
                                     │
       ┌─────────────────────────────┼────────────────────────────┬────────────────────────────┐
       │                             │                            │                            │
🧠 Hermes                     🛡️ Lifecycle Supervisor       📈 Atlas / Paper Pipeline    🌐 Strategy Crawler
(Lead Quant Researcher)       (Chief Risk Officer)          (Head of Execution)          (Research Scout)
Autonomous Hypothesis         Enforces Option B,            Vantage MT5 & Forward        Continuous Ingestion of
& Alpha Sprints               Monitors Soak, Quarantines    Soak Order Routing           External Models & Data
       │                             │
       ▼                             ▼
Alpha Factory WFO             Vantage MT5 Live
Validation Lab                Graduation
```

### Official Agent Roster
* **Jay (Founder & CIO)**: Final authority on strategy enrollment, capital authorization, and risk parameter bounds.
* **Hermes (Lead Quant Researcher)**: Directs 24/7 autonomous hypothesis formulation, bandit allocations, and WFO backtesting.
* **Lifecycle Supervisor (Chief Risk Officer)**: Enforces the Option B graduation gate every 60 seconds, monitoring drawdown and forward soak distribution.
* **Atlas / Paper Pipeline (Head of Execution)**: Manages real-time market data ingestion, order routing, and causal trade execution across the \$100k forward soak portfolio.
* **Judge & Sentinel Council**: Cryptographic validation enclave enforcing single-shot holdouts, multiplicity limits, and zero-leakage research boundaries.

---
*End of Quantara System Handbook v3.0.*
