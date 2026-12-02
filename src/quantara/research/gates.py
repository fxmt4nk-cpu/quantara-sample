"""Fail-closed manifest gate and journal-ready quarantine payloads (R3, R4).

Persistence stays in the repository layer (table ADR first): everything here is
a pure validator / payload builder, so the gate can be reviewed without a
database and the journal write can never happen twice for the same event.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

from quantara.replay import REPLAYABLE_STATUSES, QuarantineEvidence

__all__ = ["ManifestNotVerifiedError", "quarantine_record", "require_verified"]


class ManifestNotVerifiedError(RuntimeError):
    """Raised when a manifest is not an allowed replay source (fail-closed)."""


def require_verified(manifest_status: str) -> None:
    """Allow only ``verified`` / ``available`` manifests; everything else raises.

    Superseded, quarantined or staged manifests fail closed even when the caller
    passes no opt-in flag - opting in happens through
    :func:`quarantine_record`'s ``supersedes_manifest_id``, never by loosening
    this gate.
    """
    if manifest_status not in REPLAYABLE_STATUSES:
        allowed = ", ".join(sorted(REPLAYABLE_STATUSES))
        raise ManifestNotVerifiedError(
            f"manifest status {manifest_status!r} is not replayable (allowed: {allowed})"
        )


def quarantine_record(
    evidence: QuarantineEvidence,
    run_id: str,
    *,
    event_time: datetime,
    supersedes_manifest_id: str | None = None,
) -> dict[str, Any]:
    """Build the append-only ``journal.records`` payload for one quarantine event.

    The ``idempotency_key`` is derived from the run, the shard and the evidence,
    so a retried write of the same event collapses onto the existing row.
    Supersession links are opt-in only and are ``None`` unless asked for.
    """
    if not isinstance(evidence, QuarantineEvidence):
        raise ValueError("evidence must be a QuarantineEvidence")
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError("run_id cannot be empty")
    if not isinstance(evidence.shard_key, str) or not evidence.shard_key.strip():
        raise ValueError("shard_key cannot be empty")
    if event_time.tzinfo is None or event_time.utcoffset() is None:
        raise ValueError("event_time must be timezone-aware")
    if supersedes_manifest_id is not None and not supersedes_manifest_id.strip():
        raise ValueError("supersedes_manifest_id cannot be blank")

    if (
        evidence.reason in ("version_mismatch", "schema_mismatch")
        or evidence.expected_version is not None
        or evidence.actual_version is not None
    ):
        mismatch_kind = "version"
    else:
        mismatch_kind = "hash"
    # Structurally encoded (JSON array), NOT delimiter-joined: field borders
    # stay recoverable even when a field itself contains a separator, so two
    # genuinely different events can never collapse onto one journal row
    # (ARES P4-3 Issue 1).
    identity = json.dumps(
        [
            "quarantine",
            run_id.strip(),
            evidence.shard_key,
            evidence.expected_hash,
            evidence.actual_hash or "",
            evidence.expected_version or "",
            evidence.actual_version or "",
        ],
        separators=(",", ":"),
        ensure_ascii=False,
    )

    return {
        "record_type": "quarantine",
        "idempotency_key": hashlib.sha256(identity.encode("utf-8")).hexdigest(),
        "run_id": run_id.strip(),
        "event_time": event_time,
        "shard_key": evidence.shard_key,
        "expected": evidence.expected_hash,
        "actual": evidence.actual_hash,
        "expected_version": evidence.expected_version,
        "actual_version": evidence.actual_version,
        "mismatch_kind": mismatch_kind,
        "supersedes_manifest_id": supersedes_manifest_id,
    }
