<div align="center">

<img src="docs/assets/quantara-hero.svg" alt="Quantara — AI-Native Quantitative Trading, Walk-Forward Alpha Factory &amp; Fortress Execution Engine" width="100%"/>

<br/><br/>

[![Python 3.12](https://img.shields.io/badge/Python-3.12-0F172A?style=for-the-badge&logo=python&logoColor=22C55E)](pyproject.toml)
[![PostgreSQL 18](https://img.shields.io/badge/PostgreSQL-18-0F172A?style=for-the-badge&logo=postgresql&logoColor=38BDF8)](compose.yaml)
[![Pytest Verified](https://img.shields.io/badge/Pytest-ADR--12%20%26%2014%20Verified-0F172A?style=for-the-badge&logo=pytest&logoColor=22C55E)](#verification--test-suite)
[![Docker Compose](https://img.shields.io/badge/Docker-Compose%20Ready-0F172A?style=for-the-badge&logo=docker&logoColor=38BDF8)](compose.yaml)
[![License: MIT](https://img.shields.io/badge/License-MIT-0F172A?style=for-the-badge&logo=opensourceinitiative&logoColor=22C55E)](LICENSE)

<p>
  <strong>An end-to-end quantitative trading &amp; systematic alpha discovery platform</strong><br/>
  built on bit-exact <code>Decimal</code> arithmetic, zero-lookahead closed-bar execution, automated walk-forward validation, and a fail-closed risk firewall.
</p>

<p>
  <a href="#architecture-overview"><strong>Architecture</strong></a> &nbsp;·&nbsp;
  <a href="#quick-start-guide"><strong>Quick Start</strong></a> &nbsp;·&nbsp;
  <a href="#interactive-codebase-tour"><strong>Codebase Tour</strong></a> &nbsp;·&nbsp;
  <a href="#strategyspecs-catalog"><strong>StrategySpecs</strong></a> &nbsp;·&nbsp;
  <a href="#risk-firewall--graduation-gates"><strong>Risk &amp; Sentinel</strong></a> &nbsp;·&nbsp;
  <a href="#verification--test-suite"><strong>Run Tests</strong></a> &nbsp;·&nbsp;
  <a href="#documentation-hub"><strong>Docs</strong></a>
</p>

</div>

---

> [!NOTE]
> **Sanitized Public Showcase (`quantara-sample`)**
> All live API keys, broker account IDs, Telegram/Discord tokens, VPS IP addresses, runtime logs, and multi-hundred-megabyte Parquet market archives have been stripped or replaced with safe placeholders. Follow the [Quick Start Guide](#quick-start-guide) to configure `.env` and run tests or demo pipelines locally.

---

## <img src="docs/assets/icon-architecture.svg" width="20" height="20" align="absmiddle" alt=""/> Architecture Overview

Quantara separates **hypothesis research & paper forward-soak** from **live execution**, ensuring that untested ideas never touch capital directly.

<div align="center">
  <img src="docs/assets/quantara-bento.svg" alt="Quantara 4-Pillar Bento Grid Architecture" width="100%"/>
</div>

### End-to-End Signal & Validation Lifecycle

```mermaid
flowchart LR
    A["1. Alpha Factory<br/>Hypothesis &amp; DSL Compiler"] --> B["2. Statistical Gates<br/>WFO · CPCV · 1k Monte Carlo"]
    B --> C["3. Paper Forward Soak<br/>Option B Gate (N >= 20, Sharpe >= 1.30)"]
    C --> D["4. Closed-Bar Signal<br/>ADR-14 Bar t Close -> Bar t+1 Open"]
    D --> E["5. HAL-X Sentinel<br/>Spread &amp; News Filter (&lt;150ms)"]
    E -->|Approve 1.0x / Caution 0.5x| F["6. Fortress Firewall<br/>Dynamic % Sizing &amp; Drawdown Stop"]
    E -->|Veto Toxic| X["Blocked &amp; Alerted"]
    F --> G["7. Execution Router<br/>Paper Simulator or MT5 Bridge"]
```

---

## <img src="docs/assets/icon-quickstart.svg" width="20" height="20" align="absmiddle" alt=""/> Quick Start Guide

Follow these **4 steps** to get Quantara installed and passing its core test suite in under 3 minutes.

### Prerequisites
- **Python `3.12`** (explicitly `>=3.12, <3.13` per [`pyproject.toml`](pyproject.toml))
- **`uv`** package manager ([install guide](https://docs.astral.sh/uv/getting-started/installation/)) or `pip >= 25.1`
- **Git**
- **Docker / PostgreSQL 18** *(optional — only needed when running full database persistence or paper/live daemons; unit & strategy tests run standalone)*

---

### Step 1 · Clone the Repository

```bash
git clone https://github.com/fxmt4nk-cpu/quantara-sample.git
cd quantara-sample
```

### Step 2 · Install Dependencies

<details open>
<summary><strong>Option A: Using <code>uv</code> (Recommended &amp; Fastest)</strong></summary>

```bash
uv sync
source .venv/bin/activate
```

</details>

<details>
<summary><strong>Option B: Using Standard Python <code>venv</code> + <code>pip</code></strong></summary>

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -e . --group dev
```

</details>

### Step 3 · Configure Your Environment

Copy the template and replace placeholder passwords/keys if you plan to run PostgreSQL, Telegram, or MT5 integrations:

```bash
cp .env.example .env
```

<details>
<summary><strong>Click to inspect all <code>.env.example</code> variables &amp; defaults</strong></summary>

| Variable | Required For | Default / Example | Description |
| :--- | :--- | :--- | :--- |
| `QUANTARA_ENV` | All modes | `development` | Environment mode (`development`, `test`, `production`) |
| `QUANTARA_BROKER` | Live/Paper daemon | `paper` | Execution backend (`paper` or `mt5`) |
| `QUANTARA_ALLOW_STALE_DATA` | Research | `true` | Allows offline Parquet research without live tick freshness |
| `POSTGRES_ADMIN_PASSWORD` | Docker Compose | `CHANGE_ME_ADMIN_PASSWORD` | Bootstrap superuser password in [`compose.yaml`](compose.yaml) |
| `QUANTARA_APP_PASSWORD` | Docker Compose | `CHANGE_ME_APP_PASSWORD` | Runtime app DB role password |
| `QUANTARA_MIGRATOR_PASSWORD` | Docker / Alembic | `CHANGE_ME_MIGRATOR_PASSWORD` | Migration role password |
| `QUANTARA_DATABASE_URL` | Persistence / CLI | `postgresql+psycopg://...@127.0.0.1:55432/quantara_dev` | SQLAlchemy + `psycopg` v3 connection string |
| `QUANTARA_CAPITAL_ALLOCATION_CEILING` | Risk / Vault | `1000.00` | Maximum capital allocation ceiling in USD |
| `MT5_BRIDGE_URL` | MT5 Broker mode | `http://127.0.0.1:8001` | Local HTTP endpoint for [`scripts/mt5_bridge.py`](scripts/mt5_bridge.py) |
| `TELEGRAM_ADMIN_BOT_TOKEN` | Ops alerts | *Optional* | Telegram Bot API token for `/status`, `/risk`, and pause alerts |
| `DISCORD_WEBHOOK_URL` | Research telemetry | *Optional* | Webhook for WFO/research sprint digests |
| `NVIDIA_API_KEY` / `GEMINI_API_KEY` / `HALX_API_KEY` | AI &amp; Sentinel | *Optional* | LLM hypothesis engine &amp; HAL-X pre-trade sentinel keys |

</details>

### Step 4 · Verify Installation Immediately

Run the deterministic invariant, indicator, StrategySpec, and position-sizing suite (no database or broker required):

```bash
PYTHONPATH=src pytest \
  tests/test_intermarket_features.py \
  tests/test_spec_evaluator.py \
  tests/test_strategies_spec.py \
  tests/test_position_sizing.py \
  tests/test_context_provider.py \
  -v
```

<details>
<summary><strong>Optional Step 5 · Boot PostgreSQL 18 &amp; Run Migrations (For Full Pipeline / Daemons)</strong></summary>

1. Fill in `POSTGRES_ADMIN_PASSWORD`, `QUANTARA_APP_PASSWORD`, `QUANTARA_MIGRATOR_PASSWORD`, and `QUANTARA_DATABASE_URL` inside `.env`.
2. Start PostgreSQL on `127.0.0.1:55432`:
   ```bash
   docker compose up -d postgres
   ```
3. Apply Alembic migrations:
   ```bash
   PYTHONPATH=src alembic upgrade head
   ```

</details>

---

## <img src="docs/assets/icon-terminal.svg" width="20" height="20" align="absmiddle" alt=""/> Interactive Codebase Tour

Click any subsystem below to explore how the modules fit together and where to start reading the code.

<details>
<summary><strong><code>src/quantara/factory/</code> — Autonomous Alpha Factory &amp; Statistical Validation</strong></summary>

- **Hypothesis Generation &amp; Blueprints:** `context_provider.py`, `strategy_bot.py`
- **Purged WFO, CPCV &amp; Monte Carlo Gates:** `cycle.py`, `tool_bridge.py`, `knowledge_base.py`
- **Causal Market Data &amp; Freshness Checks:** `data_feed.py`, `data_refresh.py`
- **Run Entry:** [`scripts/run_alpha_factory.py`](scripts/run_alpha_factory.py), [`scripts/run_hermes_alpha_orchestrator.py`](scripts/run_hermes_alpha_orchestrator.py)

</details>

<details>
<summary><strong><code>src/quantara/strategies/</code> — Declarative StrategySpec DSL &amp; JSON Specs</strong></summary>

- **Schema &amp; Canonical Parser:** `spec.py` (enforces `Decimal`, forbids floats, prevents lookahead lag `&lt; 0`)
- **Rule Evaluator Engine:** `dsl.py` + `src/quantara/trading/spec_evaluator.py` (`DynamicSpecEvaluator` with hot-reload)
- **Specs Repository:** [`src/quantara/strategies/specs/`](src/quantara/strategies/specs/) (**47** JSON strategy specs + `enrolled_strategies.json` &amp; `soak_metrics.json`)

</details>

<details>
<summary><strong><code>src/quantara/fortress/</code> &amp; <code>src/quantara/ai/</code> — Pre-Trade Risk &amp; HAL-X Sentinel</strong></summary>

- **Fortress Firewall:** `src/quantara/fortress/` (`FortressPolicyConfig`, `KillSwitchManager`, daily loss &amp; hard drawdown stops)
- **Dynamic Risk Sizing:** `src/quantara/trading/setups.py` (`calculate_risk_position_size` with zero hardcoded lot caps)
- **HAL-X THX-02 Sentinel:** [`src/quantara/ai/halx_client.py`](src/quantara/ai/halx_client.py) (evaluates spread, macro calendar proximity, and adverse selection in `&lt;150ms` with deterministic fail-safe fallback)

</details>

<details>
<summary><strong><code>src/quantara/trading/</code>, <code>cerberus/</code> &amp; <code>control/</code> — Execution, MT5 Bridge &amp; Telegram Ops</strong></summary>

- **Live / Demo Daemon:** [`src/quantara/trading/daemon.py`](src/quantara/trading/daemon.py) (evaluates M5/M15/H1 closed bars, calibrates PostgreSQL account watermarks, sends Telegram pause alerts)
- **Paper Forward Soak:** [`scripts/run_paper_pipeline.py`](scripts/run_paper_pipeline.py), `src/quantara/trading/pipeline.py`
- **MT5 Adapter &amp; Bridge:** `src/quantara/cerberus/adapters/mt5.py` + [`scripts/mt5_bridge.py`](scripts/mt5_bridge.py) (Wine/Windows Python REST bridge)
- **Control Plane &amp; RBAC:** `src/quantara/control/` (`router.py`, `store.py`, `web.py`, `atlas_bot.py`, `discord_bot.py`)

</details>

<details>
<summary><strong><code>src/quantara/features/</code>, <code>portfolio/</code> &amp; <code>reporting/</code> — Features, HRP Sizing &amp; Vault</strong></summary>

- **Causal Features:** `src/quantara/features/` (`registry.py`, `intermarket.py`, `cache.py`)
- **Risk Parity Allocation:** `src/quantara/portfolio/risk_parity.py` (`MultiAssetRiskParityEngine`)
- **Reporting &amp; Obsidian Vault Exporter:** `src/quantara/reporting/vault/` + [`scripts/export_obsidian_notes.py`](scripts/export_obsidian_notes.py)

</details>

---

## <img src="docs/assets/icon-specs.svg" width="20" height="20" align="absmiddle" alt=""/> StrategySpecs Catalog

[`src/quantara/strategies/specs/`](src/quantara/strategies/specs/) ships with **47 declarative JSON StrategySpecs** (plus `enrolled_strategies.json` and `soak_metrics.json`) across Forex, Gold (`XAU/USD`), and Crypto (`BTC/USD`, `ETH/USD`).

<details>
<summary><strong>Click to browse all 47 StrategySpecs by family &amp; asset class</strong></summary>

| Strategy Family | Count | Instruments Covered | Example File |
| :--- | :---: | :--- | :--- |
| **ARLF (`arlf_*`)** | 10 | `BTC/USD`, `EUR/USD`, `GBP/USD`, `USD/JPY`, `XAU/USD` (Long &amp; Short) | [`arlf_eurusd_long.json`](src/quantara/strategies/specs/arlf_eurusd_long.json) |
| **MTF Consensus (`mtf_consensus_*`)** | 6 | `BTC/USD`, `ETH/USD`, `EUR/USD`, `GBP/USD`, `USD/JPY`, `XAU/USD` | [`mtf_consensus_eur_usd.json`](src/quantara/strategies/specs/mtf_consensus_eur_usd.json) |
| **Prometheus ARLF / Mean Reversion** | 6 | `EUR/USD`, `GBP/USD`, `XAU/USD`, `USD/JPY` | [`prometheus_asian_range_limit_fade.json`](src/quantara/strategies/specs/prometheus_asian_range_limit_fade.json) |
| **Asian Reversion (`asian_reversion_*`)** | 3 | `EUR/USD`, `GBP/USD`, `USD/JPY` | [`asian_reversion_usdjpy.json`](src/quantara/strategies/specs/asian_reversion_usdjpy.json) |
| **London ORB &amp; Breakout** | 3 | `EUR/USD`, `GBP/USD` | [`london_orb_eurusd.json`](src/quantara/strategies/specs/london_orb_eurusd.json) |
| **NY Silver Bullet** | 3 | `BTC/USD`, `EUR/USD`, `XAU/USD` | [`ny_silverbullet_xauusd.json`](src/quantara/strategies/specs/ny_silverbullet_xauusd.json) |
| **Sweep Break (`sweep_break_*`)** | 3 | `BTC/USD`, `EUR/USD`, `XAU/USD` | [`sweep_break_btcusd.json`](src/quantara/strategies/specs/sweep_break_btcusd.json) |
| **Macro Cross-Asset (`macro_*`)** | 3 | `XAU/USD`, `USD/JPY` | [`macro_gold_cross_breakout_xauusd.json`](src/quantara/strategies/specs/macro_gold_cross_breakout_xauusd.json) |
| **AI &amp; Community / Scraped** | 10 | `BTC/USD`, `GBP/USD`, `USD/JPY`, `XAU/USD` | [`scraped_tam_strategy_xauusd.json`](src/quantara/strategies/specs/scraped_tam_strategy_xauusd.json) |

</details>

---

## <img src="docs/assets/icon-shield.svg" width="20" height="20" align="absmiddle" alt=""/> Risk Firewall &amp; Graduation Gates

Quantara enforces strict mathematical invariants in code before any signal reaches an execution venue:

| Control Layer | Enforced Rule | Source |
| :--- | :--- | :--- |
| **Dynamic % Risk Sizing** | $\text{Size} = \frac{\text{Equity} \times \text{Risk}\%}{\text{SL Distance} \times \text{Pip Value}}$ (no hardcoded lot caps) | [`trading/setups.py`](src/quantara/trading/setups.py) |
| **Bit-Exact Arithmetic (ADR-12)** | `Decimal(str(...))` enforced on all financial &amp; sizing paths | [`docs/adr/ADR-12-numerical-policy-exact-decimal-float-inference.md`](docs/adr/ADR-12-numerical-policy-exact-decimal-float-inference.md) |
| **Causal Execution (ADR-14)** | Closed-bar signal evaluation only (zero intra-bar lookahead) | [`docs/adr/ADR-14-execution-realism-slippage-volume-costmodel.md`](docs/adr/ADR-14-execution-realism-slippage-volume-costmodel.md) |
| **Fortress Firewall** | Max drawdown ceiling (`10%` hard kill-switch), `3%` daily loss limit, `SOL` ban | [`fortress/types.py`](src/quantara/fortress/types.py) |
| **Option B Graduation Gate** | Out-of-sample Sharpe $\ge 1.30$, Kelly $f^* \ge 0.05$, SQN $\ge 2.00$, Max DD $\le 4.0\%$ | [`analytics/option_b_statistics.py`](src/quantara/analytics/option_b_statistics.py) |
| **HAL-X Pre-Trade Sentinel** | Evaluates spread, news proximity &amp; adverse selection (`approve` / `0.5x` / `veto`) | [`ai/halx_client.py`](src/quantara/ai/halx_client.py) |

> [!TIP]
> **Running Live or Demo on MetaTrader 5?**
> Always start [`scripts/mt5_bridge.py`](scripts/mt5_bridge.py) inside a Windows or Wine Python environment first, verify `GET http://127.0.0.1:8001/health`, and then launch the trading daemon with `QUANTARA_BROKER=mt5`.

---

## <img src="docs/assets/icon-terminal.svg" width="20" height="20" align="absmiddle" alt=""/> Running Workflows &amp; Commands

<details>
<summary><strong>Click for copy-pasteable commands for Research, Paper Soak, Live MT5 &amp; Obsidian Export</strong></summary>

```bash
# 1. Run Paper Forward Soak pipeline (requires PostgreSQL)
PYTHONPATH=src python scripts/run_paper_pipeline.py

# 2. Run Alpha Factory batch WFO validation
PYTHONPATH=src python scripts/run_alpha_factory.py --help

# 3. Start MT5 REST Bridge (on Wine/Windows Python host)
python scripts/mt5_bridge.py

# 4. Start Trading Daemon (MT5 or Paper via QUANTARA_BROKER env)
PYTHONPATH=src python -m quantara.trading.daemon --broker mt5

# 5. Refresh local Parquet market data from MT5 Bridge
PYTHONPATH=src python scripts/refresh_market_data.py --all-symbols --timeframe 15m

# 6. Export read-only Markdown/Canvas status reports to an Obsidian vault
PYTHONPATH=src python scripts/export_obsidian_notes.py --once --vault-dir ./vault_output
```

</details>

---

## <img src="docs/assets/icon-test.svg" width="20" height="20" align="absmiddle" alt=""/> Verification &amp; Test Suite

Quantara ships with a comprehensive `pytest` suite covering numerical precision, StrategySpec DSL validation, feature causality, position sizing, Fortress risk limits, and Telegram/control routing.

```bash
# Run core deterministic tests (no DB required)
PYTHONPATH=src pytest \
  tests/test_intermarket_features.py \
  tests/test_spec_evaluator.py \
  tests/test_strategies_spec.py \
  tests/test_position_sizing.py \
  tests/test_context_provider.py \
  -v

# Run full lint & type checks
ruff check src tests
mypy src
```

<details>
<summary><strong>Troubleshooting Common Setup Questions</strong></summary>

- **`ModuleNotFoundError: No module named 'quantara'`**: Prefix commands with `PYTHONPATH=src` (or activate the `uv sync` virtual environment where `quantara` is editable-installed).
- **`DataStalenessError` during offline backtests**: Set `QUANTARA_ALLOW_STALE_DATA=true` in `.env` when running research against local/historical archives.
- **`QUANTARA_DATABASE_URL must be set explicitly`**: Ensure `.env` exists and `QUANTARA_DATABASE_URL` is exported before starting PostgreSQL-backed services or `alembic upgrade head`.
- **Docker Postgres port conflict**: `compose.yaml` binds Postgres 18 to `127.0.0.1:55432` to avoid conflicting with an existing local Postgres on `5432`.

</details>

---

## <img src="docs/assets/icon-docs.svg" width="20" height="20" align="absmiddle" alt=""/> Documentation Hub

| Document | Description |
| :--- | :--- |
| [System Handbook](docs/QUANTARA_SYSTEM_HANDBOOK.md) | Complete architectural guide covering data ingestion, WFO/CPCV, Fortress, and execution |
| [Architecture Decision Records](docs/adr/README.md) | Numbered ADRs (`ADR-01` through `ADR-39`) documenting every core design invariant |
| [Alpha Factory Implementation Plan](docs/architecture/ALPHA_FACTORY_IMPLEMENTATION_PLAN.md) | Deep dive into hypothesis synthesis, validation gates, and strategy promotion |
| [Fortress Prop Rule Engine](docs/architecture/FORTRESS_PROP_RULE_ENGINE.md) | Risk firewall rules, daily loss enforcement, and drawdown throttles |
| [Security Policy](SECURITY.md) | Secret hygiene, dual-node isolation boundaries, and responsible reporting |

---

<div align="center">
  <sub>Built with exact <code>Decimal</code> precision · Licensed under the <a href="LICENSE">MIT License</a></sub>
</div>
