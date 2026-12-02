# QUANTARA LABS — ALPHA FACTORY COUNCIL REVIEW
## Architectural & Quantitative Audit of 10 Major Trading Repositories
**Target Deployment:** December 2026 $5,000 Funded Account (Vantage MT5 CFDs)  
**Lead Architect:** ATLAS (AI CTO & Chief Architect)  
**Council Panel:** SENTINEL (Validation & Overfitting Critic), PROMETHEUS (Hypothesis Architect), FORGE (DSL & Spec Compiler), JUDGE (Deterministic Gatekeeper)  
**Audited Sources:** FinRL, QuantConnect LEAN, Hummingbot, NautilusTrader, yfinance, CCXT, Microsoft Qlib, Freqtrade, OpenBB  

---

## 1. Executive Council Verdict

### Verdict: APPROVED FOR SELECTIVE INTEGRATION (APPROVE 3 STRATEGIES, REJECT 1, DEFER 1)

The Council has completed an architectural, mathematical, and market-microstructure evaluation of the 10 audited trading codebases. 

The December 2026 milestone requires deploying a **$5,000 funded account on Vantage MT5**. A $5,000 retail/prop CFD account operates under strict physical and institutional boundary constraints:
1. **OTC Broker Asymmetry:** Vantage MT5 is an OTC CFD broker operating on a spread/B-book/STP model. Retail accounts **cross the spread** on every trade. There are no maker fee rebates, no passive limit-order queue priority, and no internal order book depth matching.
2. **Capital & Lot Constraints:** Minimum lot sizes are 0.01 micro-lots (1,000 currency units FX; 0.01 BTC; 0.1 SOL; 1 oz Gold). With $5,000 equity, a 1% risk cap is **$50.00**, and a hard -10% drawdown ceiling is **$500.00**. Cascading stop-outs or wide spreads will liquidate an account rapidly if risk controls are not deterministic.
3. **Finite Cross-Asset Universe:** Quantara executes across 10–15 high-liquidity macro instruments (`EURUSD`, `GBPUSD`, `USDJPY`, `AUDUSD`, `XAUUSD`, `USOIL`, `US30`, `NAS100`, `BTCUSD`, `ETHUSD`), **not** 500 homogenous US equities.

```mermaid
flowchart TD
    Repos["10 Audited Repositories"] --> Audit{"Council Gatekeeper\n(ATLAS & Council)"}
    Audit -->|Approve: London ORB, BB-RSI, Dual Thrust| AF["Alpha Factory Pipeline\n(DSL Templates + WFO)"]
    Audit -->|Approve: Freqtrade Guards + FinRL Turbulence| Fortress["FORTRESS Pre-Trade Firewall\n(StoplossGuard, Turbulence)"]
    Audit -->|Reject: Avellaneda-Stoikov MM| Trash["REJECT: Microstructure Market Making\n(Zero OTC Fit, Spread Drag Death)"]
    Audit -->|Defer: Qlib Cross-Sectional LightGBM| Backlog["DEFER: Cross-Sectional Ranking\n(Universe Too Small, Swap Bleed)"]
    AF --> Judge["JUDGE Holdout Verification"]
    Judge --> LiveNode["December 2026 $5k Live Deployment\n(Vantage MT5)"]
    Fortress --> LiveNode
```

### High-Level Impact:
- **Strategies Approved for Vantage MT5:** **London ORB**, **Multi-Timeframe Bollinger-RSI Mean Reversion**, and **Dual Thrust Breakout**. These match intraday volatility cycles, have clear stop-loss placement, and trade during peak session liquidity where Vantage spreads are tightest.
- **Strategies Rejected / Deferred:** **Avellaneda-Stoikov Microstructure Skew** is **REJECTED** immediately (unviable on OTC CFDs). **Cross-Sectional Factor Momentum** is **DEFERRED** (requires 100+ homogenous equities; unsuited for 10 macro CFDs with overnight swaps).
- **Critical Risk Upgrades (FORTRESS):** Importing Freqtrade's **StoplossGuard** and FinRL's **Turbulence Index** fills vital safety gaps in [src/quantara/fortress/engine.py](file:///opt/quantara/src/quantara/fortress/engine.py), directly protecting the $5,000 account from death-by-a-thousand-cuts and systemic flash crashes.

---

## 2. Strategy Analysis & Scorecard

| Strategy | Audited Repo | Expected Edge (1–5) | Vantage MT5 CFD Fit (1–5) | Alpha Factory Feasibility (1–5) | Council Action |
|---|---|:---:|:---:|:---:|:---:|
| **London Opening Range Breakout (ORB)** | QuantConnect LEAN | **4.5** | **5.0** | **5.0** | **APPROVE (Priority 1)** |
| **MTF Bollinger-RSI Mean Reversion** | Freqtrade (BbandRsi) | **4.0** | **4.5** | **4.5** | **APPROVE (Priority 1)** |
| **Dual Thrust Breakout** | QuantConnect LEAN | **3.5** | **4.0** | **5.0** | **APPROVE (Priority 2)** |
| **Cross-Sectional Factor Momentum** | Microsoft Qlib | **2.0** | **2.0** | **3.0** | **DEFER (Future Ibkr)** |
| **Avellaneda-Stoikov Microstructure Skew** | Hummingbot | **0.5** | **1.0** | **1.5** | **REJECT IMMEDIATELY** |

---

### Detailed Strategy Breakdown

### 2.1 London Opening Range Breakout [ORB] (QuantConnect LEAN)
- **Concept:** Frankfurt pre-market (06:00–07:00 UTC) range mark; 07:00 UTC breakout sweep with volume confirmation.
- **Expected Edge (4.5/5):** Institutional order flow concentrates heavily at the London cash open (07:00–09:00 UTC), generating over 35% of daily FX turnover. Frankfurt liquidity traps (false breaks of the 06:00–07:00 range) provide classic liquidity sweeps before directional continuation.
- **Vantage MT5 CFD Fit (5.0/5):** Perfect fit. EURUSD, GBPUSD, and GER40 spreads compress to minimums at 07:00 UTC on Vantage MT5 (0.1 to 0.4 pips). 15-minute bar execution avoids latency arbitrage risks. Positions close intraday before the 21:00 UTC CFD rollover swap fee.
- **Alpha Factory Feasibility (5.0/5):** Trivially implemented in Quantara's canonical StrategySpec DSL using existing built-in indicators: [kill_zone](file:///opt/quantara/src/quantara/features/indicators.py#L22) and [liquidity_sweep](file:///opt/quantara/src/quantara/features/indicators.py#L33). Search space cardinality $N_{\text{space}} < 12$, preserving Deflated Sharpe Ratio (DSR).

### 2.2 Multi-Timeframe Bollinger-RSI Mean Reversion (Freqtrade BbandRsi)
- **Concept:** Higher Timeframe (H1) EMA200 trend anchor + Lower Timeframe (M15) 2.0-stddev Bollinger Band touch + RSI < 28 oversold dip + ATR trailing stop.
- **Expected Edge (4.0/5):** Strong asymmetric reward-to-risk. Entering mean-reversion pullbacks *only* in the direction of the dominant higher timeframe trend (e.g., longing an M15 RSI oversold dip while H1 is bullish above EMA200) filters out knife-catching counter-trend failures.
- **Vantage MT5 CFD Fit (4.5/5):** Highly suited for FX majors (`EURUSD`, `GBPUSD`) and Gold (`XAUUSD`). Typical ATR stop is 18–35 pips; with Vantage spreads of 0.2–1.2 pips, the friction-to-stop ratio is < 5%, well within ADR-14 execution realism limits. Trailing stops integrate directly into [StopManager](file:///opt/quantara/src/quantara/fortress/stop_manager.py).
- **Alpha Factory Feasibility (4.5/5):** Quantara already exposes [bollinger](file:///opt/quantara/src/quantara/features/indicators.py#L27), [rsi](file:///opt/quantara/src/quantara/features/indicators.py#L37), [ema](file:///opt/quantara/src/quantara/features/indicators.py#L30), and [mtf_bias](file:///opt/quantara/src/quantara/features/indicators.py#L35) in [registry.py](file:///opt/quantara/src/quantara/features/registry.py). Can be compiled into a standard spec template immediately.

### 2.3 Dual Thrust Breakout (QuantConnect LEAN)
- **Concept:** Michael Chalek's asymmetric intraday range trigger:
  $$\text{Range} = \max(HH - LC, HC - LL)$$
  $$\text{Upper} = \text{Open} + K_1 \times \text{Range}, \quad \text{Lower} = \text{Open} - K_2 \times \text{Range}$$
- **Expected Edge (3.5/5):** Proven, classic trend breakout. However, in low-volatility, ranging markets, Dual Thrust suffers frequent whipsaws. It requires an ADX regime filter ($\text{ADX} \ge 25$) to operate profitably.
- **Vantage MT5 CFD Fit (4.0/5):** Good for Gold (`XAUUSD`) and Index CFDs (`NAS100`, `US30`). Low trade turnover (1–2 trades/day) keeps execution costs low.
- **Alpha Factory Feasibility (5.0/5):** Parameter grid is ultra-compact: $N \in [1, 5]$, $K_1 \in [0.4, 0.7]$, $K_2 \in [0.4, 0.7]$. Total trials $\le 27$. Very low penalty on Deflated Sharpe Ratio.

### 2.4 Cross-Sectional Factor Momentum (Microsoft Qlib)
- **Concept:** Machine-learning cross-sectional decile ranking using LightGBM across an equity universe with 158 factors.
- **Expected Edge (2.0/5 in Quantara context):** Cross-sectional relative momentum works when ranking 50–500 correlated, fungible assets (equities). Quantara's universe consists of 10–15 macro CFDs across incompatible asset classes (FX, Gold, Crude Oil, Crypto).
- **Vantage MT5 CFD Fit (2.0/5):** Poor. Rebalancing a basket of cross-asset CFDs daily incurs massive financing costs (swap rates on crypto and FX shorts), variable overnight leverage constraints, and wide synthetic rebalancing slippage. On a $5,000 account, swap drag will consume any gross statistical alpha.
- **Alpha Factory Feasibility (3.0/5):** Requires cross-sectional portfolio rebalancing backtesting, which is not Quantara's core event-driven single-spec engine.
- **Council Verdict: DEFER.** Keep for future Interactive Brokers equity expansion.

### 2.5 Avellaneda-Stoikov Microstructure Skew (Hummingbot)
- **Concept:** High-frequency market-making reservation price:
  $$r(s, q, t) = s - q \gamma \sigma^2 (T - t)$$
- **Expected Edge (0.5/5 on MT5):** Negative expectancy. Retail traders cannot post limit orders inside the spread on an OTC CFD broker, nor do they receive maker rebates ($Maker = 0.0$).
- **Vantage MT5 CFD Fit (1.0/5):** Toxic. Attempting to provide two-sided liquidity on Vantage MT5 results in paying the full bid/ask spread on every entry and being adversely selected on fills.
- **Council Verdict: REJECT IMMEDIATELY.** Do not waste compute or research cycles attempting high-frequency liquidity provision on MT5 CFDs.

---

## 3. Mathematical Models & Risk Protection Analysis

### 3.1 FinRL Turbulence Index
- **Formula:**
  $$d_t = (y_t - \mu)^T \Sigma^{-1} (y_t - \mu)$$
  where $y_t$ is the asset return vector at time $t$, $\mu$ is historical mean return, and $\Sigma$ is the rolling covariance matrix.
- **Council Value:** **CRITICAL (Tier-1 System Protection)**.
- **Placement:** **FORTRESS Risk Engine** ([src/quantara/fortress/engine.py](file:///opt/quantara/src/quantara/fortress/engine.py)) & **Regime Classifier**.
- **Operation:**
  - Track returns across the 8 core liquid CFDs (`EURUSD`, `GBPUSD`, `USDJPY`, `XAUUSD`, `USOIL`, `US30`, `NAS100`, `BTCUSD`).
  - Compute $8 \times 8$ covariance matrix $\Sigma$ over trailing 60 days. Inversion takes $< 10\,\mu\text{s}$.
  - When $d_t > \chi^2_{0.95}(8) \approx 15.51$:
    - Trigger `TURBULENCE_THROTTLE`: Halve max allowed risk per trade ($1\% \to 0.5\%$).
    - Disable all pure mean-reversion entries (prevent catching falling knives during systemic liquidity crunches).
  - When $d_t > \chi^2_{0.99}(8) \approx 20.09$:
    - Full new order freeze until turbulence subsides below 90th percentile.

### 3.2 Freqtrade Protection Handlers
- **Audit Findings:**
  1. `StoplossGuard`: Freezes a pair if $N$ stop-outs occur within a trailing time window.
  2. `MaxDrawdownProtection`: Pauses pair/strategy if trailing 48-hour drawdown exceeds $X\%$.
  3. `LowSpreadFilter`: Rejects quotes if observed spread $> \text{threshold}$.
- **Council Value:** **MANDATORY for Funded Account Survival**.
- **Placement:** **FORTRESS Pre-Trade Risk Firewall** ([src/quantara/fortress/engine.py](file:///opt/quantara/src/quantara/fortress/engine.py)).
- **Integration Plan:**
  - Quantara already enforces account-level daily loss and total drawdown. However, it lacked **pair-level consecutive loss protection**.
  - A funded account cannot sustain revenge trading or choppy regime whipsaws.
  - Adding `StoplossGuard(max_consecutive_stops=3, window_minutes=120, freeze_minutes=240)` prevents death-by-a-thousand-cuts.

### 3.3 Qlib Alpha158 Factor Library (Selective Extraction)
- **Audit Findings:** 158 formulaic price/volume factors across momentum, volatility, and mean-reversion.
- **Council Value:** High, but **hazardous if ingested raw**.
- **Hazard Analysis:**
  > [!WARNING]
  > Under ADR-13 and Lopez de Prado (2014), exposing 158 factors to an autonomous research engine creates a search space of $2^{158}$. Evaluating thousands of random factor combinations will mathematically guarantee overfit "discoveries" with high Sharpe in backtest that instantly fail live.
- **Placement:** Curate the top 15 robust, non-collinear factors into [src/quantara/features/indicators.py](file:///opt/quantara/src/quantara/features/indicators.py) as **Alpha15-CFD**:
  1. Rolling price return momentum (5, 10, 20 bars).
  2. Normalized Garman-Klass high-low volatility.
  3. True range percentile / volatility compression ratio.
  4. Volume flow imbalance (where tick volume is pristine).
  5. Distance to rolling volume-weighted average price (VWAP).

### 3.4 Avellaneda-Stoikov Inventory Pricing Equation
- **Repurposed Placement:** **FORTRESS Portfolio Sizer & Net Exposure Guard** ([src/quantara/fortress/engine.py](file:///opt/quantara/src/quantara/fortress/engine.py)).
- **Mathematical Adaptation:**
  Instead of skewing limit order quotes, use the inventory penalty term $q \gamma \sigma^2$ to throttle directional exposure:
  $$\text{RiskBudget}_{\text{adjusted}} = \text{RiskBudget}_{\text{base}} \times \exp\left(-\lambda \cdot \frac{|\text{Net USD Exposure}|}{\text{Total Equity}}\right)$$
  If Quantara already holds long `EURUSD`, long `GBPUSD`, and long `XAUUSD` (all effectively short USD), a new long `AUDUSD` order intent will have its position size shrunk or rejected by FORTRESS to prevent unhedged USD factor blowouts.

---

## 4. What to REJECT or DEFER Immediately

### 1. REJECT: Hummingbot / Avellaneda-Stoikov High-Frequency Market Making
- **Technical Reason:** Fundamental market microstructure mismatch. Vantage MT5 is an OTC CFD broker where the retail trader pays the spread and has no direct order book queue priority. HFT market making on retail CFDs is mathematically guaranteed to lose money via spread crossing and toxic order flow adverse selection.

### 2. REJECT: Unconstrained Ingestion of Qlib Alpha158 Factors into 24/7 Factory
- **Technical Reason:** Violates ADR-13 (Validation Partitioning) and council governance against data-snooping collapse. Ingesting 158 factors inflates $N_{\text{space}}$ to astronomical levels, penalizing the Deflated Sharpe Ratio ($DSR \to 0$) and generating curve-fitted noise.

### 3. REJECT: `yfinance` in Live Trading or Execution Pathways
- **Technical Reason:** Violates ADR-10 (Research Isolation), ADR-15 (Security Boundaries), and ADR-28 (Live Broker Integration). `yfinance` is an unofficial, rate-limited, scraped API with non-deterministic latency and no SLA. Offline cached Parquet only. Live gateway must use broker-native quotes.

### 4. DEFER: Qlib LightGBM Cross-Sectional Ranking Model
- **Technical Reason:** Universe is too narrow (10 macro instruments). Daily rebalancing of cross-asset CFDs incurs unacceptable overnight swap bleed and variable leverage drag on a $5,000 account. Defer until Quantara launches on Interactive Brokers with a 100+ stock universe.

---

## 5. Phased Implementation Roadmap

```mermaid
timeline
    title Quantara Institutional Implementation Roadmap
    section Priority 1 (Immediate)
        StoplossGuard in FORTRESS : Add consecutive loss freeze
        London ORB Spec : Implement 07:00 UTC breakout
        MTF Bollinger-RSI Spec : Implement H1 trend + M15 mean reversion
    section Priority 2 (Next Milestone)
        FinRL Turbulence Index : Implement 8-asset Mahalanobis throttle
        Dual Thrust Breakout : Implement with ADX regime filter
        Alpha15-CFD Library : Curate top 15 Qlib factors
        LEAN Portfolio Allocator : Prevent cross-strategy cannibalization
    section Priority 3 (Future Expansion)
        OpenBB Enterprise Connector : Institutional macro calendar sync
        Crypto Maker Connector : Avellaneda-Stoikov on Binance/OKX
        Qlib Equities Model : Cross-sectional LightGBM on Interactive Brokers
```

### Priority 1: Immediate Execution (Week 1 — Safety & Core Edges for $5k Account)
1. **FORTRESS Consecutive Loss Guard (`StoplossGuard`):**
   - Add `consecutive_stop_limit` (default: 3) and `cooldown_period_minutes` (default: 240) to [FortressPolicyConfig](file:///opt/quantara/src/quantara/fortress/types.py#L13).
   - If a symbol hits 3 stop-outs in a 2-hour window, reject new opening intents with `RiskRejectionReason.CONSECUTIVE_LOSS_LIMIT`.
2. **London ORB Strategy Spec:**
   - Create canonical template `build_london_orb_spec()` in [src/quantara/strategies/templates.py](file:///opt/quantara/src/quantara/strategies/templates.py).
   - Target symbols: `EURUSD`, `GBPUSD`, `XAUUSD`.
   - Timeframe: M15. Entry window: 07:00–09:00 UTC. Invalidation: opposite side of Frankfurt range.
3. **Multi-Timeframe Bollinger-RSI Spec:**
   - Create canonical template `build_mtf_bollinger_rsi_spec()` in [src/quantara/strategies/templates.py](file:///opt/quantara/src/quantara/strategies/templates.py).
   - Target symbols: `EURUSD`, `GBPUSD`.
   - Setup: H1 EMA200 trend anchor, M15 lower Bollinger band touch, RSI < 28 pullback entry, ATR(14) 1.5x trailing stop.

### Priority 2: Next Milestone (Week 2 — Advanced Risk & Factor Enrichment)
1. **FinRL Turbulence Index in FORTRESS:**
   - Add `TurbulenceCalculator` to [src/quantara/features/indicators.py](file:///opt/quantara/src/quantara/features/indicators.py).
   - Add `max_turbulence_index` to [FortressRiskEngine](file:///opt/quantara/src/quantara/fortress/engine.py). If breached, trigger `RiskRejectionReason.TURBULENCE_SPIKE` or downscale sizing.
2. **Dual Thrust Breakout Template:**
   - Implement `build_dual_thrust_spec()` with ADX trend filter ($\text{ADX}(14) > 25$) to eliminate chop.
3. **Alpha15-CFD Feature Library:**
   - Register the 15 selected Qlib formulaic factors into [FeatureRegistry](file:///opt/quantara/src/quantara/features/registry.py) under `BUILTIN_VERSION = "1.1.0"`.
4. **Dynamic Portfolio Sizing & USD Skew:**
   - Adapt Avellaneda-Stoikov inventory term into [src/quantara/portfolio](file:///opt/quantara/src/quantara/portfolio) to prevent correlated USD risk stacking across strategies.

### Priority 3: Future Expansion (Post-$5k Account Scale)
1. **CCXT / Hummingbot Maker Connector:**
   - Implement Avellaneda-Stoikov inventory market making *only* if Quantara deploys liquidity provision on Binance or OKX spot with maker fee rebates.
2. **Interactive Brokers Equity Expansion:**
   - Implement Qlib LightGBM Cross-Sectional Ranking when trading large-cap equities (S&P 500) where universe breadth ($N \ge 100$) supports factor dispersion.
3. **OpenBB Macro Ingestion Service:**
   - Institutionalize central bank rate forecast feeds and economic event calendars.

---

## 6. Architectural Council Sign-Off

| Council Member | Role | Vote | Caveats / Conditions |
|---|---|:---:|---|
| **ATLAS** | AI CTO & Chief Architect | **APPROVE** | Zero HFT on MT5; strict enforcement of StoplossGuard and Turbulence throttle in FORTRESS. |
| **SENTINEL** | Validation Lead & Overfitting Critic | **APPROVE** | Factor space capped at 15 features; all strategy specs subject to 5-fold WFO and 1,000-trial circular block placebo. |
| **PROMETHEUS**| Hypothesis Architect | **APPROVE** | London ORB and MTF Pullback reflect proven institutional order-flow behavior at cash open. |
| **FORGE** | Specification Engineer | **APPROVE** | London ORB and MTF Bollinger-RSI map 1:1 into existing StrategySpec JSON schemas. |
| **JUDGE** | Holdout Gatekeeper | **APPROVE** | Holdout data partition remains sealed; ticket burning strictly enforced. |

**Final Recommendation to Founder Jay:**  
Proceed immediately with **Priority 1**: Integrate Freqtrade's `StoplossGuard` into FORTRESS and compile the **London ORB** and **MTF Bollinger-RSI** specs for 5-fold WFO validation. Reject Hummingbot's market making for MT5 CFDs. Defer Qlib's cross-sectional model until multi-asset equity trading.
