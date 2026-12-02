"""Hard research/execution boundary gate (Phase 4 ruling R9).

Build/CI step: parse every Python file under ``src/quantara/research`` and fail
if any import reaches toward execution, brokerage or trading gateways. Pure
AST scan - running this never executes research code.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

__all__ = ["FORBIDDEN_PREFIXES", "assert_boundary_integrity", "find_forbidden_imports", "main"]

# Research and strategy code must never touch execution or live gateways.
FORBIDDEN_PREFIXES: tuple[str, ...] = (
    "quantara.execution",
    "quantara.broker",
    "quantara.trading",
    "quantara.live",
    "quantara.gateway",
    "nautilus_trader",
    "v1.nautilus",
)

STRATEGY_FORBIDDEN_PREFIXES: tuple[str, ...] = (
    *FORBIDDEN_PREFIXES,
    "quantara.backtesting",
    "quantara.judge",
    "quantara.discovery",
)

BACKTESTING_FORBIDDEN_PREFIXES: tuple[str, ...] = (
    *FORBIDDEN_PREFIXES,
    "quantara.judge",
    "quantara.discovery",
    "sqlalchemy",
    "psycopg",
)

VALIDATION_FORBIDDEN_PREFIXES: tuple[str, ...] = (
    *FORBIDDEN_PREFIXES,
    "quantara.judge",
    "quantara.discovery",
    "sqlalchemy",
    "psycopg",
)

JUDGE_FORBIDDEN_PREFIXES: tuple[str, ...] = (
    *FORBIDDEN_PREFIXES,
    "quantara.backtesting",
    "quantara.discovery",
)

DISCOVERY_FORBIDDEN_PREFIXES: tuple[str, ...] = (
    *FORBIDDEN_PREFIXES,
    "quantara.backtesting",
    "quantara.validation",
    "quantara.judge",
    "quantara.market_data",
    "sqlalchemy",
    "psycopg",
)

CHRONOS_FORBIDDEN_PREFIXES: tuple[str, ...] = (
    *FORBIDDEN_PREFIXES,
    "quantara.backtesting",
    "quantara.validation",
    "quantara.judge",
    "quantara.discovery",
    "sqlalchemy",
    "psycopg",
)

FORTRESS_FORBIDDEN_PREFIXES: tuple[str, ...] = (
    *FORBIDDEN_PREFIXES,
    "quantara.backtesting",
    "quantara.validation",
    "quantara.judge",
    "quantara.discovery",
    "sqlalchemy",
    "psycopg",
)

CERBERUS_FORBIDDEN_PREFIXES: tuple[str, ...] = (
    *FORBIDDEN_PREFIXES,
    "quantara.backtesting",
    "quantara.validation",
    "quantara.judge",
    "quantara.discovery",
    "sqlalchemy",
    "psycopg",
)

TRADING_FORBIDDEN_PREFIXES: tuple[str, ...] = (
    "quantara.backtesting",
    "quantara.validation",
    "quantara.discovery",
    "quantara.research",
    "nautilus_trader",
    "v1.nautilus",
)


def _anchor_dir(root: Path) -> Path:
    """Directory the package path is measured from: the ``quantara`` package
    root when it is an ancestor of ``root`` (normal case), else ``root``'s
    parent, so scans of relocated trees still resolve to stable dotted names."""
    for candidate in (root, *root.parents):
        if candidate.name == "quantara":
            return candidate
    return root.parent


def _package_parts(path: Path, root: Path) -> list[str]:
    """Dotted parts of the package *containing* ``path`` (its directory)."""
    anchor = _anchor_dir(root)
    relative = path.relative_to(anchor)
    return [anchor.name, *relative.parts[:-1]]


def _from_import_names(node: ast.ImportFrom, package: list[str]) -> list[str]:
    """Resolve an ``ImportFrom`` to absolute dotted names.

    Relative imports (``node.level > 0``) are resolved against the file's own
    package exactly as Python does: level 1 = this package, level 2 = its
    parent, and so on. Without this, ``from ..execution import gateway`` inside
    ``quantara.research`` reports only the bare tail ``execution`` and slips
    past the prefix check.
    """
    if node.level == 0:
        if node.module is None:
            return []
        names = [node.module]
        # ``from quantara import execution`` must also count as
        # ``quantara.execution``, not just ``quantara``.
        names.extend(f"{node.module}.{alias.name}" for alias in node.names if alias.name != "*")
        return names

    depth = node.level - 1
    # A level deeper than the package is an ImportError at runtime ("beyond
    # top-level"); clamp so the scan stays total instead of raising.
    base = package[: len(package) - depth] if depth <= len(package) else []
    if node.module is not None:
        return [".".join([*base, *node.module.split(".")])]
    return [".".join([*base, alias.name]) for alias in node.names if alias.name != "*"]


def _imported_names(tree: ast.AST, path: Path, root: Path) -> set[str]:
    package = _package_parts(path, root)
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            names.update(_from_import_names(node, package))
    return names


def find_forbidden_imports(
    root: str | Path,
    forbidden: tuple[str, ...] | None = None,
) -> list[str]:
    """Return ``file: import`` lines that breach the boundary."""
    root_path = Path(root)
    prefixes = FORBIDDEN_PREFIXES if forbidden is None else forbidden
    violations: list[str] = []
    for path in sorted(root_path.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for name in sorted(_imported_names(tree, path, root_path)):
            if any(name == p or name.startswith(f"{p}.") for p in prefixes):
                violations.append(f"{path}: {name}")
    return violations


def main() -> int:
    targets: list[tuple[Path, tuple[str, ...]]] = [
        (Path("src/quantara/research"), FORBIDDEN_PREFIXES),
    ]
    strat_dir = Path("src/quantara/strategies")
    if strat_dir.exists():
        targets.append((strat_dir, STRATEGY_FORBIDDEN_PREFIXES))
    backtest_dir = Path("src/quantara/backtesting")
    if backtest_dir.exists():
        targets.append((backtest_dir, BACKTESTING_FORBIDDEN_PREFIXES))
    validation_dir = Path("src/quantara/validation")
    if validation_dir.exists():
        targets.append((validation_dir, VALIDATION_FORBIDDEN_PREFIXES))
    judge_dir = Path("src/quantara/judge")
    if judge_dir.exists():
        targets.append((judge_dir, JUDGE_FORBIDDEN_PREFIXES))
    discovery_dir = Path("src/quantara/discovery")
    if discovery_dir.exists():
        targets.append((discovery_dir, DISCOVERY_FORBIDDEN_PREFIXES))
    chronos_dir = Path("src/quantara/chronos")
    if chronos_dir.exists():
        targets.append((chronos_dir, CHRONOS_FORBIDDEN_PREFIXES))
    fortress_dir = Path("src/quantara/fortress")
    if fortress_dir.exists():
        targets.append((fortress_dir, FORTRESS_FORBIDDEN_PREFIXES))
    cerberus_dir = Path("src/quantara/cerberus")
    if cerberus_dir.exists():
        targets.append((cerberus_dir, CERBERUS_FORBIDDEN_PREFIXES))
    trading_dir = Path("src/quantara/trading")
    if trading_dir.exists():
        targets.append((trading_dir, TRADING_FORBIDDEN_PREFIXES))
    factory_dir = Path("src/quantara/factory")
    if factory_dir.exists():
        targets.append((factory_dir, FORBIDDEN_PREFIXES))

    all_violations: list[str] = []
    for root, forbidden in targets:
        violations = find_forbidden_imports(root, forbidden=forbidden)
        for line in violations:
            print(f"FORBIDDEN import -> {line}", file=sys.stderr)
        all_violations.extend(violations)

    if all_violations:
        print(f"{len(all_violations)} boundary violation(s)", file=sys.stderr)
        return 1
    print("boundary gates: OK")
    return 0


def assert_boundary_integrity() -> None:
    """Validate architectural boundary integrity. Raise RuntimeError on violation."""
    code = main()
    if code != 0:
        raise RuntimeError(
            "Architectural boundary integrity check failed: forbidden imports detected"
        )


if __name__ == "__main__":
    raise SystemExit(main())
