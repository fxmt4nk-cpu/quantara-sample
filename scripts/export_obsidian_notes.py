#!/usr/bin/env python3
"""Quantara read-only Obsidian vault exporter CLI."""

from __future__ import annotations

import argparse
import logging
import os
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from quantara.reporting.vault.canvas import generate_pipeline_canvas
from quantara.reporting.vault.collect import (
    collect_daily_digest,
    collect_needs_founder,
    collect_readiness_gates,
    collect_strategy_records,
    collect_today_data,
    collect_weekly_data,
    make_engine,
)
from quantara.reporting.vault.docs_mirror import (
    collect_docs_to_mirror,
    mirror_repo_docs,
)
from quantara.reporting.vault.models import NeedsItem
from quantara.reporting.vault.redact import find_secrets
from quantara.reporting.vault.render import (
    render_daily_digest,
    render_needs_founder,
    render_readiness,
    render_strategy_index,
    render_strategy_note,
    render_today,
    render_weekly_report,
)
from quantara.reporting.vault.scaffold import (
    SCAFFOLD_DEFINITIONS,
    setup_vault_scaffold,
)
from quantara.reporting.vault.writer import safe_write

REPO_ROOT = Path(__file__).resolve().parent.parent

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s",
)
logger = logging.getLogger("quantara.vault_exporter")


def get_git_commit(repo_path: Path) -> str:
    """Retrieve the current Git commit hash of the repository."""
    try:
        res = subprocess.run(
            ["git", "-C", str(repo_path), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout.strip()
    except Exception:
        return "UNKNOWN"


def run_scan_only(vault_dir: Path) -> int:
    """Scan vault files for accidental secrets and report findings."""
    logger.info("Scanning vault directory for credentials: %s", vault_dir)
    findings = 0
    scanned_files = 0

    if not vault_dir.exists():
        logger.info("Vault directory %s does not exist; scan clean (0 files).", vault_dir)
        return 0

    for f in sorted(vault_dir.rglob("*.md")):
        if not f.is_file():
            continue
        scanned_files += 1
        try:
            content = f.read_text(encoding="utf-8")
        except Exception as e:
            logger.warning("Failed to read %s: %s", f, e)
            continue

        secrets = find_secrets(content)
        if secrets:
            findings += 1
            logger.error(
                "[FINDING] Secret pattern in %s: %s", f.relative_to(vault_dir), ", ".join(secrets)
            )

    if findings > 0:
        logger.error(
            "Vault scan FAILED: %d secret findings across %d files.", findings, scanned_files
        )
        return 1

    logger.info("Vault scan CLEAN: 0 secret findings across %d files.", scanned_files)
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="Quantara read-only Obsidian vault exporter",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        default=True,
        help="Run one export pass and exit (default: True)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Collect, render, and check redaction, but write 0 files to disk",
    )
    parser.add_argument(
        "--vault-dir",
        type=str,
        default=None,
        help="Vault destination directory (overrides QUANTARA_VAULT_DIR)",
    )
    parser.add_argument(
        "--only",
        choices=["strategies", "digests", "readiness", "docs", "scaffold", "all"],
        default="all",
        help="Target section to export (default: all)",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=7,
        help="Number of days for daily digests (default: 7)",
    )
    parser.add_argument(
        "--scan-only",
        action="store_true",
        help="Scan existing vault files for credentials and exit (0=clean, 1=found)",
    )
    parser.add_argument(
        "--db-url",
        type=str,
        default=None,
        help="Database URL (overrides QUANTARA_DATABASE_URL_READONLY/QUANTARA_DATABASE_URL)",
    )
    parser.add_argument(
        "--env-file",
        type=str,
        default=None,
        help="Path to environment file to load variables from",
    )
    return parser


def main() -> int:
    """Main CLI execution flow."""
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))

    parser = build_parser()
    args = parser.parse_args()

    if args.env_file:
        try:
            import dotenv

            dotenv.load_dotenv(Path(args.env_file).expanduser(), override=False)
        except ImportError:
            pass

    # 1. Resolve Vault Directory
    vault_str = args.vault_dir or os.environ.get("QUANTARA_VAULT_DIR")
    if not vault_str:
        logger.error(
            "Missing vault directory: specify --vault-dir or configure QUANTARA_VAULT_DIR environment variable."
        )
        return 2

    vault_dir = Path(vault_str).expanduser().resolve()

    # 2. Safety Boundary Check
    if vault_dir == REPO_ROOT or vault_dir.is_relative_to(REPO_ROOT):
        logger.error(
            "Safety violation: Vault directory %s is inside repo root %s. Destination must be outside repo.",
            vault_dir,
            REPO_ROOT,
        )
        return 2

    # 3. Handle Scan-Only Mode
    if args.scan_only:
        return run_scan_only(vault_dir)

    # 4. Resolve Database URL for sections needing DB
    needs_db = args.only in ("all", "strategies", "digests", "readiness")
    db_url = (
        args.db_url
        or os.environ.get("QUANTARA_DATABASE_URL_READONLY")
        or os.environ.get("QUANTARA_DATABASE_URL")
    )
    if needs_db and not db_url:
        logger.error(
            "Missing database URL: neither QUANTARA_DATABASE_URL_READONLY nor QUANTARA_DATABASE_URL is set."
        )
        return 2

    start_time = time.monotonic()
    now = datetime.now(UTC)
    iso_now = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    files_written = 0
    files_unchanged = 0
    files_skipped_secrets = 0
    accumulated_needs: list[NeedsItem] = []

    def handle_write(rel_parts: tuple[str, ...], content: str) -> None:
        nonlocal files_written, files_unchanged, files_skipped_secrets
        rel_str = "/".join(rel_parts)
        if args.dry_run:
            secs = find_secrets(content)
            if secs:
                files_skipped_secrets += 1
                logger.warning(
                    "[DRY RUN] Would SKIP %s (secrets detected: %s)", rel_str, ", ".join(secs)
                )
            else:
                files_written += 1
                logger.info(
                    "[DRY RUN] Would write %s (%d bytes)", rel_str, len(content.encode("utf-8"))
                )
            return

        res = safe_write(vault_dir, rel_parts, content)
        if res.status == "WRITTEN":
            files_written += 1
            logger.info("Wrote %s", rel_str)
        elif res.status == "UNCHANGED":
            files_unchanged += 1
            logger.debug("Unchanged %s", rel_str)
        elif res.status == "SKIPPED":
            files_skipped_secrets += 1
            logger.warning("Skipped %s due to secrets: %s", rel_str, ", ".join(res.patterns))

    # --- SECTION A: Scaffold & Templates ---
    if args.only in ("all", "scaffold"):
        logger.info("Exporting vault scaffold and templates...")
        if args.dry_run:
            for parts, _ in SCAFFOLD_DEFINITIONS:
                target_path = vault_dir.joinpath(*parts)
                if not target_path.exists():
                    files_written += 1
                    logger.info("[DRY RUN] Would write scaffold %s", "/".join(parts))
                else:
                    files_unchanged += 1
        else:
            scaffold_res = setup_vault_scaffold(vault_dir)
            files_written += len(scaffold_res.created_files)
            files_unchanged += len(scaffold_res.existing_files)

    # --- SECTION B: Docs Mirror ---
    if args.only in ("all", "docs"):
        logger.info("Mirroring repository markdown docs...")
        if args.dry_run:
            candidates = collect_docs_to_mirror(REPO_ROOT)
            for c in candidates:
                rel = c.relative_to(REPO_ROOT)
                content = c.read_text(encoding="utf-8")
                secs = find_secrets(content)
                if secs:
                    files_skipped_secrets += 1
                    logger.warning(
                        "[DRY RUN] Would SKIP doc %s (secrets: %s)", rel, ", ".join(secs)
                    )
                else:
                    files_written += 1
                    logger.info("[DRY RUN] Would mirror doc %s", rel)
        else:
            docs_result = mirror_repo_docs(REPO_ROOT, vault_dir, now=now)
            files_written += docs_result.written_count
            files_unchanged += docs_result.unchanged_count
            files_skipped_secrets += len(docs_result.skipped_secrets)
            accumulated_needs.extend(docs_result.needs_items)

    # --- SECTION C: Strategies ---
    engine = make_engine(db_url) if needs_db and db_url else None
    if args.only in ("all", "strategies") and engine:
        logger.info("Collecting and rendering strategies...")
        strategies = collect_strategy_records(engine)
        for strat in strategies:
            strat_note = render_strategy_note(strat, generated_at=now)
            handle_write(("generated", "strategies", f"{strat.strategy_id}.md"), strat_note)

        idx_note = render_strategy_index(strategies, generated_at=now)
        handle_write(("generated", "strategies", "00_INDEX.md"), idx_note)

        canvas_json = generate_pipeline_canvas(soak_count=len(strategies), live_count=0)
        handle_write(("generated", "pipeline.canvas"), canvas_json)

    # --- SECTION D: Digests & Today ---
    if args.only in ("all", "digests") and engine:
        logger.info("Collecting and rendering daily digests and today summary...")
        today_data = collect_today_data(engine)
        today_note = render_today(today_data, generated_at=now)
        handle_write(("generated", "daily", "TODAY.md"), today_note)

        for d in range(args.days):
            target_date = (now - timedelta(days=d)).date()
            digest_data = collect_daily_digest(engine, target_date)
            digest_note = render_daily_digest(digest_data, generated_at=now)
            handle_write(
                ("generated", "daily", f"{target_date.strftime('%Y-%m-%d')}.md"), digest_note
            )

        weekly_data = collect_weekly_data(db_url)
        week_label = weekly_data.get("week_label", now.strftime("%Y-W%W"))
        weekly_note = render_weekly_report(weekly_data, generated_at=now)
        handle_write(("generated", "weekly", f"{week_label}.md"), weekly_note)

    # --- SECTION E: Readiness & Needs Founder ---
    if args.only in ("all", "readiness"):
        logger.info("Collecting and rendering readiness gates and needs founder items...")
        gates = collect_readiness_gates(db_url)
        readiness_note = render_readiness(gates, generated_at=now)
        handle_write(("generated", "status", "READINESS.md"), readiness_note)

        needs_founder_items = collect_needs_founder(db_url=db_url, gates=gates)
        combined_needs = list(needs_founder_items) + accumulated_needs
        needs_note = render_needs_founder(combined_needs, generated_at=now)
        handle_write(("generated", "status", "NEEDS_FOUNDER.md"), needs_note)

    duration = time.monotonic() - start_time
    git_commit = get_git_commit(REPO_ROOT)

    # --- SECTION F: Status Note (EXPORT_RUN.md) ---
    if not args.dry_run:
        export_run_content = f"""---
generated_at: {iso_now}
type: export_status
read_only: true
---

# Vault Export Run Status

- **Last Success**: `{iso_now}`
- **Duration**: `{duration:.2f}s`
- **Files Written**: `{files_written}`
- **Files Unchanged**: `{files_unchanged}`
- **Files Skipped (Secrets)**: `{files_skipped_secrets}`
- **Git Commit**: `{git_commit}`
- **Vault Directory**: `{vault_dir}`
"""
        res_status = safe_write(
            vault_dir, ("generated", "status", "EXPORT_RUN.md"), export_run_content
        )
        if res_status.status == "WRITTEN":
            files_written += 1
        elif res_status.status == "UNCHANGED":
            files_unchanged += 1

    logger.info(
        "Export finished in %.2fs: %d written, %d unchanged, %d skipped secrets",
        duration,
        files_written,
        files_unchanged,
        files_skipped_secrets,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
