# Quantara Development System Architecture (VPS 2)

> **Document Class:** Production Infrastructure & Development Node Specification  
> **Target Node:** VPS 2 (`203.0.113.20` / `quantara-alpha-factory-01`)  
> **Status:** Fully Deployed & Verified Live (Updated: 2026-11-12)  
> **Causality & Financial Standard:** ADR-12 (Decimal bit-exact), ADR-14 (closed-bar invariants)  

> [!NOTE]
> **Operational Architecture Consolidation (2026-11-12):**
> All active autonomous daemons have been consolidated into `/opt/quantara` on branch `quantara-dev`. Legacy systemd service `quantara-alpha-factory.service` in `/opt/quantara` was permanently disabled. Current daemons operate via tmux sessions (`alpha-factory`, `paper-pipeline`, `strategy-crawler`) and systemd (`quantara-discord.service`) with OmniRoute multi-combos (`combo/alpha`, `combo/atlas`), PostgreSQL 16 causal journaling, and dedicated 60-second `#ai-context` token runway telemetry.  

---

## 1. System Overview & Node Topology

Quantara operates a dual-node cloud topology that strictly isolates **Live Trading Execution** from **Autonomous Research & Development**:

- **VPS 1 (`203.0.113.10`) — Live Trading Node:**
  - Dedicated exclusively to MT5 Windows Wine emulation (port 8001), order routing daemon, PostgreSQL (`quantara_live`, `quantara_dev`), and daily trade journal reports (`quantara-journal-report.timer`).
  - Zero development, zero external code compilers, zero LLM training sandboxes.
- **VPS 2 (`203.0.113.20`) — Autonomous Development & Research Node:**
  - Dedicated to continuous strategy generation, adversarial validation gates, LLM API key pooling, mobile-first agent orchestration, and isolated development worktrees.
  - Hosts 16 GB RAM (13 GB free), 58 GB SSD (40 GB free), Ubuntu Linux.

```
+-----------------------------------------------------------------------------------------+
|                               VPS 2 (203.0.113.20)                                      |
|                                                                                         |
|  [Background 24/7 Services] (Untouched)        [Isolated Development Workspace]         |
|  Dir: /opt/quantara                       Dir: /opt/quantara              |
|  Git: backup/vps2-alpha-factory-20261106       Git: dev (tracks origin/master)          |
|  - quantara-alpha-factory.service [ACTIVE]     - Dedicated Python 3.12 .venv (130 pkgs) |
|  - quantara-discord.service       [ACTIVE]     - PostgreSQL 16 local: quantara_dev      |
|  - quantara-strategy-bot.service  [ACTIVE]       (Migrated to 0012_mt5_trade_attrib)    |
|                                                - Core unit test suite: 19/19 PASSED     |
|                                                                                         |
|  [Mobile & Remote Tooling]                     [Zero-Dollar LLM Gateway]                |
|  - AGY CLI: ~/.local/bin/agy                   - Docker Container: omniroute            |
|  - AGY Remote Daemon: "quantara-vps2"          - Port: 20128 (Web UI & /v1 models)      |
|    (https://antigravity.google.com)            - Pooled: 5–6 Kiro accounts, 250 credits |
|  - Tmux Session: dev-console                   - Claude combos: auto/best-coding,       |
|    (attach: tmux a -t dev-console)               auto/best-reasoning, auto/best-fast    |
|  - OpenMausBot Server: Port 8799                                                        |
|    (Docker host net, /workspace mounted)                                                |
|                                                                                         |
|  [System Resources]                                                                     |
|  - RAM: 15 GiB Total | 1.8 GiB Used | 13.0 GiB Available                                |
|  - Disk: 58 GB Total | 18 GB Used   | 40.0 GB Available                                 |
+-----------------------------------------------------------------------------------------+
```

---

## 2. Infrastructure Components

### 2.1. Git Worktree Isolation
To prevent development, experimental code, or package updates from disturbing 24/7 background research loops, the repository uses **Git Worktrees**:
- **Service Root (`/opt/quantara`)**:
  - Serves systemd user services: `quantara-alpha-factory`, `quantara-discord`, `quantara-strategy-bot`.
  - Stays locked on stable release branch.
- **Active Dev Root (`/opt/quantara`)**:
  - Independent working tree on branch `dev` (tracking `origin/master`).
  - Shares underlying `.git` storage (zero redundant disk usage).
  - Contains dedicated virtual environment (`.venv`) with 130 pinned dependencies managed by `uv`.

### 2.2. Isolated Local Database (PostgreSQL 16)
- **Engine**: PostgreSQL 16.15 running locally on VPS 2 (`localhost:5432`).
- **Target Database**: `quantara_dev`.
- **Role Hierarchy**:
  - `quantara_owner` (NOLOGIN, schema owner)
  - `quantara_migrator` (LOGIN, schema migrator)
  - `quantara_app` (LOGIN, DML access)
  - `jay` (SUPERUSER, developer role granted `quantara_owner`)
- **Schema Head**: Fully migrated to revision `0012_mt5_trade_attribution` via Alembic.

### 2.3. Zero-Cost LLM Gateway (OmniRoute)
- **Container**: `diegosouzapw/omniroute:latest` running on port `20128`.
- **Storage Volume**: Mounted from `/home/quantara/omniroute-data` (SQLite database `storage.sqlite` and session secrets `server.env`).
- **Account Pool**: Aggregates 5–6 active Kiro developer accounts with ~250 rotational credits.
- **Virtual Endpoints**:
  - `auto/best-coding` (Claude 3.5 Sonnet / Qwen 2.5 Coder combo)
  - `auto/best-reasoning` (DeepSeek R1 / o1 reasoning combo)
  - `auto/best-fast` (Flash / Mini combo)
- **Context Capacity**: 2,000,000 token context window with full tool calling and thinking modalities enabled.

### 2.4. OpenMausBot Multi-Agent Workspace
- **Container**: `ghcr.io/milind-soni/openmausbot:latest` running in host network mode.
- **Server Port**: `8799` (HTTP/WebSocket API) and `8800` (Webhook receiver).
- **Workspace Mount**: Bound directly to `/opt/quantara`.
- **Authentication**: Zero passwords; authenticated via 30-day device pairing tokens.

---

## 3. Remote & Mobile Control Runbook

### 3.1. Google Antigravity (AGY) Web & Mobile
- **Instance Identifier**: `quantara-vps2`
- **Access URL**: [https://antigravity.google.com](https://antigravity.google.com)
- **Daemon Management**:
  ```bash
  agy remote-control status
  agy remote-control start --name "quantara-vps2"
  ```

### 3.2. OpenMausBot Desktop & Web Pairing
- **Pairing URL**: `http://203.0.113.20:8799/pair#code=<CODE>`
- **Generate Fresh Code (24h validity)**:
  ```bash
  sudo docker exec openmausbot node dist-server/openmausbot.js pair --label "<DeviceName>" --public-url http://203.0.113.20:8799 --ttl 24h
  ```
- **Desktop Connection**: In OpenMausBot desktop application, select **Server -> Add Server from Copied Pairing Link** or paste URL directly.

### 3.3. Persistent Terminal (Tmux)
- **Session Name**: `dev-console`
- **Attach**:
  ```bash
  ssh quantara@203.0.113.20 -t "tmux a -t dev-console"
  ```
- **Detach**: `Ctrl-b` followed by `d`.
