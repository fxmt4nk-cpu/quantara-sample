"""Unit tests for vault scaffold and initial templates setup."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from quantara.reporting.vault.scaffold import setup_vault_scaffold

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "export_obsidian_notes.py"


def test_setup_vault_scaffold_initial_run(tmp_path: Path) -> None:
    """Test initial scaffold run creates all 5 notes and empty founder_notes directory."""
    vault_dir = tmp_path / "scaffold_vault"

    res = setup_vault_scaffold(vault_dir)

    assert len(res.created_files) == 5
    assert len(res.existing_files) == 0
    assert res.founder_notes_dir_created is True

    # Check files exist
    home_file = vault_dir / "00_HOME.md"
    readme_file = vault_dir / "README_VAULT.md"
    dec_file = vault_dir / "templates" / "decision_record.md"
    strat_file = vault_dir / "templates" / "strategy_review.md"
    prop_file = vault_dir / "templates" / "prop_rules.md"
    founder_dir = vault_dir / "founder_notes"

    assert home_file.is_file()
    assert readme_file.is_file()
    assert dec_file.is_file()
    assert strat_file.is_file()
    assert prop_file.is_file()
    assert founder_dir.is_dir()

    # Check key content
    assert "Quantara Founder Executive Dashboard" in home_file.read_text(encoding="utf-8")
    assert "Quantara Obsidian Vault Rules & Operations" in readme_file.read_text(encoding="utf-8")
    assert "Decision Record" in dec_file.read_text(encoding="utf-8")
    assert "Strategy Review" in strat_file.read_text(encoding="utf-8")
    assert "Prop Firm Rules Sheet" in prop_file.read_text(encoding="utf-8")


def test_setup_vault_scaffold_preserves_user_edits(tmp_path: Path) -> None:
    """Test write_if_missing preserves user edits to scaffold files across runs."""
    vault_dir = tmp_path / "scaffold_preserve_vault"

    # 1. Initial setup
    res1 = setup_vault_scaffold(vault_dir)
    assert len(res1.created_files) == 5

    # 2. Simulate user edits
    home_file = vault_dir / "00_HOME.md"
    custom_home = "# Jay's Custom Home Dashboard\nPersonalized founder content."
    home_file.write_text(custom_home, encoding="utf-8")

    dec_file = vault_dir / "templates" / "decision_record.md"
    custom_dec = "# Custom Decision Record\nCustomized template."
    dec_file.write_text(custom_dec, encoding="utf-8")

    # Add custom private note in founder_notes/
    custom_note = vault_dir / "founder_notes" / "alpha_ideas.md"
    custom_note.write_text("# Top Secret Alpha Ideas\nMy notes.", encoding="utf-8")

    # 3. Subsequent scaffold run
    res2 = setup_vault_scaffold(vault_dir)
    assert len(res2.created_files) == 0
    assert len(res2.existing_files) == 5
    assert res2.founder_notes_dir_created is False

    # 4. Verify edits are preserved untouched
    assert home_file.read_text(encoding="utf-8") == custom_home
    assert dec_file.read_text(encoding="utf-8") == custom_dec
    assert custom_note.read_text(encoding="utf-8") == "# Top Secret Alpha Ideas\nMy notes."


def test_cli_scaffold_export_preserves_edits(tmp_path: Path) -> None:
    """Test CLI --only scaffold creates files on first run and preserves on second."""
    vault_dir = tmp_path / "cli_scaffold_vault"

    # First run
    p1 = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "--vault-dir",
            str(vault_dir),
            "--only",
            "scaffold",
        ],
        capture_output=True,
        text=True,
    )
    assert p1.returncode == 0
    home_file = vault_dir / "00_HOME.md"
    assert home_file.is_file()

    # User edit
    edited_text = "# Edited By Founder"
    home_file.write_text(edited_text, encoding="utf-8")

    # Second run
    p2 = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "--vault-dir",
            str(vault_dir),
            "--only",
            "scaffold",
        ],
        capture_output=True,
        text=True,
    )
    assert p2.returncode == 0
    assert home_file.read_text(encoding="utf-8") == edited_text
