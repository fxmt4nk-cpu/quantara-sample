"""Atomic, idempotent filesystem writer with secret screening."""

from __future__ import annotations

import contextlib
import logging
import os
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from quantara.reporting.vault.paths import resolve_inside
from quantara.reporting.vault.redact import find_secrets

logger = logging.getLogger("quantara.reporting.vault.writer")


@dataclass(frozen=True)
class WriteResult:
    """Outcome of an attempted safe file write."""

    status: str  # "WRITTEN", "UNCHANGED", "SKIPPED"
    path: Path
    patterns: tuple[str, ...] = ()


VOLATILE_PREFIXES: tuple[str, ...] = (
    "generated_at:",
    "mirrored_at:",
    "**Generated**:",
    "**Last Sync**:",
    "**Audit Timestamp**:",
    "**Report Period Ending**:",
)


def _strip_volatile_frontmatter_lines(text: str) -> str:
    """Strip volatile timestamp lines (frontmatter and body headers) for equality comparison."""
    lines = [line for line in text.splitlines() if not line.strip().startswith(VOLATILE_PREFIXES)]
    return "\n".join(lines).strip()


_strip_generated_at_lines = _strip_volatile_frontmatter_lines


def write_if_changed(path: Path, content: str) -> bool:
    """Write content atomically only if it differs from current content (ignoring volatile frontmatter).

    Returns True if file was created or modified; False if unchanged.
    """
    path_obj = path.resolve()
    if path_obj.is_file():
        try:
            existing = path_obj.read_text(encoding="utf-8")
            if _strip_volatile_frontmatter_lines(existing) == _strip_volatile_frontmatter_lines(
                content
            ):
                return False
        except Exception as e:
            logger.warning("Failed to read existing file %s for diff: %s", path_obj, e)

    path_obj.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path_obj.parent),
            delete=False,
            prefix=".tmp_vault_",
        ) as tmp:
            tmp_path = Path(tmp.name)
            tmp.write(content)
            tmp.flush()
            os.fsync(tmp.fileno())

        os.replace(str(tmp_path), str(path_obj))
        tmp_path = None
        return True
    finally:
        if tmp_path is not None and tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()


def write_if_missing(path: Path, content: str) -> bool:
    """Write content atomically only if destination file does not exist (for scaffold files).

    Returns True if written, False if file already exists.
    """
    path_obj = path.resolve()
    if path_obj.exists():
        return False
    return write_if_changed(path_obj, content)


def safe_write(
    root: Path,
    rel_parts: Sequence[str] | tuple[str, ...],
    content: str,
) -> WriteResult:
    """Screen content for credentials, resolve within root, and write atomically.

    Fails closed if any secret pattern is detected: writes nothing and logs the incident.
    """
    target = resolve_inside(root, *rel_parts)
    secret_patterns = find_secrets(content)

    if secret_patterns:
        rel_str = "/".join(rel_parts)
        pattern_str = ", ".join(secret_patterns)
        logger.warning("redaction: skipped %s (%s)", rel_str, pattern_str)
        return WriteResult(
            status="SKIPPED",
            path=target,
            patterns=tuple(secret_patterns),
        )

    changed = write_if_changed(target, content)
    return WriteResult(
        status="WRITTEN" if changed else "UNCHANGED",
        path=target,
        patterns=(),
    )
