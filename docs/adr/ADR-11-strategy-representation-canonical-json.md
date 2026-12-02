# ADR-11: Strategy Representation as Canonical JSON (Strategies as Data)

Status: ACCEPTED
Approved: 2026-10-07 by JAY (Founder/CEO) — DEC-006

## Decision

Strategies in Quantara Phase 5 are declared strictly as machine-readable, canonical JSON documents (`StrategySpec`). No user-, agent-, or AI-authored executable Python code is ever executed in the backtesting or trading paths.

A `StrategySpec` references:
1. Registered technical features (`name@version`, e.g., `ema@1.0.0`).
2. Audited, immutable signal operators and templates (e.g., `cross_above`, `atr_multiple`).
3. Declarative execution and risk configurations (`sizing_model`, `intrabar_policy`).

Identity is derived strictly from cryptographic hashes of the canonical JSON representation:
- `structure_hash = sha256(canonical_json(spec_excluding_params))`
- `params_hash = sha256(canonical_json(parameters))`
- `strategy_id = sha256(structure_hash + params_hash)`

## Why

1. **Elimination of Arbitrary Code Execution:** Python code in strategy files introduces arbitrary code injection, dynamic imports (`importlib`), file-system access, and network leaks.
2. **Deterministic Identity:** Two identical parameterizations yield the exact same `strategy_id` across different machines and operating systems.
3. **Data Provenance:** Strategies can be stored in PostgreSQL (`JSONB`), validated against JSON schemas, and compared via AST/structure diffs without compiling or executing untrusted code.

## Constraints & Security

- **Forbidden Fields:** The `StrategySpec` parser rejects any fields specifying arbitrary code, custom functions, or return targets (e.g., `target_return`, `daily_quota`).
- **Closed-Bar Semantics:** Signal operators evaluate strictly on closed bars ($t \le \text{bar\_end}$). Forward operators or negative lags are rejected by the DSL parser.
- **AST Import Gate:** CI gate (`python -m quantara.research.boundary`) enforces that `quantara.strategies` imports only registered feature contracts and contains no execution or network dependencies.
