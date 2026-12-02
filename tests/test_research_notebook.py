"""Unit tests verifying Google Colab Strategy Research notebook and fixtures."""

from __future__ import annotations

import csv
import json
from pathlib import Path


def test_notebook_structure_and_syntax() -> None:
    nb_path = Path("notebooks/quantara_strategy_research.ipynb")
    assert nb_path.exists(), "Notebook file missing"

    with open(nb_path, encoding="utf-8") as f:
        nb = json.load(f)

    assert nb.get("nbformat") == 4
    cells = nb.get("cells", [])
    assert len(cells) >= 10, f"Expected at least 10 cells, got {len(cells)}"

    # Check that all 7 sections are present across cell sources
    all_text = " ".join("".join(c.get("source", [])) for c in cells)
    assert "SECTION 1: Bootstrap" in all_text
    assert "SECTION 2" in all_text
    assert "SECTION 3: Strategy Specification" in all_text
    assert "SECTION 4: Authoritative Backtest Simulation" in all_text
    assert "SECTION 5: Adversarial Robustness" in all_text
    assert "SECTION 6" in all_text
    assert "SECTION 7: Canonical Export" in all_text
    assert "assert_boundary_integrity" in all_text
    assert "AuthoritativeSimulator" in all_text
    assert "ICT_ORDER_BLOCK" in all_text
    assert "ICT_2022_MODEL" in all_text
    assert "ICT_SILVER_BULLET" in all_text


def test_demo_fixtures_integrity() -> None:
    fixtures = [
        Path("notebooks/fixtures/btcusdt_15m_demo.csv"),
        Path("notebooks/fixtures/eurusd_15m_demo.csv"),
    ]
    for p in fixtures:
        assert p.exists(), f"Fixture {p} missing"
        with open(p, encoding="utf-8") as f:
            reader = csv.DictReader(f)
            rows = list(reader)
        assert len(rows) >= 1000, f"Expected at least 1000 rows in {p}, got {len(rows)}"
        assert {"timestamp_ms", "open", "high", "low", "close", "volume"}.issubset(
            reader.fieldnames or []
        )
