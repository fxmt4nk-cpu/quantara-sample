"""Unit tests for Obsidian vault safety utilities (paths, redaction, and atomic writer)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from quantara.reporting.vault.paths import resolve_inside, safe_name
from quantara.reporting.vault.redact import find_secrets
from quantara.reporting.vault.writer import (
    safe_write,
    write_if_changed,
    write_if_missing,
)

# --- 1. Path Safety Tests ---


def test_resolve_inside_normal(tmp_path: Path) -> None:
    """Valid relative paths resolve within root."""
    target = resolve_inside(tmp_path, "sub", "file.md")
    assert target.is_relative_to(tmp_path.resolve())
    assert target.name == "file.md"


def test_resolve_inside_escapes_rejected(tmp_path: Path) -> None:
    """Path traversals escaping root raise ValueError."""
    with pytest.raises(ValueError, match="escapes allowed root"):
        resolve_inside(tmp_path, "..", "outside.md")

    with pytest.raises(ValueError, match="escapes allowed root"):
        resolve_inside(tmp_path, "sub", "..", "..", "outside.md")

    with pytest.raises(ValueError, match="escapes allowed root"):
        resolve_inside(tmp_path, "/etc/passwd")


def test_resolve_inside_symlinks_rejected(tmp_path: Path) -> None:
    """Symlinks are strictly rejected."""
    outside_file = tmp_path / "outside.txt"
    outside_file.write_text("external", encoding="utf-8")

    link_path = tmp_path / "symlink_test"
    try:
        os.symlink(outside_file, link_path)
    except OSError:
        pytest.skip("Symlink creation not supported in this test environment")

    with pytest.raises(ValueError, match="symlink targets are not allowed"):
        resolve_inside(tmp_path, "symlink_test")


def test_safe_name_sanitizes() -> None:
    """Odd characters, slashes, and spaces are sanitized safely."""
    assert safe_name("london/orb eurusd:v1!") == "london_orb_eurusd_v1"
    assert safe_name("..hidden_file..") == "hidden_file"
    assert safe_name("strategy #1 [prod]") == "strategy_1_prod"


def test_safe_name_empty_raises() -> None:
    """Strings that result in empty filenames raise ValueError."""
    with pytest.raises(ValueError, match="empty name"):
        safe_name("")
    with pytest.raises(ValueError, match="empty name"):
        safe_name("!@#$%^&*()")


# --- 2. Secret Redaction Tests ---


def test_find_secrets_detects_all_patterns() -> None:
    """Every defined secret category is caught accurately."""
    # DSN with password
    dsn = "postgresql://quant_user:secret_pass_1234@127.0.0.1:5432/quantara"
    assert "DSN_WITH_PASSWORD" in find_secrets(dsn)

    # Bearer token
    bearer = "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.abcdef"
    assert "BEARER_TOKEN" in find_secrets(bearer)

    # Telegram bot token
    tg = "1234567890:ABCdefGHIjklMNOpqrSTUvwxYZ_12345"
    assert "TELEGRAM_BOT_TOKEN" in find_secrets(tg)

    # Discord webhook
    webhook = "https://discord.com/api/webhooks/YOUR_WEBHOOK_ID/YOUR_WEBHOOK_TOKEN"
    assert "DISCORD_WEBHOOK" in find_secrets(webhook)

    # Key assignment
    assign = 'QUANTARA_API_KEY = "live_prod_secret_token_123456"'
    assert "KEY_ASSIGNMENT" in find_secrets(assign)

    # Private key header
    priv = "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA0"
    assert "PRIVATE_KEY_HEADER" in find_secrets(priv)


def test_find_secrets_ignores_placeholders() -> None:
    """Common redaction placeholders must NOT trigger secret detection."""
    safe_texts = [
        "PASSWORD = '[REDACTED_PASSWORD]'",
        "QUANTARA_API_KEY = '[REDACTED_KEY_VALUE]'",
        "bearer_token: '[REDACTED]'",
        "webhook_url: 'https://discord.com/api/webhooks/YOUR_WEBHOOK_ID/YOUR_WEBHOOK_TOKEN'",
        "api_key: 'example_placeholder_value_12345'",
        "secret: 'dummy_mock_secret_key_12345'",
    ]
    for text in safe_texts:
        findings = find_secrets(text)
        assert findings == [], f"Unexpected detection in placeholder: {text} -> {findings}"


# --- 3. Atomic Writer & Change Detection Tests ---


def test_write_if_changed_lifecycle(tmp_path: Path) -> None:
    """Verifies atomic write, unchanged mtime, and diff detection."""
    target = tmp_path / "note.md"
    content_v1 = "---\ntitle: Strategy 1\ngenerated_at: 2026-11-22T06:00:00Z\n---\nBody text"

    # 1. First write returns True
    assert write_if_changed(target, content_v1) is True
    assert target.is_file()
    initial_mtime = target.stat().st_mtime_ns

    # 2. Writing identical content returns False and preserves mtime
    assert write_if_changed(target, content_v1) is False
    assert target.stat().st_mtime_ns == initial_mtime

    # 3. Writing content differing ONLY in generated_at returns False
    content_v2 = "---\ntitle: Strategy 1\ngenerated_at: 2026-11-22T07:15:00Z\n---\nBody text"
    assert write_if_changed(target, content_v2) is False
    assert target.stat().st_mtime_ns == initial_mtime

    # 4. Writing changed body returns True and updates file
    content_v3 = "---\ntitle: Strategy 1\ngenerated_at: 2026-11-22T07:15:00Z\n---\nNew body text"
    assert write_if_changed(target, content_v3) is True
    assert "New body text" in target.read_text(encoding="utf-8")


def test_write_if_missing(tmp_path: Path) -> None:
    """Verifies scaffold writer writes only if file does not exist."""
    scaffold = tmp_path / "00_HOME.md"

    # First write
    assert write_if_missing(scaffold, "# Home") is True
    assert scaffold.read_text(encoding="utf-8") == "# Home"

    # Subsequent write returns False and leaves content unmodified
    assert write_if_missing(scaffold, "# Modified Home") is False
    assert scaffold.read_text(encoding="utf-8") == "# Home"


def test_atomic_write_leaves_no_temp_files(tmp_path: Path) -> None:
    """Verifies that no temporary files remain in the target directory."""
    folder = tmp_path / "generated" / "status"
    target = folder / "readiness.md"

    write_if_changed(target, "# Readiness\nAll systems operational.")

    files = list(folder.iterdir())
    assert len(files) == 1
    assert files[0].name == "readiness.md"
    assert not any(f.name.startswith(".tmp_vault_") for f in folder.iterdir())


def test_safe_write_screens_credentials(tmp_path: Path) -> None:
    """Verifies that safe_write blocks files containing sensitive patterns."""
    vault_root = tmp_path / "vault"

    # 1. Clean write succeeds
    clean_res = safe_write(vault_root, ("status", "clean.md"), "# Clean Note\nNo secrets here.")
    assert clean_res.status == "WRITTEN"
    assert clean_res.path.is_file()

    # 2. Secret-bearing write is rejected and NOT written
    dirty_content = "# Leaked Note\nAPI_KEY = 'sk-prod-supersecretkey1234567890'\n"
    dirty_res = safe_write(vault_root, ("status", "leak.md"), dirty_content)
    assert dirty_res.status == "SKIPPED"
    assert "KEY_ASSIGNMENT" in dirty_res.patterns
    assert not dirty_res.path.exists()
