# ADR-23: Account, Credential, and Role Isolation (`quantara_trade`)

Status: ACCEPTED (DEC-007)
Date: 2026-10-08 (Ratified 2026-10-25)

## Context

Phase 5 defined `quantara_lab` (research runner) and `quantara_judge` (validation gatekeeper). Introducing trading execution into either role violates least-privilege principles: compromised backtests could place live trades, or judge services could bypass execution controls. Furthermore, mixing paper and live credentials creates existential risks of placing real capital orders during paper validation.

## Decision

1. **New Database Role: `quantara_trade`:**
   A dedicated PostgreSQL role `quantara_trade` is established for trading execution:
   - Owns and writes to schema `trading` (`trading.active_orders`, `trading.order_events`, `trading.paper_positions`, `trading.executions`).
   - Read-only access to `registry.promoted_strategies`.
   - Read-only access to `market` datasets.
   - Zero access to `experiments` or `registry` state transition tables.
   - Existing roles `quantara_lab` and `quantara_judge` have **ZERO access** to schema `trading` and zero access to broker credentials.
2. **Environment & Account Isolation:**
   Phase 6 operates strictly inside isolated `Paper` environments.
   - Paper database entries are bound to an explicit `account_type = 'PAPER'`.
   - Production/live broker endpoints and credentials are strictly prohibited in Phase 6 deployment configurations.
3. **Structural Credential Isolation:**
   Broker API keys/secrets are injected via environment variables accessible exclusively to the CERBERUS runtime process running as `quantara_trade`.
   - AI agents, prompt templates, and strategy DSL evaluators have zero visibility or memory access to broker credentials.
   - AST boundary checks enforce that `quantara.strategies` and `quantara.discovery` cannot import execution or credential modules.
4. **Dynamic Host Address Decoupling & Network Air-Gap Topology (Phase 5 Update):**
   - Host and Gateway node addresses are strictly decoupled from source code into environment variables:
     - `QUANTARA_RESEARCH_HOST`: Research Node external IP (`203.0.113.20`).
     - `QUANTARA_GATEWAY_HOST`: Live Gateway VPS external IP (`203.0.113.11`, legacy `203.0.113.10`).
     - `QUANTARA_GATEWAY_INTERNAL_IP`: VPC internal IP for encrypted SSH tunnel (`127.0.0.1`).
     - `QUANTARA_LEGACY_GATEWAY_HOST`: Historical gateway address (`203.0.113.10`).
   - Source code files query environment variables with safe defaults.
   - `NetworkEgressPolicy` dynamically aggregates all configured gateway IP variables into its egress blocklist to prevent research workers from establishing direct connections to live execution nodes.
   - **Infrastructure Operational Requirement (Founder Action)**: Reserve static external IP addresses on Google Cloud Platform (GCP) for both Research Node and Gateway VPS to prevent dynamic IP drift upon node reboot or VM recreation.

## Consequences

- Full cryptographic and relational separation between research, judgment, and execution.
- Accidental deployment of live credentials in paper environments is structurally impossible.
- Dynamic IP address changes do not require codebase modification or create silent network tunnel failures.
