"""Boundary gate tests for quantara.strategies (ADR-11, Phase 5)."""

from __future__ import annotations

from pathlib import Path

from quantara.research.boundary import STRATEGY_FORBIDDEN_PREFIXES, find_forbidden_imports

STRATEGIES_ROOT = Path(__file__).resolve().parents[1] / "src" / "quantara" / "strategies"


def test_strategies_package_has_no_forbidden_imports() -> None:
    violations = find_forbidden_imports(STRATEGIES_ROOT, forbidden=STRATEGY_FORBIDDEN_PREFIXES)
    assert violations == []


def _write(tmp_path: Path, rel: str, source: str) -> Path:
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


def _scan(tmp_path: Path) -> list[str]:
    return find_forbidden_imports(
        tmp_path / "src" / "quantara" / "strategies",
        forbidden=STRATEGY_FORBIDDEN_PREFIXES,
    )


def test_strategy_importing_execution_is_flagged(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "src/quantara/strategies/bad.py",
        "from quantara.execution import broker_client\n",
    )
    violations = _scan(tmp_path)
    assert any(str(path) in v and "quantara.execution" in v for v in violations)


def test_strategy_importing_backtesting_is_flagged(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "src/quantara/strategies/bad.py",
        "from quantara.backtesting.engine import Simulator\n",
    )
    violations = _scan(tmp_path)
    assert any(str(path) in v and "quantara.backtesting" in v for v in violations)


def test_strategy_importing_judge_is_flagged(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "src/quantara/strategies/bad.py",
        "import quantara.judge\n",
    )
    assert [f"{path}: quantara.judge"] == _scan(tmp_path)


def test_strategy_relative_import_escaping_boundary_is_flagged(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "src/quantara/strategies/bad.py",
        "from ..execution import order_router\n",
    )
    assert [f"{path}: quantara.execution"] == _scan(tmp_path)
