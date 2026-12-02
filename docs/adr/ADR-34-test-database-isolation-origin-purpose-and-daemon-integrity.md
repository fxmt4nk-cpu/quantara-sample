# ADR-34: Test Database Isolation, Account Purpose, Strategy Origin, and Daemon Code Integrity

## Status
Accepted

## Context
During institutional security audits on 2026-11-21, several critical environment and data integrity risks were uncovered:
1. **Database Cross-Contamination**: Test executions were writing directly to the production/paper database (`quantara_dev`), generating over 65 ephemeral test accounts (`TEST_ACCOUNT_*`, `e2e_acc_*`, `risk_acc_*`, `DEBUG_ACC`), test positions, and mock strategies.
2. **Missing Separation of Purpose**: The database lacked explicit `account.purpose` and strict `strategy.origin` boundaries, allowing test and dogfood strategies to pollute fleet statistics, readiness calculations, and observability tools.
3. **Daemon Bytecode Staleness**: Long-running background daemons (such as `hermes-orchestrator`, `lifecycle-supervisor`, `paper-pipeline`) running in persistent tmux sessions continued executing stale pre-remediation bytecode across repository updates without automated drift detection.
4. **Paper Feed Mode Ambiguity**: Historical parquet replays and live-feed executions lacked strict database tagging, creating risk that replay trades could inadvertently count toward Option B graduation.

## Decision
1. **Strict Test Database Isolation Guard**:
   - The test suite is strictly bound to `quantara_test`.
   - A hard pytest configuration guard is implemented in `tests/conftest.py`. If `QUANTARA_DATABASE_URL` targets the production database (`quantara_dev`), the test suite aborts immediately (`pytest.exit`, returncode 1).
   - Test fixtures that generate accounts, orders, and positions must completely clean up during teardown, leaving zero database residue.
2. **Schema Separation of Purpose & Origin**:
   - Alembic migration `0019_account_purpose_and_strict_origin` adds `account_purpose` (`paper_primary`, `paper_soak`, `test`) to `trading.paper_accounts` and `trading.account_profiles`.
   - `QUANTARA_PAPER_PRIMARY` is classified as `paper_primary`. `QUANTARA_PAPER_V2` is classified as `paper_soak`. All test accounts are tagged `test`.
   - `strategy.origin` (`production`, `test`, `dogfood`) is enforced via check constraints across `registry.promoted_strategies` and `trading.enrolled_strategies`. All test and non-allow-listed strategies default to non-production origins.
   - Observability endpoints (`strategy_performance`, fleet stats, portfolio stats, Option B readiness) exclude non-production origins by default unless `include_test=True`.
3. **Daemon Startup Integrity & Staleness Monitoring**:
   - Every daemon logs its git commit hash and source code hash (`compute_code_hash()`) upon initialization via `record_daemon_startup()`.
   - `scripts/check_daemon_health.py` and `/health` diagnostics compare daemon startup hashes against repository `HEAD`, flagging mismatched processes as `STALE`.
   - A documented manual restart procedure `scripts/restart_daemons.sh` is provided for the founder. Autonomous in-place production restarts remain strictly prohibited.
4. **Causal Data Mode Tagging**:
   - `PaperPipelineRunner` and `PaperTradingPipeline` explicitly tag execution records and telemetry with `data_mode` (`LIVE_FEED | HISTORICAL_REPLAY`). Replay trades are tagged `replay` and permanently disqualified from Option B institutional graduation.

## Consequences
- **Positive**: Complete air-gap between test executions and production paper state. Fleet statistics reflect only genuine production strategies on verified accounts. Stale daemons are immediately visible.
- **Negative / Constraints**: Running tests with `QUANTARA_DATABASE_URL=.../quantara_dev` explicitly fails by design, requiring test execution against `quantara_test`.
