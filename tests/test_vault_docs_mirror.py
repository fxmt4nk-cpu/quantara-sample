"""Unit tests for docs mirror module."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from quantara.reporting.vault.docs_mirror import (
    ALLOWED_DOCS_SUBDIRS,
    DocsMirrorResult,
    mirror_repo_docs,
)


@pytest.fixture
def fake_repo(tmp_path: Path) -> tuple[Path, Path]:
    """Create a temporary repo structure with sample docs and a separate vault dir."""
    repo_root = tmp_path / "repo"
    vault_dir = tmp_path / "vault"

    repo_root.mkdir()
    vault_dir.mkdir()

    docs_dir = repo_root / "docs"
    docs_dir.mkdir()

    # Top level doc
    (docs_dir / "README.md").write_text("# Project Overview\nClean doc.", encoding="utf-8")

    # Subdir docs
    adr_dir = docs_dir / "adr"
    adr_dir.mkdir()
    (adr_dir / "ADR-0012.md").write_text("# ADR 12\nDecimal precision.", encoding="utf-8")

    runbooks_dir = docs_dir / "runbooks"
    runbooks_dir.mkdir()
    (runbooks_dir / "deploy.md").write_text("# Deploy Runbook\nSteps.", encoding="utf-8")

    return repo_root, vault_dir


def test_mirror_repo_docs_normal(fake_repo: tuple[Path, Path]) -> None:
    repo_root, vault_dir = fake_repo
    fixed_now = datetime(2026, 11, 22, 12, 0, 0, tzinfo=UTC)

    result = mirror_repo_docs(repo_root, vault_dir, now=fixed_now)

    assert isinstance(result, DocsMirrorResult)
    assert result.total_scanned == 3
    assert result.written_count == 3
    assert result.unchanged_count == 0
    assert len(result.skipped_secrets) == 0
    assert len(result.needs_items) == 0

    # Verify mirrored files in vault
    vault_top = vault_dir / "repo_docs" / "README.md"
    vault_adr = vault_dir / "repo_docs" / "adr" / "ADR-0012.md"
    vault_runbook = vault_dir / "repo_docs" / "runbooks" / "deploy.md"

    assert vault_top.is_file()
    assert vault_adr.is_file()
    assert vault_runbook.is_file()

    adr_content = vault_adr.read_text(encoding="utf-8")
    assert "mirrored_from: docs/adr/ADR-0012.md" in adr_content
    assert "mirrored_at: 2026-11-22T12:00:00Z" in adr_content
    assert "read_only: true" in adr_content
    assert "# ADR 12" in adr_content


def test_mirror_repo_docs_idempotent(fake_repo: tuple[Path, Path]) -> None:
    repo_root, vault_dir = fake_repo
    now1 = datetime(2026, 11, 22, 12, 0, 0, tzinfo=UTC)
    now2 = datetime(2026, 11, 22, 12, 5, 0, tzinfo=UTC)

    res1 = mirror_repo_docs(repo_root, vault_dir, now=now1)
    assert res1.written_count == 3

    # Second run at later timestamp without source change
    res2 = mirror_repo_docs(repo_root, vault_dir, now=now2)
    assert res2.written_count == 0
    assert res2.unchanged_count == 3


def test_mirror_skips_secrets(fake_repo: tuple[Path, Path]) -> None:
    repo_root, vault_dir = fake_repo
    docs_dir = repo_root / "docs"

    # Add a doc with a fake secret (DSN with password)
    secret_doc = docs_dir / "runbooks" / "secret_setup.md"
    secret_doc.write_text(
        "# Secret Runbook\nConnecting: postgresql://admin:SuperSecretPassword123@localhost:5432/db",
        encoding="utf-8",
    )

    result = mirror_repo_docs(repo_root, vault_dir)

    assert "docs/runbooks/secret_setup.md" in result.skipped_secrets
    assert any("secret_setup.md" in item.title for item in result.needs_items)

    # Ensure the secret file was never written to vault
    dest_file = vault_dir / "repo_docs" / "runbooks" / "secret_setup.md"
    assert not dest_file.exists()


def test_mirror_skips_symlinks(fake_repo: tuple[Path, Path]) -> None:
    repo_root, vault_dir = fake_repo
    docs_dir = repo_root / "docs"

    # Create target outside docs and symlink to it
    outside = repo_root / "external.md"
    outside.write_text("# Escaped doc", encoding="utf-8")

    link_doc = docs_dir / "architecture" / "linked.md"
    (docs_dir / "architecture").mkdir()
    link_doc.symlink_to(outside)

    result = mirror_repo_docs(repo_root, vault_dir)

    assert "docs/architecture/linked.md" in result.skipped_symlinks
    dest_file = vault_dir / "repo_docs" / "architecture" / "linked.md"
    assert not dest_file.exists()


def test_mirror_skips_oversized_doc(
    fake_repo: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo_root, vault_dir = fake_repo
    docs_dir = repo_root / "docs"

    big_doc = docs_dir / "adr" / "huge.md"
    big_doc.write_text("A" * 100, encoding="utf-8")

    # Lower MAX_DOC_SIZE_BYTES for testing
    import quantara.reporting.vault.docs_mirror as dm

    monkeypatch.setattr(dm, "MAX_DOC_SIZE_BYTES", 50)

    result = mirror_repo_docs(repo_root, vault_dir)

    assert "docs/adr/huge.md" in result.skipped_oversized
    assert any("huge.md" in item.title for item in result.needs_items)
    dest_file = vault_dir / "repo_docs" / "adr" / "huge.md"
    assert not dest_file.exists()


def test_mirror_ignores_vault_generated_folder(fake_repo: tuple[Path, Path]) -> None:
    repo_root, vault_dir = fake_repo
    docs_dir = repo_root / "docs"

    # Create excluded folder
    gen_dir = docs_dir / "vault_generated"
    gen_dir.mkdir()
    (gen_dir / "legacy.md").write_text("# Legacy notes", encoding="utf-8")

    mirror_repo_docs(repo_root, vault_dir, subdirs=ALLOWED_DOCS_SUBDIRS)

    dest_file = vault_dir / "repo_docs" / "vault_generated" / "legacy.md"
    assert not dest_file.exists()
