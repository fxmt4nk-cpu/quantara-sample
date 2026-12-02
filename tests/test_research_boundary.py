"""Boundary gate: research code must never import execution/brokerage (R9)."""

from __future__ import annotations

from pathlib import Path

from quantara.research.boundary import find_forbidden_imports

RESEARCH_ROOT = Path(__file__).resolve().parents[1] / "src" / "quantara" / "research"


def test_research_package_has_no_forbidden_imports() -> None:
    violations = find_forbidden_imports(RESEARCH_ROOT)

    assert violations == []


def _write(tmp_path: Path, rel: str, source: str) -> Path:
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


def _scan(tmp_path: Path) -> list[str]:
    return find_forbidden_imports(tmp_path / "src" / "quantara" / "research")


def test_relative_import_into_execution_is_flagged(tmp_path: Path) -> None:
    # from quantara.research.mod:  from ..execution import gateway
    path = _write(
        tmp_path,
        "src/quantara/research/mod.py",
        "from ..execution import gateway\n",
    )

    assert [f"{path}: quantara.execution"] == _scan(tmp_path)


def test_deep_relative_import_into_execution_is_flagged(tmp_path: Path) -> None:
    # from quantara.research.deep.mod:  from ...execution import gateway
    path = _write(
        tmp_path,
        "src/quantara/research/deep/mod.py",
        "from ...execution import gateway\n",
    )

    assert [f"{path}: quantara.execution"] == _scan(tmp_path)


def test_relative_import_from_module_form_is_flagged(tmp_path: Path) -> None:
    # from quantara.research.mod:  from .. import broker
    path = _write(
        tmp_path,
        "src/quantara/research/mod.py",
        "from .. import broker\n",
    )

    assert [f"{path}: quantara.broker"] == _scan(tmp_path)


def test_from_quantara_import_execution_is_flagged(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "src/quantara/research/mod.py",
        "from quantara import execution\n",
    )

    assert [f"{path}: quantara.execution"] == _scan(tmp_path)


def test_relative_import_that_stays_inside_research_is_allowed(tmp_path: Path) -> None:
    # from quantara.research.deep.mod:  from ..execution import x
    # resolves to quantara.research.execution - a future research module,
    # not the execution side of the house.
    _write(
        tmp_path,
        "src/quantara/research/deep/mod.py",
        "from ..execution import x\n",
    )

    assert _scan(tmp_path) == []


def test_harmless_imports_are_allowed(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "src/quantara/research/mod.py",
        "import pandas\n"
        "from quantara.research import identity\n"
        "from quantara.market_data import NormalizedCandle\n",
    )

    assert _scan(tmp_path) == []
