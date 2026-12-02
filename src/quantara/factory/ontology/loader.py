"""Loader and parser for ICT ontology concept markdown files and JSON catalogs."""

from __future__ import annotations

import glob
import json
import logging
import re
from pathlib import Path

from quantara.factory.ontology.models import ConceptSchema

logger = logging.getLogger("quantara.factory.ontology.loader")

__all__ = [
    "parse_concept_markdown",
    "load_concepts_from_dir",
    "load_concepts_from_json",
    "compile_ontology_catalog",
]


def parse_concept_markdown(
    file_path: Path | str, source_root: Path | str | None = None
) -> ConceptSchema:
    """Parse an ICT concept markdown file into a ConceptSchema."""
    path = Path(file_path)
    content = path.read_text(encoding="utf-8")

    title_m = re.search(r"^#\s+(.+)$", content, re.M)
    title = title_m.group(1).strip() if title_m else path.stem

    cat_m = re.search(r"\*\*Category:\*\*\s*(.+)$", content, re.M)
    cat = cat_m.group(1).strip() if cat_m else path.parent.name

    aliases_m = re.search(r"\*\*Aliases:\*\*\s*(.+)$", content, re.M)
    aliases = [a.strip() for a in aliases_m.group(1).split(",") if a.strip()] if aliases_m else []

    conf_m = re.search(r"\*\*ICT Confidence:\*\*\s*(.+)$", content, re.M)
    conf = conf_m.group(1).strip().lower() if conf_m else "medium"

    yr_in_m = re.search(r"\*\*Year Introduced:\*\*\s*(\d+)", content, re.M)
    yr_in = int(yr_in_m.group(1)) if yr_in_m else None

    yr_ref_m = re.search(r"\*\*Year Refined:\*\*\s*(\d+)", content, re.M)
    yr_ref = int(yr_ref_m.group(1)) if yr_ref_m else None

    src_m = re.search(r"\*\*Source IDs:\*\*\s*(.+)$", content, re.M)
    src_ids = [s.strip() for s in src_m.group(1).split(",") if s.strip()] if src_m else []

    tags_m = re.search(r"\*\*Tags:\*\*\s*(.+)$", content, re.M)
    tags = [t.strip() for t in tags_m.group(1).split(",") if t.strip()] if tags_m else []

    warn_m = re.search(r"⚠\s*\*\*(.+?)\*\*\s*(.*?)(?=\n\n|\Z)", content, re.DOTALL)
    warning = (warn_m.group(1).strip() + ": " + warn_m.group(2).strip()) if warn_m else None

    def_m = re.search(r"## Definition\s*\n\n(.*?)(?=\n## |\Z)", content, re.DOTALL)
    definition = def_m.group(1).strip() if def_m else ""

    crit_m = re.search(r"## Formal Criteria\s*\n\n(.*?)(?=\n## |\Z)", content, re.DOTALL)
    criteria_text = crit_m.group(1).strip() if crit_m else ""
    criteria_items: list[str] = []
    if criteria_text:
        items = re.findall(r"^[*-]\s+(.+?)(?=(?:\n[*-]\s+|\Z))", criteria_text, re.M | re.DOTALL)
        criteria_items = [" ".join(it.split()) for it in items] if items else [criteria_text]

    root = Path(source_root) if source_root else path.parent
    try:
        rel_p = str(path.relative_to(root))
    except ValueError:
        rel_p = path.name

    return ConceptSchema(
        id=path.stem,
        title=title,
        category=cat,
        aliases=tuple(aliases),
        confidence=conf,
        year_introduced=yr_in,
        year_refined=yr_ref,
        source_ids=tuple(src_ids),
        tags=tuple(tags),
        definition=definition,
        formal_criteria=tuple(criteria_items),
        unverifiable_warning=warning,
        relative_path=rel_p,
    )


def load_concepts_from_dir(concepts_dir: Path | str) -> list[ConceptSchema]:
    """Parse all concept markdown files recursively in a directory."""
    root = Path(concepts_dir)
    files = sorted(glob.glob(str(root / "**/*.md"), recursive=True))
    schemas: list[ConceptSchema] = []
    for f in files:
        path = Path(f)
        if path.name == "README.md":
            continue
        try:
            schema = parse_concept_markdown(path, source_root=root)
            schemas.append(schema)
        except Exception as exc:
            logger.warning("Failed parsing concept %s: %s", path, exc)
    return schemas


def load_concepts_from_json(json_path: Path | str) -> list[ConceptSchema]:
    """Load precompiled concept schemas from JSON file."""
    path = Path(json_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    return [ConceptSchema.from_dict(item) for item in data]


def compile_ontology_catalog(
    source_dir: Path | str, output_path: Path | str
) -> list[ConceptSchema]:
    """Compile concept markdowns into a single JSON catalog on disk."""
    schemas = load_concepts_from_dir(source_dir)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    serializable = [s.to_dict() for s in schemas]
    out.write_text(json.dumps(serializable, indent=2, ensure_ascii=False), encoding="utf-8")
    logger.info("Compiled %d concept schemas into %s", len(schemas), out)
    return schemas
