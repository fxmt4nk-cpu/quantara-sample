# ADR-10: Research Schema and Role Isolation

Status: ACCEPTED
Approved: 2026-10-06 by JAY (Founder/CEO)

## Decision

Research code lives strictly under `quantara.research.*`. It is governed by a two-layer defense-in-depth model combining database role isolation and static build boundaries.

### 1. Database Schema Reality & Role Isolation: `quantara_research`

Migration `0001_initial_data_foundation.py` established six foundation PostgreSQL schemas:
1. `audit` (append-only actor/action audit trail)
2. `journal` (append-only system/quarantine records)
3. `experiments` (strategy definitions, backtest manifests, artifacts, metrics)
4. `research` (append-only facts, macro events, news documents)
5. `market` (market data sources, instruments, mappings, ingestion runs, dataset manifests)
6. `system` (schema and data version registries, system events)

**Current Application Grants vs. Execution Schemas**:
Currently in PostgreSQL, the application role `quantara_app` holds `USAGE` across all six foundation schemas. **Execution-adjacent schemas (e.g. `execution`, `trading`, `broker`, `orders`) do not yet exist in PostgreSQL**. Live trading and execution gateway infrastructure belong to later roadmap phases.

To prevent research processes from accessing live ingestion and catalog infrastructure, a dedicated PostgreSQL role isolates research access:

```sql
CREATE ROLE quantara_research WITH LOGIN PASSWORD '<password>';
GRANT CONNECT ON DATABASE quantara_dev, quantara_test TO quantara_research;

-- Read-only access to research-relevant foundation schemas (including audit)
GRANT USAGE ON SCHEMA research, experiments, journal, system, audit TO quantara_research;
GRANT SELECT ON ALL TABLES IN SCHEMA research, experiments, journal, system, audit TO quantara_research;
ALTER DEFAULT PRIVILEGES IN SCHEMA research, experiments, journal, system, audit
    GRANT SELECT ON TABLES TO quantara_research;

-- Strictly REVOKE access to market ingestion catalog
REVOKE ALL ON SCHEMA market FROM quantara_research;

-- When future execution, broker, and order schemas are introduced,
-- quantara_research will receive ZERO grants on them.
```

The research role has zero write permissions (`INSERT`, `UPDATE`, `DELETE`), zero access to the `market` schema, and zero access to broker credentials or execution configs.

### 2. Static AST Import Ban (`quantara.research.boundary`)

A mandatory CI build gate parses the AST of every module in `src/quantara/research` and immediately fails if any import touches execution-adjacent modules:
```python
FORBIDDEN_PREFIXES = (
    "quantara.execution",
    "quantara.broker",
    "quantara.trading",
    "quantara.live",
    "quantara.gateway",
    "nautilus_trader",
    "v1.nautilus",
)
```
The boundary scanner resolves both direct and relative import syntax (e.g. `from ..execution import gateway`) against the package structure.

## Why

Phase 4 ruling R9: research code must never possess the capability to execute trades, place orders, or access live broker connections. Soft conventions (naming and linters) can be accidentally bypassed. Only hard schema/role separation combined with build-failing import checks satisfies Phase 0 (§§0.8, 0.16, 0.18) capital separation invariants.

## Constraints & Deviations

- **Role & Credential Boundaries**: Managed strictly by VAULT. No research environment or test runner receives broker credentials.
- **Commit History Note (Deviation)**: The original drafting planned for the import gate to land in the exact same commit as the first research module. In implementation, the initial research module landed at `6041607` (01:35Z) and the AST boundary gate followed 10 minutes later at `e3f8620` (01:45Z) on the isolated `phase-4-build` branch. The gate has been verified green on CI and local runs since.
- **Hardening Follow-Up (Dynamic Imports)**: Per ARES P4-4 adversarial review, static AST inspection intercepts direct and relative import statements, but dynamic imports (such as `importlib.import_module`, `__import__`, or `eval`) require runtime AST call-node banning. A follow-up hardening task will add call-node scanning for dynamic import primitives within `quantara.research`.
- **Founder Gate**: Role creation scripts and production boundaries require VAULT review, ARES approval, and explicit founder (JAY) authorization.
