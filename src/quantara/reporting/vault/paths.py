"""Safe path sanitization and boundary resolution for the Obsidian vault."""

from __future__ import annotations

import re
from pathlib import Path

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def safe_name(raw: str, max_len: int = 100) -> str:
    """Sanitize a raw string into a safe filesystem/note name."""
    cleaned = _SAFE.sub("_", raw).strip("._")[:max_len]
    if not cleaned:
        raise ValueError("empty name after sanitization")
    return cleaned


def resolve_inside(root: Path, *parts: str) -> Path:
    """Safely resolve path parts strictly inside root without escaping or symlinks."""
    root_r = root.resolve()
    raw_target = root_r.joinpath(*parts)
    if raw_target.is_symlink():
        raise ValueError("symlink targets are not allowed")

    # Check each intermediate path component for symlinks
    curr = raw_target
    while curr != root_r and curr.parent != curr:
        if curr.is_symlink():
            raise ValueError("symlink targets are not allowed")
        curr = curr.parent

    target = raw_target.resolve()
    if not target.is_relative_to(root_r):
        raise ValueError("path escapes allowed root")
    if target.is_symlink():
        raise ValueError("symlink targets are not allowed")
    return target
