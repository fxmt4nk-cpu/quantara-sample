# QUANTARA v2.1 IMPLEMENTATION PLAN & 18-DAY SPRINT ROADMAP
## Operational Deployment Schedule Leading to 1 December 2026 Go-Live

**Plan Version:** 2.1.0  
**Target Production Date:** 1 December 2026  
**Implementation VPS:** Existing Quantara Research & Control VPS  
**Status:** Approved & In-Progress  

---

### 1. Executive Timeline Overview

The transition to Quantara v2.1 Dual-Track Production Architecture is structured as an 18-day disciplined engineering sprint starting 12 November 2026 and culminating in live capital deployment on 1 December 2026.

```
NOV 12-15       NOV 16-19          NOV 20-24            NOV 25-28         NOV 29-30       DEC 1
+-------------+ +----------------+ +------------------+ +---------------+ +-------------+ +-------+
|  SPRINT 1   | |   SPRINT 2     | |    SPRINT 3      | |   SPRINT 4    | |  SPRINT 5   | | GO-   |
| Core Engine | | Telemetry &    | | Forward Soak &   | | Chaos Drill & | | Freeze &    | | LIVE  |
| Implemented | | Dry Run Fills  | | Multi-Track Test | | Failover Test | | Final Audit | |       |
+-------------+ +----------------+ +------------------+ +---------------+ +-------------+ +-------+
```

---

### 2. Sprint Milestones & Daily Schedule

#### Sprint 1: Core Engine & Isolation Layer (Days 1–4: Nov 12 – Nov 15)
- [x] **Day 1 (Nov 12):**
  - Implement Account Isolation models, registry, and state managers (`src/quantara/accounts/`).
  - Deploy PostgreSQL Alembic migration `0014_dual_track_accounts.py`.
  - Implement `FORTRESS-PROP` with 50% safety buffer doctrine (`src/quantara/fortress/prop_policy.py`).
  - Implement `UniversalPositionSizer` with instrument specifications and adverse rounding.
  - Implement `PortfolioCapitalGovernor` and `PropEvaluationSimulator`.
  - Author comprehensive unit test suites (1,040 tests passing).
- [ ] **Day 2 (Nov 13):**
  - Wire `AccountIsolationGuard` into main order dispatch loop in `src/quantara/control/`.
  - Connect `UniversalPositionSizer` to strategy execution signal generators.
  - Test `/prop_status`, `/prop_rules`, `/portfolio`, `/prop_simulate` Discord slash commands in test guild.
- [ ] **Day 3 (Nov 14):**
  - Validate historical trade stream replay through `PropEvaluationSimulator`.
  - Generate automated Monte Carlo report artifacts for Prop Account Phase 1 & Phase 2 expectations.
- [ ] **Day 4 (Nov 15):**
  - End of Sprint 1 Audit: Confirm 100% test pass rate and database schema stability.

#### Sprint 2: Dedicated Prop Adapter & Telemetry (Days 5–8: Nov 16 – Nov 19)
- [ ] **Day 5 (Nov 16):**
  - Construct isolated Prop Firm execution adapter client (`src/quantara/adapters/prop_adapter.py`).
  - Ensure zero credential sharing between Vantage MT5 bridge and Prop Firm bridge.
- [ ] **Day 6 (Nov 17):**
  - Implement automated daily 00:00:00 UTC baseline equity snapshot daemon.
  - Verify daily loss tracking across both realized PnL and floating unrealized loss.
- [ ] **Day 7 (Nov 18):**
  - Implement weekend flattening auto-trigger for Track 2 (Friday 20:45 UTC).
  - Test high-impact news blackout interceptor with simulated ForexFactory calendar events.
- [ ] **Day 8 (Nov 19):**
  - Live dry-run of simulated prop orders; verify append-only journal entries in `trading.prop_lifecycle_events`.

#### Sprint 3: Dual-Track Forward Soak & Performance Validation (Days 9–13: Nov 20 – Nov 24)
- [ ] **Day 9 (Nov 20):**
  - Launch 5-day continuous dual-track forward soak on paper/sandbox environments.
  - Track 1: Vantage MT5 demo mode (\$1,000 balance).
  - Track 2: Prop Firm evaluation sandbox (\$5,000 balance).
- [ ] **Day 10 (Nov 21):**
  - Verify closed-bar decision causality (ADR-14) under heavy market tick volume.
  - Inspect slippage metrics and ECN spread variations across both tracks.
- [ ] **Day 11 (Nov 22):**
  - Validate Portfolio Capital Governor correlation downscaling when EURUSD and GBPUSD trigger simultaneously.
- [ ] **Day 12 (Nov 23):**
  - Reconcile broker positions against internal PostgreSQL state every 60 seconds (`AccountReconciler`).
- [ ] **Day 13 (Nov 24):**
  - End of Sprint 3 Review: Confirm zero orphan positions, zero unhandled exceptions, zero drift.

#### Sprint 4: Chaos Engineering, Security & Failover Rehearsals (Days 14–17: Nov 25 – Nov 28)
- [ ] **Day 14 (Nov 25):**
  - Database Disconnection Test: Terminate PostgreSQL during active trade signal; verify fail-closed order rejection.
- [ ] **Day 15 (Nov 26):**
  - Network Interruption Test: Sever Gateway Node connection for 120 seconds; verify order queue serialization and safe recovery.
- [ ] **Day 16 (Nov 27):**
  - Kill-Switch Hierarchy Drill: Trigger `KILL_SWITCH_PROP`; verify Track 1 (Vantage) continues uninterrupted.
  - Trigger `KILL_SWITCH_PERSONAL`; verify Track 2 continues uninterrupted.
- [ ] **Day 17 (Nov 28):**
  - Final security audit: Verify no API keys, credentials, or private keys in logs, artifacts, or code repository.

#### Sprint 5: Code Freeze & Operational Pre-Launch (Days 18–19: Nov 29 – Nov 30)
- [ ] **Day 18 (Nov 29):**
  - Total code freeze on production branch (`main`).
  - Deploy final database migrations to production database.
  - Perform clean cold restart of all systemd services (`quantara-discord`, `alpha-factory`, `paper-pipeline`).
- [ ] **Day 19 (Nov 30):**
  - Verify live account balance on Track 1 (\$1,000 USD).
  - Register and bind credentials for \$5,000 Prop Firm evaluation account on Track 2.
  - Final readiness sign-off across all 10 operational gates.

#### Launch Day: Live Production Activation (Day 20: 1 December 2026)
- **00:00:00 UTC:** Engage live trading daemons for Track 1 and Track 2.
- **Continuous Monitoring:** Monitor Discord `#ops-telemetry` for first Asian session trade signals.
