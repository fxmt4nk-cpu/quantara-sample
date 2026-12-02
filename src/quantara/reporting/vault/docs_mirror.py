"""Docs mirror: safe, read-only Markdown documentation mirroring into Obsidian vault."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from quantara.reporting.vault.models import NeedsItem
from quantara.reporting.vault.redact import find_secrets
from quantara.reporting.vault.writer import safe_write

logger = logging.getLogger("quantara.reporting.vault.docs_mirror")

MAX_DOC_SIZE_BYTES: int = 2 * 1024 * 1024  # 2 MB limit

ALLOWED_DOCS_SUBDIRS: tuple[str, ...] = (
    "adr",
    "runbooks",
    "benchmarks",
    "audits",
    "architecture",
    "factory",
)

EXCLUDED_SUBDIRS: tuple[str, ...] = ("vault_generated",)


@dataclass(frozen=True)
class DocsMirrorResult:
    """Summary of documentation mirroring execution."""

    total_scanned: int
    written_count: int
    unchanged_count: int
    skipped_oversized: list[str] = field(default_factory=list)
    skipped_secrets: list[str] = field(default_factory=list)
    skipped_symlinks: list[str] = field(default_factory=list)
    needs_items: list[NeedsItem] = field(default_factory=list)


def _is_or_contains_symlink(path: Path, root: Path) -> bool:
    """Check if path itself or any of its ancestors up to root is a symlink."""
    curr = path
    while True:
        if curr.is_symlink():
            return True
        if curr == root or curr == curr.parent:
            break
        curr = curr.parent
    return False


def collect_docs_to_mirror(
    repo_root: Path,
    subdirs: Sequence[str] = ALLOWED_DOCS_SUBDIRS,
) -> list[Path]:
    """Find all candidate markdown documentation files to mirror.

    Scans top-level docs/*.md and allowed docs/<subdir>/*.md.
    Excludes docs/vault_generated/ and symlinks.
    """
    docs_dir = repo_root / "docs"
    if not docs_dir.is_dir():
        logger.warning("Docs directory not found at %s", docs_dir)
        return []

    candidates: list[Path] = []

    # 1. Top-level docs/*.md
    for f in sorted(docs_dir.glob("*.md")):
        if f.is_file():
            candidates.append(f)

    # 2. Subdirectories in allowed list
    for sub in subdirs:
        sub_dir = docs_dir / sub
        if not sub_dir.is_dir():
            continue
        for f in sorted(sub_dir.glob("*.md")):
            if f.is_file():
                candidates.append(f)

    return candidates


def mirror_repo_docs(
    repo_root: Path,
    vault_dir: Path,
    now: datetime | None = None,
    subdirs: Sequence[str] = ALLOWED_DOCS_SUBDIRS,
) -> DocsMirrorResult:
    """Mirror repo markdown documentation into <vault>/repo_docs/.

    Prepend frontmatter with source link, timestamp, and read_only tag.
    Screen for secrets and size limit (> 2MB).
    Skip any files containing secrets and record in needs_items.
    """
    now_utc = now if now is not None else datetime.now(UTC)
    iso_now = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    docs_dir = repo_root / "docs"
    candidates = collect_docs_to_mirror(repo_root, subdirs=subdirs)

    total_scanned = 0
    written_count = 0
    unchanged_count = 0
    skipped_oversized: list[str] = []
    skipped_secrets: list[str] = []
    skipped_symlinks: list[str] = []
    needs_items: list[NeedsItem] = []

    for file_path in candidates:
        total_scanned += 1
        rel_to_repo = file_path.relative_to(repo_root)
        rel_to_docs = file_path.relative_to(docs_dir)

        # 1. Symlink guard
        if _is_or_contains_symlink(file_path, repo_root):
            logger.warning("Ignoring symlink in docs: %s", rel_to_repo)
            skipped_symlinks.append(str(rel_to_repo))
            continue

        # 2. Size limit guard (> 2MB)
        try:
            stat = file_path.stat()
            if stat.st_size > MAX_DOC_SIZE_BYTES:
                logger.warning(
                    "Doc %s exceeds 2MB limit (%d bytes), skipping mirror",
                    rel_to_repo,
                    stat.st_size,
                )
                skipped_oversized.append(str(rel_to_repo))
                needs_items.append(
                    NeedsItem(
                        title=f"Oversized Documentation: {rel_to_repo}",
                        detail=f"Documentation file size ({stat.st_size} bytes) exceeds 2MB limit. Reduce doc size or split before mirror.",
                        source="docs_mirror.file_size_check",
                    )
                )
                continue
        except OSError as e:
            logger.warning("Failed to stat doc %s: %s", rel_to_repo, e)
            continue

        # 3. Read content
        try:
            raw_content = file_path.read_text(encoding="utf-8")
        except Exception as e:
            logger.warning("Failed to read doc %s: %s", rel_to_repo, e)
            continue

        # 4. Secret screening
        secrets = find_secrets(raw_content)
        if secrets:
            pattern_str = ", ".join(secrets)
            logger.warning(
                "Doc %s contains secrets (%s), skipping mirror",
                rel_to_repo,
                pattern_str,
            )
            skipped_secrets.append(str(rel_to_repo))
            needs_items.append(
                NeedsItem(
                    title=f"Doc Secret Quarantine: {rel_to_repo}",
                    detail=f"Documentation file contains secret pattern ({pattern_str}). Clean secrets from {rel_to_repo} before mirroring.",
                    source="docs_mirror.find_secrets",
                )
            )
            continue

        # 5. Build frontmatter and content
        frontmatter = (
            f"---\nmirrored_from: {rel_to_repo.as_posix()}\n"
            f"mirrored_at: {iso_now}\n"
            "read_only: true\n---\n\n"
        )
        content_with_header = frontmatter + raw_content

        # 6. Safe write into <vault>/repo_docs/...
        rel_parts = ("repo_docs", *rel_to_docs.parts)
        write_res = safe_write(vault_dir, rel_parts, content_with_header)

        if write_res.status == "WRITTEN":
            written_count += 1
        elif write_res.status == "UNCHANGED":
            unchanged_count += 1
        elif write_res.status == "SKIPPED":
            # safe_write also caught a secret pattern
            skipped_secrets.append(str(rel_to_repo))
            needs_items.append(
                NeedsItem(
                    title=f"Doc Secret Quarantine: {rel_to_repo}",
                    detail=f"Documentation file caught by safe_write ({', '.join(write_res.patterns)}). Clean secrets from {rel_to_repo} before mirroring.",
                    source="docs_mirror.safe_write",
                )
            )

    return DocsMirrorResult(
        total_scanned=total_scanned,
        written_count=written_count,
        unchanged_count=unchanged_count,
        skipped_oversized=skipped_oversized,
        skipped_secrets=skipped_secrets,
        skipped_symlinks=skipped_symlinks,
        needs_items=needs_items,
    )
