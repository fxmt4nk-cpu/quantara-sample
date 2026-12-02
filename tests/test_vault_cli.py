"""Tests for Obsidian vault export CLI."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "export_obsidian_notes.py"


def test_cli_help() -> None:
    """Test --help prints usage and exits 0."""
    res = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--help"],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    assert "Quantara read-only Obsidian vault exporter" in res.stdout


def test_cli_missing_vault_dir_exits_2() -> None:
    """Test invocation without vault-dir or QUANTARA_VAULT_DIR exits 2."""
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in ("QUANTARA_VAULT_DIR", "QUANTARA_DATABASE_URL_READONLY", "QUANTARA_DATABASE_URL")
    }
    res = subprocess.run(
        [sys.executable, str(SCRIPT_PATH)],
        env=clean_env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 2
    combined = res.stdout + res.stderr
    assert "Missing vault directory" in combined


def test_cli_vault_dir_inside_repo_rejected() -> None:
    """Test configuring vault directory inside repository fails closed with exit 2."""
    inside_repo_vault = REPO_ROOT / "test_vault_internal"
    res = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--vault-dir", str(inside_repo_vault)],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 2
    combined = res.stdout + res.stderr
    assert "Safety violation" in combined


def test_cli_missing_db_url_exits_2(tmp_path: Path) -> None:
    """Test invocation needing DB without DB url exits 2."""
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("QUANTARA_DATABASE_URL_READONLY", "QUANTARA_DATABASE_URL")
    }
    vault_dir = tmp_path / "vault_cli_test"
    res = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "--vault-dir",
            str(vault_dir),
            "--only",
            "strategies",
        ],
        env=clean_env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 2
    combined = res.stdout + res.stderr
    assert "Missing database URL" in combined


def test_cli_dry_run_writes_zero_files(tmp_path: Path) -> None:
    """Test --dry-run reports actions but writes 0 files to disk."""
    vault_dir = tmp_path / "dry_vault"
    res = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "--vault-dir",
            str(vault_dir),
            "--dry-run",
            "--only",
            "scaffold",
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    combined = res.stdout + res.stderr
    assert "[DRY RUN] Would write" in combined
    # Confirm directory was either not created or has 0 files
    if vault_dir.exists():
        assert len(list(vault_dir.rglob("*.md"))) == 0


def test_cli_scan_only_clean(tmp_path: Path) -> None:
    """Test --scan-only exits 0 on clean vault."""
    vault_dir = tmp_path / "clean_vault"
    vault_dir.mkdir()
    (vault_dir / "clean_note.md").write_text("# Clean Note\nNo secrets here.", encoding="utf-8")

    res = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "--vault-dir",
            str(vault_dir),
            "--scan-only",
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    combined = res.stdout + res.stderr
    assert "CLEAN" in combined


def test_cli_scan_only_with_secret_exits_1(tmp_path: Path) -> None:
    """Test --scan-only exits 1 when finding accidental secret pattern."""
    vault_dir = tmp_path / "dirty_vault"
    vault_dir.mkdir()
    (vault_dir / "secret_leak.md").write_text(
        "# Leak Note\nDSN: postgresql://admin:SecretPass999@localhost:5432/prod_db",
        encoding="utf-8",
    )

    res = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_PATH),
            "--vault-dir",
            str(vault_dir),
            "--scan-only",
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 1
    combined = res.stdout + res.stderr
    assert "FAILED" in combined or "FINDING" in combined
