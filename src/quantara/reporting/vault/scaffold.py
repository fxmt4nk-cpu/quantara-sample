"""Vault scaffold initialization: create initial notes and templates if missing."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from quantara.reporting.vault.render import (
    HOME_MD,
    README_VAULT_MD,
    TEMPLATE_DECISION_RECORD_MD,
    TEMPLATE_PROP_RULES_MD,
    TEMPLATE_STRATEGY_REVIEW_MD,
)
from quantara.reporting.vault.writer import write_if_missing

logger = logging.getLogger("quantara.reporting.vault.scaffold")

SCAFFOLD_DEFINITIONS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("00_HOME.md",), HOME_MD),
    (("README_VAULT.md",), README_VAULT_MD),
    (("templates", "decision_record.md"), TEMPLATE_DECISION_RECORD_MD),
    (("templates", "strategy_review.md"), TEMPLATE_STRATEGY_REVIEW_MD),
    (("templates", "prop_rules.md"), TEMPLATE_PROP_RULES_MD),
)


@dataclass(frozen=True)
class ScaffoldResult:
    """Summary of scaffold setup operations."""

    created_files: list[str] = field(default_factory=list)
    existing_files: list[str] = field(default_factory=list)
    founder_notes_dir_created: bool = False


def setup_vault_scaffold(vault_dir: Path) -> ScaffoldResult:
    """Initialize empty vault scaffold and templates without overwriting user edits.

    Creates initial 00_HOME.md, README_VAULT.md, and template files if missing.
    Ensures founder_notes/ directory exists.
    """
    created: list[str] = []
    existing: list[str] = []

    # 1. Ensure vault directory exists
    vault_dir.mkdir(parents=True, exist_ok=True)

    # 2. Write scaffold files if missing
    for rel_parts, content in SCAFFOLD_DEFINITIONS:
        target_path = vault_dir.joinpath(*rel_parts)
        rel_str = "/".join(rel_parts)
        if target_path.exists():
            existing.append(rel_str)
            logger.debug("Scaffold file %s already exists, preserving", rel_str)
        else:
            target_path.parent.mkdir(parents=True, exist_ok=True)
            if write_if_missing(target_path, content):
                created.append(rel_str)
                logger.info("Initialized scaffold file %s", rel_str)
            else:
                existing.append(rel_str)

    # 3. Create founder_notes folder (never overwritten or modified)
    founder_notes = vault_dir / "founder_notes"
    dir_created = False
    if not founder_notes.exists():
        founder_notes.mkdir(parents=True, exist_ok=True)
        dir_created = True
        logger.info("Created founder_notes/ directory")

    return ScaffoldResult(
        created_files=created,
        existing_files=existing,
        founder_notes_dir_created=dir_created,
    )
