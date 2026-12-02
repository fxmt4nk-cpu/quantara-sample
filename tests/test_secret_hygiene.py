"""Tests for Step 1 Secret Hygiene and Key Redaction."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from scripts.secret_scan import scan_text, shannon_entropy


def test_shannon_entropy_calculation():
    """Verify entropy calculations distinguish low-entropy from cryptographic tokens."""
    low = "aaaa1111bbbb2222"
    high = "LKwmAHkstjN7yYeQivfLyin8cBWG2h+7TjhIZ6yWXww"  # base64 random
    assert shannon_entropy(low) < 3.0
    assert shannon_entropy(high) > 4.5


def test_secret_scanner_catches_assignments():
    """Verify scanner catches credential assignments without printing them."""
    dirty_text = (
        'QUANTARA_RESEARCH_SIGNING_KEY = "high_entropy_secret_assignment_12345678"\n'
        'API_KEY = "some_production_token_secret_12345"\n'
    )
    findings = scan_text(dirty_text, "memory_buffer")
    assert len(findings) >= 2
    for f in findings:
        assert f.severity == "CRITICAL"
        assert f.rule == "SUSPICIOUS_KEY_ASSIGNMENT"
        # Verify secret itself is not stored in finding representation
        assert "high_entropy_secret" not in f.location
        assert "some_production_token" not in f.location


def test_secret_scanner_allows_test_mocks():
    """Verify scanner does not flag test mocks and example fixtures."""
    clean_text = (
        'QUANTARA_RESEARCH_SIGNING_KEY = "test_signing_key_mock"\n'
        'RESEARCH_KEY = "research-secret-signing-key-test-32b!"\n'
        'GIT_COMMIT = "test_commit_hash_mock_40chars"\n'
    )
    findings = scan_text(clean_text, "memory_buffer")
    critical = [f for f in findings if f.severity == "CRITICAL"]
    assert len(critical) == 0


def test_no_keys_in_git_working_tree():
    """Run secret_scan.py as subprocess and assert exit code 0."""
    repo_root = Path(__file__).resolve().parent.parent
    cmd = [
        str(repo_root / ".venv-host/bin/python3"),
        str(repo_root / "scripts/secret_scan.py"),
    ]
    res = subprocess.run(cmd, cwd=repo_root, capture_output=True, text=True)
    assert res.returncode == 0, f"Secret scan failed:\n{res.stdout}\n{res.stderr}"
    assert "Zero secret leaks detected" in res.stdout or "Working tree is free" in res.stdout
