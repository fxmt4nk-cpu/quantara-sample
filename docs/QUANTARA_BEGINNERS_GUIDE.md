# 🧭 Quantara — The Complete Plain-English Guide

> **Who is this guide for?**  
> Anyone new to **Quantara** who knows a little about trading and **little or nothing about coding or servers**. By the end of this 10-minute read, you will understand what Quantara is, how it makes decisions, how your money is protected, and how to monitor or control it every day.

---

## ⚡ 1. Quantara in 30 Seconds

**Quantara** is an **autonomous trading factory**. Instead of one human staring at charts all day, Quantara runs **4 tireless digital workers** 24/7:

1. 🧠 **Invents & tests** new trading ideas on years of historical market data.
2. 🧪 **Paper-trades** the best ideas in a realistic **$100,000 flight simulator** using live market prices.
3. 🛡️ **Grades & guards** every single trade with strict math and risk limits before any real capital is ever allowed.
4. 📊 **Explains itself** with an unchangeable receipt for every entry, exit, fee, and dollar of profit or loss.

```mermaid
flowchart LR
    A["🌐 External Ideas & Market Data"] --> B["🧠 Alpha Factory (Research Lab)"]
    B -->|"Passes Backtest Gates"| C["🧪 $100k Paper Soak (Flight Simulator)"]
    C -->|"Passes 5 Graduation Rules (Option B)"| D["👔 Founder Approval (Jay)"]
    D -->|"Approved"| E["🏦 Live Broker (MT5 + FORTRESS)"]
```

---

## 🏗️ 2. How the System Is Built (Two-Computer Safety Design)

Quantara is split across **two separate computers (VPS)** so that research bugs can **never** accidentally place reckless live trades:

```mermaid
flowchart LR
    subgraph R["🔬 Research Node (The Brain)"]
        H["🧠 Hermes (Idea Researcher)"]
        SC["🌐 Strategy Crawler (Idea Scout)"]
        PP["📈 Paper Pipeline ($100k Simulator)"]
        LS["🛡️ Lifecycle Supervisor (Safety Monitor)"]
        DB[("🗄️ PostgreSQL Ledger (Memory & Receipts)")]
    end

    subgraph G["🏦 Gateway VPS (The Vault — Strictly Read-Only)"]
        FOR["🧱 FORTRESS Risk Firewall"]
        MT5["💹 Vantage MT5 Terminal"]
    end

    G -->|"Read-Only Live Prices & Candles"| PP
    PP --> DB
    H --> DB
    LS --> DB
```

| Part | Plain-English Role | Safety Rule |
| :--- | :--- | :--- |
| **🔬 Research Node** | Runs AI research, backtesting, database memory, and the `$100k` paper simulator. | Can **only read** prices from the Gateway. |
| **🏦 Gateway VPS** | Holds the MT5 broker terminal and the **FORTRESS** pre-trade risk firewall. | **Air-gapped (ADR-23):** Research Node cannot change settings or push code to it. |
| **🗄️ PostgreSQL Database** | Quantara's permanent, tamper-proof filing cabinet for trades, receipts, and lessons. | Trade history is **append-only** (past trades can never be edited or deleted). |

---

## 🌍 3. What Quantara Trades (Allowed Markets)

Quantara only trades liquid, institutional instruments. **Solana (`SOL/USD` / `SOLUSDT`) is permanently banned** across all code, prompts, and strategies.

| Category | Allowed Pairs | Trading Hours | Weekend Rule |
| :--- | :--- | :--- | :--- |
| 💱 **Forex** | `EUR/USD`, `GBP/USD`, `USD/JPY`, `AUD/USD`, `USD/CAD` | 24/5 (Mon–Fri) | **Auto-closed Friday 21:00 UTC** (1 hr before market close — zero weekend gap risk) |
| 🥇 **Commodities** | `XAU/USD` (Gold) | 24/5 (Mon–Fri) | **Auto-closed Friday 21:00 UTC** |
| ₿ **Crypto** | `BTC/USD`, `ETH/USD` | **24/7** | Trades continuously (no weekend close) |

---

## 🤖 4. Meet Your 4 Autonomous Workers (24/7 Daemons)

Think of these as 4 background programs running around the clock on the Research Node:

| Worker | What It Does | How Often It Runs |
| :--- | :--- | :--- |
| 🧠 **`hermes-orchestrator`** | Uses AI (via OmniRoute) to invent new trading strategies, tests them on historical data (Walk-Forward Optimization), and learns from past live trades. | Continuous 24/7 |
| 🌐 **`strategy-crawler`** | Scouts external strategy ideas and converts them into Quantara's standard JSON format for testing. | Every 5 minutes (`300s`) |
| 📈 **`paper-pipeline`** | Runs the `$100,000` paper simulator (`QUANTARA_PAPER_V2`) on live market prices, checks risk, simulates realistic fills/fees, and writes receipts. | Every 1 minute (`60s`) |
| 🛡️ **`lifecycle-supervisor`** | Checks every soaking strategy against the **Option B Graduation Rules** and flags any issues. | Every 1 minute (`60s`) |

<details>
<summary>🔍 <b>Click to expand: How an AI Strategy Is Born, Tested, and Approved</b></summary>

1. **Hypothesis:** `hermes-orchestrator` looks at recent market conditions, past test results, and real live trade lessons, then proposes a structured strategy rulebook (entry trigger, stop-loss, take-profit, timeframe).
2. **Preflight & Walk-Forward Test (WFO):** Quantara tests the idea across multiple rolling time windows in the past — **training** on one period and **testing** on the next unseen period — while keeping a final **holdout** period locked away so the AI cannot memorize the test.
3. **Paper Soak:** If it passes all backtest gates, it enters the `$100,000` paper trading simulator (`enrolled_strategies.json` currently tracks `49` enrolled entries).
4. **Graduation (Option B):** Only after proving itself on live forward prices (never historical replay!) can it be recommended for live capital — and **only the Founder (Jay) can approve live promotion**.

</details>

---

## 🧾 5. How a Single Trade Works (Step-by-Step)

Every time a strategy sees a trade setup, Quantara follows a strict **7-step checklist**:

```mermaid
sequenceDiagram
    participant C as 🕯️ Closed Candle
    participant S as 📐 Strategy Rules
    participant F as 🧱 FORTRESS Risk
    participant B as 🏦 Simulator / Broker
    participant D as 🗄️ Database Ledger

    C->>S: Candle closes (never peeks at unfinished bar!)
    S->>F: "Buy EUR/USD, Stop Loss = X, Risk = 1%"
    F->>F: Checks position size, daily loss, spread & quote freshness
    F-->>B: Approved Order Intent
    B-->>D: Writes Entry Receipt (SHA-256) + Exact Fill + Fee
    Note over B,D: Later: SL, TP, Time-Stop, or Friday Close triggers Exit
    B-->>D: Writes Exit Code + Gross PnL - Entry Fee - Exit Fee = Net PnL
```

### Why Quantara's Math Is Trustworthy
- **No Looking Into the Future (ADR-14):** Signals are calculated strictly when a candle **closes**, and trades execute on the **next candle's open**.
- **Dynamic Position Sizing:** Lot size is never hardcoded. It automatically scales with account equity and stop-loss distance:
  $$\text{Position Size} = \frac{\text{Account Equity} \times \text{Risk \%}}{\text{Stop Loss Distance} \times \text{Pip Value}}$$
- **Exact Penny Math (ADR-12):** All money, prices, and fees use exact `Decimal` arithmetic (never imprecise floating-point math), and foreign-currency fees (like Japanese Yen on `USD/JPY`) are automatically converted to `USD`.
- **Fail-Closed Quotes:** If a price quote is missing, stale, or a placeholder, Quantara **rejects the order** instead of guessing a fill price.

---

## 🎓 6. The 5 Graduation Rules ("Option B" Gate)

Before any paper strategy can graduate to real money, it must pass **all 5** of these mathematical gates on **Grade A** live trades only:

| Gate | Requirement | What It Means in Plain English |
| :--- | :--- | :--- |
| **1. Sample Size** | **$N \ge 30$ live trades ($\ge 10$ days)** | At least 30 real-time paper trades across at least 10 distinct trading days (historical replays don't count!). |
| **2. Consistency (Sharpe)** | **Sharpe 95% CI lower $\ge 1.30$** | Even at the pessimistic lower bound, returns strongly beat the volatility. |
| **3. Edge (Kelly)** | **Kelly Fraction $f^* \ge 0.05$** | The strategy has a real mathematical edge worth betting on. |
| **4. Quality (SQN)** | **Van Tharp SQN $\ge 2.00$** | High statistical confidence that profits aren't just luck ($\text{SQN} = \sqrt{N} \times \frac{\mu}{\sigma}$). |
| **5. Safety (Drawdown)** | **Max Drawdown $\le 4.0\%$** | Peak-to-trough losses never exceed 4% of the account. |

### 🏷️ Evidence Grades (`A`, `B`, `C`, `X`)
Every trade in Quantara is stamped with an **Evidence Grade** so bad data never fools the system:
- **🅰️ Grade A:** Live market feed + full fill + verified fees + reconciled ledger. *(Only Grade A counts toward Option B & AI learning!)*
- **🅱️ Grade B:** Live feed, but has one minor quality flag.
- **🅲 Grade C:** Historical replay, degraded feed, partial fill, or unreconciled account.
- **❌ Grade X:** Excluded known-bad or pre-fix legacy trades (preserved for audit, never deleted).

---

## 📱 7. How to Use & Monitor Quantara Every Day

You don't need to touch code to monitor or control Quantara. You have **three main control panels**:

### 💬 A. Discord Bot (`Atlas Architect`)
Type these slash commands in your Quantara Discord channel:

| Command | What It Shows / Does |
| :--- | :--- |
| `/status` | Overall cluster health, Gateway tunnel status, and node telemetry. |
| `/paper` | Current `$100,000` paper portfolio balance, equity, and open positions. |
| `/soak` | Live strategy paper-soak scorecard (how close strategies are to Option B). |
| `/positions` | Active open trades and pending orders. |
| `/factory` & `/factory_funnel` | How many ideas Hermes tested and why candidates passed or failed. |
| `/tokens` | AI model token usage and daily/weekly/monthly burn. |
| `/kill <reason>` / `/resume` | **Emergency Brake:** Immediately halts or resumes trading. |

### 📲 B. Telegram Reports & Strategy Bot
- **Daily Trade Journal (`23:11 IST` / `17:41 UTC`):** Automatically sends a 24-hour summary of closed trades, real fees, slippage, and net P&L (with account numbers masked for security).
- **Strategy Bot (`@<strategy_bot>`):** Live alerts and notifications.

### 🤖 C. AI Assistant (Antigravity CLI / Gemini Desktop via MCP)
- **Antigravity (`agy`):** Your coding & operations partner in the terminal to inspect logs, fix bugs, or build new features.
- **Observability MCP (Port `8090`):** Lets AI tools like Gemini Desktop, Claude, or ChatGPT **read** live Quantara telemetry safely via OAuth 2.1 (strictly read-only).

---

## 🚨 8. What to Pay Attention To (Daily Health Checklist)

If you want to do a quick 60-second health check, look for these **5 things**:

1. **Ledger Flag (`CLEAN` vs `LEDGER_UNRECONCILED`):**  
   Every account's cash + open P&L must match `opening_balance + net_realized - open_fees`. If `LEDGER_UNRECONCILED` appears, investigate before trusting any numbers.
2. **Feed Mode (`LIVE_FEED` vs `HISTORICAL_REPLAY`):**  
   During open market hours (Mon–Fri), `paper-pipeline` should be in `LIVE_FEED` mode. If it drops to replay, check the Gateway SSH tunnel (`127.0.0.1:<TUNNEL_PORT>`).
3. **Gateway Health:**  
   The Gateway VPS (`<GATEWAY_HOST>:8001` via local tunnel `127.0.0.1:<TUNNEL_PORT>/health`) should show `"connected": true`.
4. **Fee & Slippage Drag:**  
   Watch `net_pnl` (profit **after** entry fee + exit fee + slippage), not just `gross_pnl`.
5. **No Auto-Relaxing Rules:**  
   Quantara will **recommend** reviewing a losing strategy, but it will **never** automatically relax Option B gates or turn on live trading without your explicit approval.

---

<details>
<summary>📖 <b>9. Plain-English Glossary (Tech & Trading Terms Made Simple)</b></summary>

| Term | Plain-English Meaning |
| :--- | :--- |
| **Alpha Factory** | Quantara's automated research lab that invents and stress-tests strategies. |
| **Backtest / WFO** | Testing a strategy on past price data. **WFO (Walk-Forward Optimization)** tests across rolling future windows so the strategy doesn't just memorize the past. |
| **Drawdown (Max DD)** | The biggest drop from a peak account balance to a low point before recovering. |
| **FORTRESS** | The pre-trade risk firewall that blocks oversized, stale, or banned-symbol orders. |
| **MCP (Model Context Protocol)** | A secure bridge that lets AI assistants (like Gemini or Claude) read Quantara's live data. |
| **Net P&L vs. Gross P&L** | **Gross** is profit before costs; **Net** is what you actually keep after entry fees, exit fees, and slippage. |
| **Paper Soak** | Running a strategy in real time with fake `$100k` money on live market prices to prove it works outside of backtests. |
| **SHA-256 Receipt** | A unique digital fingerprint saved with every entry decision so nobody can alter the record later. |
| **Slippage** | The tiny price difference between the price you saw and the actual price your order got filled at. |
| **Tmux** | A Linux tool that keeps Quantara's 4 background workers running even after you close your terminal. |

</details>
