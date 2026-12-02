"""Failing-first tests for fail-closed manifest gates and quarantine payloads (R3, R4)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from quantara.replay import REPLAYABLE_STATUSES, QuarantineEvidence
from quantara.research.gates import (
    ManifestNotVerifiedError,
    quarantine_record,
    require_verified,
)

RUN_ID = "9f1f5f0e-0000-4000-8000-000000000001"
EVIDENCE = QuarantineEvidence(
    shard_key="ab/ab12...shard.parquet",
    expected_hash="a" * 64,
    actual_hash="b" * 64,
)


def test_replayable_statuses_are_verified_and_available() -> None:
    assert set(REPLAYABLE_STATUSES) == {"verified", "available"}


def test_require_verified_accepts_replayable_statuses() -> None:
    for status in REPLAYABLE_STATUSES:
        require_verified(status)


@pytest.mark.parametrize("status", ["staged", "superseded", "quarantined", "pending", ""])
def test_require_verified_fails_closed_for_everything_else(status: str) -> None:
    with pytest.raises(ManifestNotVerifiedError, match="not replayable"):
        require_verified(status)


def test_quarantine_record_carries_run_and_evidence() -> None:
    payload = quarantine_record(EVIDENCE, RUN_ID, event_time=datetime(2026, 1, 15, tzinfo=UTC))

    assert payload["record_type"] == "quarantine"
    assert payload["run_id"] == RUN_ID
    assert payload["shard_key"] == EVIDENCE.shard_key
    assert payload["expected"] == EVIDENCE.expected_hash
    assert payload["actual"] == EVIDENCE.actual_hash
    assert payload["event_time"] == datetime(2026, 1, 15, tzinfo=UTC)
    assert isinstance(payload["idempotency_key"], str)
    assert payload["idempotency_key"]


def test_quarantine_record_idempotency_key_is_run_scoped_and_stable() -> None:
    when = datetime(2026, 1, 15, tzinfo=UTC)
    first = quarantine_record(EVIDENCE, RUN_ID, event_time=when)
    again = quarantine_record(EVIDENCE, RUN_ID, event_time=datetime(2026, 2, 1, tzinfo=UTC))
    other_run = quarantine_record(EVIDENCE, "9f1f5f0e-0000-4000-8000-000000000002", event_time=when)

    assert first["idempotency_key"] == again["idempotency_key"]
    assert first["idempotency_key"] != other_run["idempotency_key"]


def test_supersession_is_opt_in_only() -> None:
    default = quarantine_record(EVIDENCE, RUN_ID, event_time=datetime(2026, 1, 15, tzinfo=UTC))

    assert default["supersedes_manifest_id"] is None

    linked = quarantine_record(
        EVIDENCE,
        RUN_ID,
        event_time=datetime(2026, 1, 15, tzinfo=UTC),
        supersedes_manifest_id="manifest-123",
    )
    assert linked["supersedes_manifest_id"] == "manifest-123"


def test_version_mismatch_evidence_is_distinguished_from_hash_mismatch() -> None:
    version_evidence = QuarantineEvidence(
        shard_key="cd/cd34...shard.parquet",
        expected_hash="c" * 64,
        actual_hash="c" * 64,
        expected_version="3/normalizer-v1",
        actual_version="3/normalizer-v2",
    )

    payload = quarantine_record(
        version_evidence, RUN_ID, event_time=datetime(2026, 1, 15, tzinfo=UTC)
    )

    assert payload["expected_version"] == "3/normalizer-v1"
    assert payload["actual_version"] == "3/normalizer-v2"
    assert payload["expected"] == payload["actual"]
    assert payload["mismatch_kind"] == "version"


def test_hash_mismatch_payload_says_hash() -> None:
    payload = quarantine_record(EVIDENCE, RUN_ID, event_time=datetime(2026, 1, 15, tzinfo=UTC))

    assert payload["mismatch_kind"] == "hash"
    assert payload["expected_version"] is None
    assert payload["actual_version"] is None


def test_quarantine_record_rejects_blank_run_id_and_naive_event_time() -> None:
    with pytest.raises(ValueError, match="run_id"):
        quarantine_record(EVIDENCE, "  ", event_time=datetime(2026, 1, 15, tzinfo=UTC))
    with pytest.raises(ValueError, match="event_time"):
        quarantine_record(EVIDENCE, RUN_ID, event_time=datetime(2026, 1, 15))


# --- ARES P4-3 BLOCK, Issue 1: idempotency key must be delimiter-safe -------
# A "|"-joined identity lets field boundaries slide: run="run|1"/shard="2"
# and run="run"/shard="1|2" hashed identically, so one of two real corruption
# events would be dropped as a "duplicate" in the append-only journal.


def test_idempotency_key_is_not_delimiter_ambiguous() -> None:
    when = datetime(2026, 1, 15, tzinfo=UTC)
    run_with_pipe = quarantine_record(
        QuarantineEvidence(shard_key="2", expected_hash="a" * 64, actual_hash="b" * 64),
        "run|1",
        event_time=when,
    )
    shard_with_pipe = quarantine_record(
        QuarantineEvidence(shard_key="1|2", expected_hash="a" * 64, actual_hash="b" * 64),
        "run",
        event_time=when,
    )

    assert run_with_pipe["idempotency_key"] != shard_with_pipe["idempotency_key"]


# --- ARES P4-3 BLOCK, Issue 2: shard_key must be validated ------------------
# An empty shard identity in an append-only quarantine row is unreconcilable.


def test_quarantine_record_rejects_blank_shard_key() -> None:
    with pytest.raises(ValueError, match="shard_key"):
        quarantine_record(
            QuarantineEvidence(shard_key="   ", expected_hash="a" * 64, actual_hash="b" * 64),
            RUN_ID,
            event_time=datetime(2026, 1, 15, tzinfo=UTC),
        )


def test_quarantine_record_rejects_non_evidence_argument() -> None:
    with pytest.raises(ValueError, match="evidence"):
        quarantine_record(object(), RUN_ID, event_time=datetime(2026, 1, 15, tzinfo=UTC))  # type: ignore[arg-type]
