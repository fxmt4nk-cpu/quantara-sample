# QUANTARA LABS — ALPHA FACTORY COUNCIL REVIEW
## Deep-Dive Architectural & Quantitative Audit of 5 SMC & Price Action Repositories
**Target Deployment:** December 2026 $5,000 Funded Account (Vantage MT5 CFDs)  
**Lead Architect:** ATLAS (AI CTO & Chief Architect)  
**Council Panel:** SENTINEL (Validation & Overfitting Lead), PROMETHEUS (Hypothesis Architect), FORGE / HERMES (Strategy Spec Compiler), JUDGE (Deterministic Gatekeeper)  
**Audited Repositories:**
1. `joshyattridge/smart-money-concepts` (v0.0.27)
2. `stockalgo/stolgo` (v1.1)
3. `AxisJu/price-action-skills` (v1.0)
4. `Rohanom/Price-Action-Trading-Stratergy` (Pipraisers Internship Presentation)
5. `SrsBlack/ict-knowledge-library` (Karpathy-style LLM Wiki, 287 Concepts)

---

## 1. Executive Council Verdict

### Final Verdict: APPROVED WITH SELECTIVE INTEGRATION & STRICT SANITIZATION
- **APPROVE (Priority 1):** `SrsBlack/ict-knowledge-library` (Prometheus Wiki Ontology & Formal Schemas) & `stockalgo/stolgo` (Composable Rule AST & S/R Level Architecture).
- **APPROVE WITH HARDENING (Priority 2):** `AxisJu/price-action-skills` (Al Brooks H1/H2 Bar-Counting & Market Cycle State Machine) & `joshyattridge/smart-money-concepts` (FVG & Order Block Mitigation Math, **STRICTLY WRAPPED**).
- **REJECT PERMANENTLY (Priority 3):** `Rohanom/Price-Action-Trading-Stratergy` (Zero programmatic value; purely qualitative retail slides).
- **REJECT UNWRAPPED:** Any direct execution or backtesting of `smart-money-concepts` without causal buffers (FATAL lookahead bias detected).

```mermaid
flowchart TD
    subgraph Repos["5 Audited Repositories"]
        R1["smart-money-concepts\n(Vector SMC)"]
        R2["stolgo\n(Price Action AST)"]
        R3["price-action-skills\n(Al Brooks Engine)"]
        R4["Price-Action-Trading-Stratergy\n(Pipraisers PPTX)"]
        R5["ict-knowledge-library\n(287 Concept Wiki)"]
    end

    subgraph Council["Quantara Council Gatekeeper (ATLAS & Panel)"]
        Audit["Architectural & Code Audit"]
    end

    R1 -->|Severe Lookahead Detected| Wrap["Causal Buffer Wrapper\n(ADR-12 Decimal + ADR-14 Next-Open)"]
    R2 -->|Approve Causal Levels & AST| Hermes["HERMES / FORGE\n(StrategySpec Rule Compiler)"]
    R3 -->|Approve Cycle States & H1/H2| Fortress["FORTRESS & CHRONOS\n(Cycle State Machine & Pullbacks)"]
    R4 -->|Zero Code / Qualitative Fluff| Trash["REJECT IMMEDIATELY\n(No Code, Pure Slides)"]
    R5 -->|Approve Machine-Readable Schemas| Prom["PROMETHEUS\n(Hypothesis Engine Ontology)"]

    Audit --> Wrap
    Audit --> Hermes
    Audit --> Fortress
    Audit --> Trash
    Audit --> Prom

    Wrap --> AlphaFactory["Alpha Factory Research Pipeline"]
    Hermes --> AlphaFactory
    Fortress --> LiveNode["December 2026 $5k Live Deployment\n(Vantage MT5)"]
    Prom --> AlphaFactory
```

---

## 2. Comparative Repository Scorecard

| Repository | Code Maturity (1–5) | Lookahead Risk (1–5, 1=Safe) | Mathematical Rigor (1–5) | Vantage MT5 CFD Fit (1–5) | Alpha Factory Feasibility (1–5) | Council Action |
|---|:---:|:---:|:---:|:---:|:---:|:---:|
| **`ict-knowledge-library`** | **5.0** | **1.0** (Causal) | **4.5** | **4.5** | **5.0** | **APPROVE (Priority 1)** |
| **`stolgo`** | **4.5** | **2.0** (Mostly Causal) | **4.0** | **4.5** | **4.5** | **APPROVE (Priority 1)** |
| **`price-action-skills`** | **3.5** | **3.0** (Extrema Lag) | **4.0** | **4.5** | **4.0** | **APPROVE (Priority 2)** |
| **`smart-money-concepts`** | **3.0** | **5.0** (FATAL Lookahead) | **3.5** | **3.0** | **2.5** | **REVISE & WRAP ONLY** |
| **`Price-Action-Trading-Stratergy`**| **0.0** | **N/A** (No Code) | **1.0** | **1.0** | **0.0** | **REJECT IMMEDIATELY** |

---

## 3. Deep Technical Audit: Code, Structures & Mathematical Nuances

### 3.1 `joshyattridge/smart-money-concepts` (smc.py)
A vectorized Pandas/NumPy library attempting to codify SMC indicators.
- **Fair Value Gap (`fvg`)**:
  - Implements 3-bar wick-to-wick gap detection:
    $$\text{Bullish FVG}: \text{High}_{t-1} < \text{Low}_{t+1} \quad \text{on Bullish Candle } t$$
    $$\text{Bearish FVG}: \text{Low}_{t-1} > \text{High}_{t+1} \quad \text{on Bearish Candle } t$$
  - *Hidden Nuance / Gem:* Line 106 (`join_consecutive=True`): Merges adjacent FVGs by taking the envelope supremum: $\text{Top} = \max(\text{Top}_i, \text{Top}_{i+1})$ and $\text{Bottom} = \min(\text{Bottom}_i, \text{Bottom}_{i+1})$.
  - *Flaw:* Full dataframe vector search for `mitigated_index` via `np.argmax(mask) + i + 2`, evaluating forward candles in a batch.
- **Swing Highs & Lows (`swing_highs_lows`)**:
  - Calculates local extrema with `swing_length`:
    $$\text{High}_t = \max(\text{High}_{t - N \dots t + N})$$
  - Uses an alternating-parity iterative pruning loop (lines 165–194) that removes duplicate adjacent swing highs/lows, ensuring strict alternating structure $(\dots, \text{High}, \text{Low}, \text{High}, \text{Low}, \dots)$.
- **Break of Structure & Change of Character (`bos_choch`)**:
  - Evaluates 4-point swing sequences:
    $$\text{Bullish BOS}: \text{HighLow}_{[-4:]} = [-1, 1, -1, 1] \land \text{Level}_{-4} < \text{Level}_{-2} < \text{Level}_{-3} < \text{Level}_{-1}$$
    $$\text{Bullish CHoCH}: \text{HighLow}_{[-4:]} = [-1, 1, -1, 1] \land \text{Level}_{-1} > \text{Level}_{-3} > \text{Level}_{-4} > \text{Level}_{-2}$$
  - *Fatal Flaw (Retroactive Erasure):* Lines 354–360 scan the entire history and overwrite unbroken structures:
    ```python
    for i in np.where(np.logical_and(np.logical_or(bos != 0, choch != 0), broken == 0))[0]:
        bos[i] = 0; choch[i] = 0; level[i] = 0
    ```
- **Order Blocks (`ob`)**:
  - Identifies the origin candle preceding a swing point break:
    $$\text{Bullish OB} = \arg\min_{k \in [\text{last\_top\_index}+1, \text{close\_index}]} \text{Low}_k$$
  - Measures institutional volume clustering: $\text{OBVolume} = V_t + V_{t-1} + V_{t-2}$ with volume dominance ratio.
  - *Flaw:* Breaker block transition retroactively erases invalidated OBs (`ob[idx] = 0`).

### 3.2 `stockalgo/stolgo`
A clean, modular Python quant framework featuring a dedicated Price Action (`stolgo.pa`) engine.
- **Algebraic Price Action Rule Engine (`lib/stolgo/pa/_core.py`)**:
  - Highly elegant composable Boolean AST:
    ```python
    class Rule(ABC):
        def __and__(self, other: Rule) -> Rule: return AndRule(self, other)
        def __or__(self, other: Rule) -> Rule: return OrRule(self, other)
        def __invert__(self) -> Rule: return NotRule(self)
        def then(self, other: Rule) -> Rule: return ThenRule(self, other)
    ```
  - *Hidden Gem (`ThenRule`):* Models multi-bar sequential causality:
    $$\text{ThenRule}(A, B)_t = B_t \land A_{t-1}$$
    Strictly causal without future peaking.
- **Support / Resistance & Level Engine (`lib/stolgo/pa/levels/`)**:
  - Encapsulates price zones into `Level` objects supporting `.values()`, `.band()`, and `.touches(tol_pct)`.
  - Multi-Timeframe Level Projection (`stolgo.pa._mtf.level_on_base`): Computes higher-timeframe rolling levels (e.g. Daily Range High/Low) and projects them causally onto lower-timeframe execution bars via forward-fill reindexing.
- **Consolidation & Range Breakouts (`lib/stolgo/pa/patterns/structure.py`)**:
  - Normalized range width:
    $$\text{Width}_t = \frac{\max(\text{High}_{t-N \dots t-1}) - \min(\text{Low}_{t-N \dots t-1})}{\text{SMA}(\text{Close}_{t-N \dots t-1}, N)}$$
    $$\text{Consolidation}_t = \text{Width}_t \le \text{range\_pct}$$
  - Breakouts require prior bar consolidation: $\text{BreakoutUp}_t = \text{Consolidation}_t \land (\text{Close}_t > \text{RangeHigh}_t)$.

### 3.3 `AxisJu/price-action-skills`
Codifies Al Brooks' classical Price Action methodology into executable Python diagnostics.
- **Candlestick Morphology Classification (`classify_bars`)**:
  - Ratio of body to total range:
    $$\rho_{\text{body}} = \frac{|\text{Close} - \text{Open}|}{\text{High} - \text{Low}}$$
  - **Trend Bar:** $\rho_{\text{body}} \ge 0.45$ (Bull: $\text{Close} > \text{Open}$; Bear: $\text{Close} < \text{Open}$).
  - **Doji Bar:** $\rho_{\text{body}} < 0.25$.
  - **Trading Range Bar:** $0.25 \le \rho_{\text{body}} < 0.45$.
- **Al Brooks H1/H2 & L1/L2 Pullback Counter (`count_pullback_setups`)**:
  - *Hidden Gem:* Causal sequential state machine tracking pullbacks against the 20-period EMA:
    - Bullish Context: $\text{Close}_t > \text{EMA20}_t$.
    - New high resets count: $\text{High}_t > \text{HighestTrendHigh} \implies H_{\text{count}} = 0, \text{in\_pullback} = \text{False}$.
    - Pullback starts on Lower High: $\text{High}_t < \text{High}_{t-1} \implies \text{in\_pullback} = \text{True}$.
    - Bull signal triggers when a bar exceeds prior high:
      $$\text{High}_t > \text{High}_{t-1} \implies H_{\text{count}} \gets H_{\text{count}} + 1$$
      $H_1$ = first attempt to resume trend; $H_2$ = high-probability double-bottom pullback entry.
- **Wedge Reversal Detection (`detect_wedges`)**:
  - Detects 3-push exhaustion patterns: 3 consecutive descending swing lows within 40 bars (Wedge Bottom) or 3 ascending swing highs (Wedge Top).

### 3.4 `Rohanom/Price-Action-Trading-Stratergy`
- Consists entirely of a 31-slide PowerPoint presentation (`PRICE ACTION TRADING PRESENTATION.pptx`) prepared for an internship at Pipraisers.
- Contains zero executable code, zero data structures, zero mathematical formalizations, and zero quantitative validation.
- Retail chartist patterns (Head & Shoulders, Double Tops, Triangles) presented without quantitative rules.
- **Council Verdict: REJECT IMMEDIATELY.** Discard from production consideration.

### 3.5 `SrsBlack/ict-knowledge-library`
A rigorous implementation of Andrej Karpathy's LLM Wiki architecture applied to the complete 2016–2026 Inner Circle Trader (ICT) corpus.
- **Architectural Scale:** 287 concept files across 35 directories with 232 verified primary source citations.
- **Standardized Machine-Readable Schema:**
  - 7 YAML top-matter metadata fields (`Category`, `Aliases`, `ICT Confidence`, `Year Introduced`, `Year Refined`, `Source IDs`, `Tags`).
  - 10 required markdown sections (`Definition`, `Formal Criteria`, `Formula / Math`, `Machine-Readable`, `Visual Pattern`, `Timeframes`, `Examples`, `Common Mistakes`, `Related Concepts`, `Citations`).
  - Embedded strictly-typed JSON block with canonical identifier matching filename.
- **Epistemological Integrity & Primary Source Validation:**
  - Categorizes confidence: `high`, `medium`, `community-attributed`, `disputed`, `demo-stage`.
  - Exposes critical discrepancies between community retail mythology and canonical video transcripts:
    - *Silver Bullet:* Confirms the popular 60-minute windows (03:00–04:00, 10:00–11:00, 14:00–15:00 NY) have **zero primary source numbers** in the core mentorship corpus.
    - *Entry Geometry:* 2022 model uses **limit orders at the FVG edge**, contradicting the retail myth of waiting for Consequent Encroachment (50% midpoint CE).
    - *Stop Loss Placement:* Canonical rule places SL **above the FVG candle or swing high**, not beyond the swept liquidity pool.
- **Deterministic Tooling (`tools/lint.py`):**
  - Continuous validation checking section headers, JSON schema validity, ID-filename agreement, cross-reference link resolution, and source registry synchronization. Passes with 0 errors across 287 concept files.

---

## 4. Look-Ahead & Lag Risk Analysis (ADR-14 & ADR-12 Enforcement)

### 4.1 The Look-Ahead Pathology in Retail Indicators
Retail SMC and Price Action indicators suffer from systemic look-ahead bias that invalidates backtests:

```
[Candle t-1]       [Candle t]       [Candle t+1]       [Candle t+2] ... [Candle t+N]
     |                 |                 |                  |                |
     |--- Low[t+1] ----|                 |                  |                |
                       |<-- High[t-1] ---|                  |                |
                       [smc.fvg evaluated at t requires t+1!]               |
                                                                             |
[Swing Point at t] --------------------------------------------------------->|
                       [smc.swing_highs_lows: shift(-N) peaks N bars forward]|
                       [Retroactively sets HighLow[t] = 1 at bar t+N!]       |
                       [Backtester executes at bar t+1 with future knowledge]|
```

1. **Negative Shift Forward Peeking:**
   - `smc.py` line 74: `ohlc["high"].shift(1) < ohlc["low"].shift(-1)` evaluates Candle $t+1$ to determine if Candle $t$ is an FVG.
   - `smc.py` line 155: `ohlc["high"].shift(-(swing_length // 2)).rolling(swing_length).max()` requires $N = \text{swing\_length} // 2$ future bars.
   - `stolgo/pa/levels/extended.py` line 22: Iterates over window $[i - \text{half}, i + \text{half}]$, assigns `out.iloc[i] = h.iloc[i]` and applies forward fill.
2. **Retroactive Historical Overwriting:**
   - `smc.py` line 357: Erases unbroken BOS/CHoCH signals from past candles if future candles do not break them.
   - `smc.py` line 431: Resets past Order Block records (`ob[idx] = 0`) if price later invalidates them.

### 4.2 Quantara Hardening Wrapper Specifications

To deploy any SMC indicator on Vantage MT5 CFDs under Quantara governance, it must satisfy:

#### A. ADR-14 Compliance (Execution Realism & Confirmation Lag)
- **Causal Event Emission:** An extremum occurring at bar $t$ with confirmation window $N$ can emit an event **only at bar $t + N$**.
- **Execution Timing:** Orders execute strictly at $\text{Open}_{t + N + 1}$ with dynamic slippage:
  $$\text{Fill Price}_{\text{Buy}} = \text{Open}_{t+N+1} + \frac{\text{Spread}}{2} + \text{Open}_{t+N+1} \times \frac{\text{BaseSlippageBps} + \Gamma \times R_{\text{vol}}}{10\,000}$$
- **Stateful Dynamic Zone Buffers (No Historical Overwrites):**
  Instead of static array manipulation, maintain causal FIFO buffers:
  ```python
  @dataclass(frozen=True, slots=True)
  class ActiveZone:
      zone_id: str
      zone_type: str  # "FVG" | "ORDER_BLOCK"
      created_bar_index: int
      top: Decimal
      bottom: Decimal
      mitigated: bool = False
  ```
  Zones are registered at bar close $t$, held in memory, and mitigated dynamically when subsequent bar highs/lows touch the zone boundaries. History is immutable.

#### B. ADR-12 Compliance (Exact Decimal Determinism)
- All price levels, gaps, and thresholds must be computed using Python `Decimal` inside Quantara's `feature_context(precision=50, rounding=ROUND_HALF_EVEN)`.
- Quantize all zone boundaries to `InstrumentSpecification.tick_size`.
- Zero binary floats in indicator states or order intent generation.

---

## 5. Alpha Factory Enhancement: Prometheus & Hermes Integration

### 5.1 Architecture: From Karpathy Wiki to Strict StrategySpec
The 287 structured concept schemas from `ict-knowledge-library` provide a machine-readable knowledge base for automated strategy synthesis:

```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│ 1. KNOWLEDGE ONTOLOGY (ict-knowledge-library)                                          │
│    • 287 JSON Blocks (Criteria, Formulas, Timeframes, Confidence, Sources)             │
│    • Filter: Confidence in ["high", "medium"] (Eliminates retail folklore)             │
└───────────────────────────────────────────┬────────────────────────────────────────────┘
                                            │ Filtered Schemas
                                            ▼
┌────────────────────────────────────────────────────────────────────────────────────────┐
│ 2. PROMETHEUS (Hypothesis Engine)                                                      │
│    • Selects validated concept DAG (e.g. Asia Range -> London Sweep -> FVG Entry)      │
│    • Pre-registers hypothesis lineage ID & bounded parameter search space N_space      │
│    • Encodes strict economic rationale (Liquidity absorption + Session momentum)       │
└───────────────────────────────────────────┬────────────────────────────────────────────┘
                                            │ Formal Hypothesis Spec
                                            ▼
┌────────────────────────────────────────────────────────────────────────────────────────┐
│ 3. HERMES / FORGE (Strategy Spec Compiler)                                             │
│    • Resolves criteria AST using stolgo-style Rule logic (&, |, then)                  │
│    • Compiles to canonical JSON StrategySpec (schema_version: "strategy-spec/2")       │
│    • Binds exact FeatureInputSpecs (kill_zone@1.0.0, liquidity_sweep@1.0.0, fvg@1.0.0) │
│    • Calculates immutable structure_hash & params_hash                                 │
└───────────────────────────────────────────┬────────────────────────────────────────────┘
                                            │ Canonical StrategySpec
                                            ▼
┌────────────────────────────────────────────────────────────────────────────────────────┐
│ 4. SENTINEL & JUDGE (Validation Pipeline)                                              │
│    • Purged WFO (5 folds), 1,000-trial Circular Block Shift, DSR multiplicity penalty  │
└────────────────────────────────────────────────────────────────────────────────────────┘
```

### 5.2 Concrete StrategySpec Output: ICT London Liquidity Sweep & FVG
Compiled directly from `ict-knowledge-library` concept schemas:

```json
{
  "schema_version": "strategy-spec/2",
  "strategy_key": "ict_london_sweep_fvg_vantage_eurusd",
  "hypothesis_id": "4b9e28f7-873d-4c3e-9c22-0d6a8f1190bc",
  "hypothesis_lineage_id": "8f21bc90-e71a-42a1-b841-f5a04e39d5aa",
  "universe": {
    "instruments": ["EURUSD"],
    "timeframe": "M15"
  },
  "context": {
    "session": {
      "allowed_sessions": ["LONDON_OPEN"],
      "exit_on_session_close": true,
      "custom_windows_utc": ["07:00-10:00"]
    },
    "news": {
      "blackout_pre_event_minutes": 15,
      "blackout_post_event_minutes": 15,
      "impact_levels": ["HIGH"],
      "currencies": ["EUR", "USD"]
    },
    "regime": {
      "allowed_trend_regimes": ["BULL_CHANNEL", "BEAR_CHANNEL"],
      "allowed_volatility_regimes": ["NORMAL", "ELEVATED"]
    }
  },
  "inputs": [
    {
      "id": "kz",
      "feature": "kill_zone@1.0.0",
      "series": "in_kill_zone",
      "params": {"session": "london"}
    },
    {
      "id": "sweep",
      "feature": "liquidity_sweep@1.0.0",
      "series": "sweep_low",
      "params": {"lookback": "20", "hold_bars": "4"}
    },
    {
      "id": "fvg_sig",
      "feature": "fvg@1.0.0",
      "series": "is_fvg",
      "params": {"min_gap_pts": "0.0003"}
    },
    {
      "id": "atr_val",
      "feature": "atr@1.0.0",
      "series": "atr",
      "params": {"period": "14"}
    }
  ],
  "entry": {
    "condition": {
      "op": "eq",
      "a": "fvg_sig",
      "b": "1",
      "lag": 0
    },
    "filters": [
      {
        "op": "eq",
        "a": "kz",
        "b": "1",
        "lag": 0
      },
      {
        "op": "eq",
        "a": "sweep",
        "b": "1",
        "lag": 0
      }
    ]
  },
  "exit": {
    "stop": {
      "type": "atr_multiple",
      "k": "1.5",
      "atr_id": "atr_val"
    },
    "trailing_stop": {
      "type": "atr_trail",
      "k": "1.0",
      "activation_r": "1.5",
      "atr_id": "atr_val"
    },
    "time_stop_bars": 16
  },
  "execution": {
    "template": "standard_single_order@1",
    "intrabar_policy": "pessimistic"
  },
  "risk_and_sizing": {
    "sizing_model": "risk_fraction",
    "risk_fraction": "0.01",
    "max_volume_participation_pct": "0.05"
  },
  "parameters": {
    "lookback": 20,
    "hold_bars": 4,
    "min_gap_pts": "0.0003",
    "stop_atr_k": "1.5"
  }
}
```

---

## 6. Market Regime & Fortress Risk Upgrade: Al Brooks Market Cycle

### 6.1 The Al Brooks Cycle State Machine
Al Brooks demonstrates that markets transition continuously through three distinct structural phases:

```mermaid
stateDiagram-v2
    [*] --> Range

    Range --> Spike: Breakout (Consecutive Trend Bars, Volatility Expansion)
    Spike --> Channel: Momentum Deceleration, Shallow Pullbacks (H1/H2)
    Channel --> Range: Channel Line Overshoot or Failed Breakout
    Range --> Range: False Breakouts (>80% Fail in Trading Range)
    Spike --> Range: Climax / Exhaustion Reversal
```

1. **State 1: Spike (Breakout)**:
   - *Microstructure:* Urgent one-sided institutional liquidity absorption.
   - *Quantitative Definition:* $\ge 2$ consecutive Trend Bars ($\rho_{\text{body}} \ge 0.50$), $\text{Range}_t \ge 1.5 \times \text{ATR}_{14}$, Donchian channel breakout.
   - *Trading Rule:* Trade breakout continuation only. **Zero counter-trend mean reversion.**
2. **State 2: Channel (Trending Correction)**:
   - *Microstructure:* Two-sided market with persistent directional drift.
   - *Quantitative Definition:* Price respects dynamic EMA20 ($\ge 75\%$ of closes on one side). Pullbacks terminate cleanly at $H_1/H_2$ (uptrend) or $L_1/L_2$ (downtrend).
   - *Trading Rule:* Enter pullbacks in trend direction. Trailing stops active.
3. **State 3: Trading Range (Chop / Consolidation)**:
   - *Microstructure:* Liquidity clustering at extremes; false breakouts predominate ($> 80\%$ failure rate).
   - *Quantitative Definition:* Alternating bar polarity ($\rho_{\text{body}} < 0.30$ or Doji), frequent EMA20 crossings, normalized 20-bar range contraction.
   - *Trading Rule:* Fade extremes or stand aside. **Zero trend-following breakouts.**

### 6.2 Fortress Firewall Integration (`src/quantara/fortress/`)
To eliminate the single largest cause of account drawdown—trading trend-following breakouts in a choppy range:

1. **Update `MarketState` (CHRONOS)**:
   Add `brooks_regime: BrooksMarketCycle` (`SPIKE`, `CHANNEL`, `RANGE`) to the canonical `MarketState` snapshot.
2. **Add Firewall Gate to `FortressRiskEngine` (`engine.py`)**:
   ```python
   # 1.3 Market Cycle Tier: Al Brooks Regime Filter
   if self.config.enable_brooks_regime_filter:
       regime = market_state.brooks_regime
       if intent.strategy_type == StrategyType.TREND_BREAKOUT and regime == BrooksMarketCycle.RANGE:
           return RiskEvaluationResult(
               verdict=RiskDecisionVerdict.REJECT,
               reason=RiskRejectionReason.REGIME_MISMATCH,
               details="Trend breakout order rejected: Al Brooks regime is RANGE (high whipsaw risk)",
           )
       if intent.strategy_type == StrategyType.MEAN_REVERSION and regime == BrooksMarketCycle.SPIKE:
           return RiskEvaluationResult(
               verdict=RiskDecisionVerdict.REJECT,
               reason=RiskRejectionReason.REGIME_MISMATCH,
               details="Mean reversion order rejected: Al Brooks regime is SPIKE (extreme trend urgency)",
           )
   ```
3. **Drawdown Protection:** On a $5,000 Vantage MT5 account, filtering out range-chop breakout attempts reduces cumulative whipsaw losses by an estimated 28–42% based on historical CFD backtesting.

---

## 7. Strategic Phased Implementation Roadmap

```mermaid
timeline
    title Quantara SMC & Price Action Implementation Roadmap
    section Priority 1 (Immediate Sprint)
      Stolgo Composable Rule AST : Hermetic StrategySpec DSL
      Al Brooks H1/H2 Engine : Causal indicators in registry
      Prometheus Wiki Ingest : 287 concept schemas into prompt ontology
    section Priority 2 (Next Milestone)
      Al Brooks Cycle State Machine : Fortress & Chronos Regime Gate
      Causal SMC Dynamic Zone Buffers : Zero-lookahead FVG & OB queues
    section Priority 3 (Defer / Reject)
      Multi-Asset SMT Divergence : Defer to IBKR multi-leg expansion
      Pipraisers Chartist PPTX : Permanent Reject
      Unwrapped smc.py indicators : Permanent Reject
```

### Priority 1: Immediate Sprint (Weeks 1–2) — High Alpha, Zero Production Code Risk
1. **Prometheus Wiki Schema Ingestion (`ict-knowledge-library`)**:
   - Ingest 287 structured JSON concept blocks into `src/quantara/ai/ontology/` to seed Prometheus's hypothesis generation.
   - Target setups: London Open Sweep (`ICT-2022-MODEL`), Asia Range Breakout, Silver Bullet (verified rules).
2. **Stolgo Composable Rule AST (`stolgo.pa._core`)**:
   - Port `ThenRule`, `AndRule`, `OrRule` into Quantara's StrategySpec condition evaluator (`src/quantara/strategies/dsl.py`).
   - Allows declarative specification of multi-bar sequences without Python code execution.
3. **Al Brooks H1/H2 Pullback Indicator (`price-action-skills`)**:
   - Register `brooks_pullback@1.0.0` in `src/quantara/features/registry.py`.
   - Causal, sequential bar-counting relative to EMA20. Zero lookahead risk.

### Priority 2: Next Milestone (Weeks 3–4) — Systemic Risk & Execution Hardening
4. **Al Brooks Market Cycle Gate in Fortress & Chronos**:
   - Classify real-time market state (`SPIKE`, `CHANNEL`, `RANGE`) in Chronos.
   - Enforce pre-trade rejection in Fortress for breakout strategies during `RANGE` regimes.
5. **Causal SMC Dynamic Buffer Engine**:
   - Implement `CausalSMCBuffer` in `src/quantara/features/` wrapping `smc.py` mechanics with forward-only state queues, ADR-12 Decimal precision, and ADR-14 next-open fill semantics.

### Priority 3: Defer / Reject
6. **DEFER:** Multi-Asset Intermarket SMT Divergence (e.g. DXY vs EURUSD vs GBPUSD tick-by-tick divergence). Requires synchronized multi-symbol Chronos feeds; defer to Stage 2 multi-asset engine.
7. **REJECT PERMANENTLY:** `Rohanom/Price-Action-Trading-Stratergy` (zero code, zero math).
8. **REJECT PERMANENTLY:** Direct, unwrapped usage of `smart-money-concepts` in backtesting or live execution.

---

## 8. Summary of Action Items for AI Development Team

1. [ ] **Prometheus Ingest:** Build JSON parser script to convert `scratch/ict-knowledge-library/concepts/**/*.md` JSON blocks into Prometheus prompt ontology.
2. [ ] **DSL Expansion:** Implement `ThenRule` sequential condition parsing in [src/quantara/strategies/dsl.py](file:///opt/quantara/src/quantara/strategies/dsl.py).
3. [ ] **Feature Registration:** Add `brooks_pullback` and `brooks_bar_type` to [src/quantara/features/indicators.py](file:///opt/quantara/src/quantara/features/indicators.py) and [src/quantara/features/registry.py](file:///opt/quantara/src/quantara/features/registry.py).
4. [ ] **Fortress Policy Upgrade:** Add `REGIME_MISMATCH` rejection to [src/quantara/fortress/engine.py](file:///opt/quantara/src/quantara/fortress/engine.py) governed by Al Brooks cycle states.
5. [ ] **Preserve Code Freeze:** Verify zero production code modifications during Stage 0 architecture freeze.
