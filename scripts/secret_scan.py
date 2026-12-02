#!/usr/bin/env python3
"""Automated Repository & Git History Secret Scanner.

Scans git tracked files, working tree, and commit history for sensitive credentials,
API keys, and high-entropy secrets.

Strict Security Invariant:
NEVER outputs matched secret values. Only outputs file, line, commit, and rule name.
"""

from __future__ import annotations

import math
import re
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

# Whitelisted test mocks and constants that are safe
SAFE_ALLOWLIST = {
    "test_commit_hash_mock_40chars",
    "research-secret-signing-key-test-32b!",
    "judge-secret-kms-enclave-key-test-32b!",
    "founder-offline-scope-signing-key-test-32b!",
    "quantara_sec_obs_token_2026",
    "quantara_chatgpt_sec_2026_tok",
    "quantara_claude_sec_2026_tok",
    "quantara_gemini_sec_2026_tok",
    "CHANGE_ME_DB_PASSWORD",
    "default_judge_enclave_key_rotate_in_prod",
}


class SecretFinding(NamedTuple):
    source: str
    location: str
    rule: str
    severity: str


def shannon_entropy(data: str) -> float:
    """Calculate Shannon entropy of a string."""
    if not data:
        return 0.0
    entropy = 0.0
    length = len(data)
    for count in [data.count(c) for c in set(data)]:
        p = count / length
        entropy -= p * math.log2(p)
    return entropy


# Regex patterns for credential detection
SECRET_ASSIGNMENT_PATTERN = re.compile(
    r'(?i)(QUANTARA_[A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD)|'
    r'FOUNDER_SCOPE_SECRET|PRIVATE_KEY|API_KEY)\s*[:=]\s*["\']([^"\'\s]{8,})["\']'
)

HIGH_ENTROPY_PATTERN = re.compile(
    r'["\']([A-Za-z0-9+/=_-]{32,})["\']'
)


def scan_text(text: str, source_label: str) -> list[SecretFinding]:
    """Scan text content for secrets without revealing secret values."""
    findings: list[SecretFinding] = []
    lines = text.splitlines()

    for idx, line in enumerate(lines, 1):
        # Ignore comments or markdown headings
        stripped = line.strip()
        if stripped.startswith("#") and not stripped.startswith("#!"):
            continue

        # Check explicit assignments
        for match in SECRET_ASSIGNMENT_PATTERN.finditer(line):
            var_name = match.group(1)
            val = match.group(2)
            if (
                val in SAFE_ALLOWLIST
                or "test" in val.lower()
                or "mock" in val.lower()
                or "dummy" in val.lower()
                or "example" in val.lower()
                or "[redacted" in val.lower()
            ):
                continue
            findings.append(
                SecretFinding(
                    source=source_label,
                    location=f"Line {idx} ({var_name})",
                    rule="SUSPICIOUS_KEY_ASSIGNMENT",
                    severity="CRITICAL",
                )
            )

        # Check for high-entropy tokens
        for match in HIGH_ENTROPY_PATTERN.finditer(line):
            token = match.group(1)
            if token in SAFE_ALLOWLIST or token.startswith("test_") or "sha256" in line.lower():
                continue
            entropy = shannon_entropy(token)
            if entropy >= 4.5 and len(token) >= 32:
                # Check if it looks like git commit hash or test string
                if len(token) == 40 and all(c in "0123456789abcdef" for c in token.lower()):
                    continue  # Git commit hash
                if any(x in token.lower() for x in ("mock", "fixture", "example", "dummy")):
                    continue
                findings.append(
                    SecretFinding(
                        source=source_label,
                        location=f"Line {idx}",
                        rule="HIGH_ENTROPY_STRING",
                        severity="WARNING",
                    )
                )

    return findings


def scan_working_tree(repo_root: Path) -> list[SecretFinding]:
    """Scan tracked repository files."""
    findings: list[SecretFinding] = []
    try:
        tracked_files = subprocess.check_output(
            ["git", "ls-files"], cwd=repo_root, text=True
        ).splitlines()
    except subprocess.CalledProcessError:
        return findings

    for rel_path in tracked_files:
        if "test_secret_hygiene.py" in rel_path or "test_vault_safety.py" in rel_path:
            continue
        full_path = repo_root / rel_path
        if not full_path.is_file():
            continue
        if full_path.suffix in (".parquet", ".png", ".jpg", ".pyc", ".gz"):
            continue
        try:
            content = full_path.read_text(encoding="utf-8", errors="replace")
            findings.extend(scan_text(content, rel_path))
        except Exception:
            pass
    return findings


def scan_git_history(repo_root: Path, max_commits: int = 100) -> list[SecretFinding]:
    """Scan recent git history commits."""
    findings: list[SecretFinding] = []
    try:
        log_patches = subprocess.check_output(
            ["git", "log", "-p", f"-n{max_commits}"], cwd=repo_root, text=True, errors="replace"
        )
    except subprocess.CalledProcessError:
        return findings

    current_commit = "unknown"
    current_file = ""
    patch_lines = []
    for line in log_patches.splitlines():
        if line.startswith("commit "):
            if patch_lines:
                findings.extend(scan_text("\n".join(patch_lines), f"Commit {current_commit[:8]}"))
                patch_lines = []
            current_commit = line.split()[1]
        elif line.startswith("diff --git a/"):
            parts = line.split()
            current_file = parts[2][2:] if len(parts) > 2 else ""
        elif (
            line.startswith("+")
            and not line.startswith("+++")
            and "test_secret_hygiene.py" not in current_file
            and "test_vault_safety.py" not in current_file
        ):
            patch_lines.append(line[1:])

    if patch_lines:
        findings.extend(scan_text("\n".join(patch_lines), f"Commit {current_commit[:8]}"))

    return findings


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent
    print("==================================================================")
    print("🔒 Quantara Automated Secret Hygiene & Key Leakage Scanner")
    print(f"Repository Root: {repo_root}")
    print("==================================================================")

    findings: list[SecretFinding] = []
    findings.extend(scan_working_tree(repo_root))
    findings.extend(scan_git_history(repo_root, max_commits=100))

    critical = [f for f in findings if f.severity == "CRITICAL"]
    warnings = [f for f in findings if f.severity == "WARNING"]

    print(f"\nScan Complete: {len(findings)} total findings ({len(critical)} Critical, {len(warnings)} Warnings)")

    if critical:
        print("\n❌ CRITICAL SECRET FINDINGS (Matched secret values are REDACTED):")
        for f in critical:
            print(f"  - [{f.severity}] {f.source} at {f.location}: Rule {f.rule}")
        print("\nAction Required: Move secrets outside repository to ~/.config/quantara/research.env and rotate keys.")
        return 1
    elif warnings:
        print("\n⚠️ WARNING FINDINGS (Review for potential false positives):")
        for f in warnings[:10]:
            print(f"  - [{f.severity}] {f.source} at {f.location}: Rule {f.rule}")
        print("Working tree is free of critical hardcoded secrets.")
        return 0
    else:
        print("\n✅ Zero secret leaks detected in tracked files and recent git history.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
