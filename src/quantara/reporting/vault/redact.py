"""Secret detection and redaction scanner for Obsidian vault exports."""

from __future__ import annotations

import re

# Compiled secret patterns: (pattern_name, regex)
# Note: Placeholders like [REDACTED_PASSWORD] or ***REDACTED*** must not match.
SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "DSN_WITH_PASSWORD",
        re.compile(r"postgres(?:ql)?(?:\+\w+)?://[^\s:@/]+:[^\s@/]+@"),
    ),
    (
        "BEARER_TOKEN",
        re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}"),
    ),
    (
        "TELEGRAM_BOT_TOKEN",
        re.compile(r"\b\d{8,12}:[A-Za-z0-9_-]{30,}\b"),
    ),
    (
        "DISCORD_WEBHOOK",
        re.compile(
            r"https://(?:ptb\.|canary\.)?discord(?:app)?\.com/api/webhooks/\d+/[A-Za-z0-9_-]+"
        ),
    ),
    (
        "KEY_ASSIGNMENT",
        re.compile(
            r"(?i)\b[A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD)\b\s*[:=]\s*['\"]?[A-Za-z0-9+/=_-]{16,}"
        ),
    ),
    (
        "PRIVATE_KEY_HEADER",
        re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    ),
)

_SAFE_PLACEHOLDER_SUBSTRINGS = (
    "redacted",
    "placeholder",
    "example",
    "dummy",
    "mock",
)


def find_secrets(text: str) -> list[str]:
    """Scan text for sensitive credentials and return matched pattern names.

    NEVER returns or logs the secret text itself.
    Placeholders like '[REDACTED_PASSWORD]' are explicitly ignored.
    """
    matched_names: list[str] = []

    for name, pattern in SECRET_PATTERNS:
        matches = pattern.finditer(text)
        has_real_secret = False
        for m in matches:
            matched_str = m.group(0).lower()
            # If the matched string explicitly contains placeholder text, skip
            if any(sub in matched_str for sub in _SAFE_PLACEHOLDER_SUBSTRINGS):
                continue
            has_real_secret = True
            break

        if has_real_secret:
            matched_names.append(name)

    return matched_names
