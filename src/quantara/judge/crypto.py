"""Cryptographic evidence packet signing and verification (Phase 5, ADR-15).

Ensures tamper-proof provenance for all candidate promotion evidence.
Judges verify that evidence was emitted by authorized research workers and
has not been modified in transit.
"""

from __future__ import annotations

import hashlib
import hmac

from quantara.judge.types import EvidencePacket

__all__ = [
    "compute_packet_hash",
    "sign_evidence_packet",
    "verify_evidence_signature",
]


def _canonical_packet_string(packet: EvidencePacket) -> str:
    """Generate deterministic canonical representation of evidence packet."""
    parts = [
        f"strategy_id={packet.strategy_id}",
        f"structure_hash={packet.structure_hash}",
        f"params_hash={packet.params_hash}",
        f"hypothesis_lineage_id={packet.hypothesis_lineage_id}",
        f"plan_hash={packet.plan_hash}",
        f"current_state={packet.current_state}",
        f"target_state={packet.target_state}",
        f"mean_test_sharpe={packet.mean_test_sharpe}",
        f"wfo_efficiency_ratio={packet.wfo_efficiency_ratio}",
        f"placebo_passed={str(packet.placebo_passed).lower()}",
        f"canary_passed={str(packet.canary_passed).lower()}",
        f"cost_stress_passed={str(packet.cost_stress_passed).lower()}",
        f"dataset_manifest_hash={packet.dataset_manifest_hash}",
        f"partition_epoch={packet.partition_epoch}",
        f"code_commit_hash={packet.code_commit_hash}",
        f"signer_key_id={packet.signer_key_id}",
    ]
    return "|".join(parts)


def compute_packet_hash(packet: EvidencePacket) -> str:
    """Compute SHA-256 hash of canonical evidence packet string."""
    canonical = _canonical_packet_string(packet)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def sign_evidence_packet(
    packet: EvidencePacket,
    secret_key: bytes,
    key_id: str,
) -> EvidencePacket:
    """Sign an evidence packet using HMAC-SHA256 and return signed packet."""
    # First assign key_id to packet for canonical payload calculation
    updated_packet = EvidencePacket(
        strategy_id=packet.strategy_id,
        structure_hash=packet.structure_hash,
        params_hash=packet.params_hash,
        hypothesis_lineage_id=packet.hypothesis_lineage_id,
        plan_hash=packet.plan_hash,
        current_state=packet.current_state,
        target_state=packet.target_state,
        mean_test_sharpe=packet.mean_test_sharpe,
        wfo_efficiency_ratio=packet.wfo_efficiency_ratio,
        placebo_passed=packet.placebo_passed,
        canary_passed=packet.canary_passed,
        cost_stress_passed=packet.cost_stress_passed,
        dataset_manifest_hash=packet.dataset_manifest_hash,
        partition_epoch=packet.partition_epoch,
        code_commit_hash=packet.code_commit_hash,
        signer_key_id=key_id,
        critic_review=packet.critic_review,
        evidence_hash="",
        signature="",
    )

    ev_hash = compute_packet_hash(updated_packet)
    signature = hmac.new(secret_key, ev_hash.encode("utf-8"), hashlib.sha256).hexdigest()

    return EvidencePacket(
        strategy_id=updated_packet.strategy_id,
        structure_hash=updated_packet.structure_hash,
        params_hash=updated_packet.params_hash,
        hypothesis_lineage_id=updated_packet.hypothesis_lineage_id,
        plan_hash=updated_packet.plan_hash,
        current_state=updated_packet.current_state,
        target_state=updated_packet.target_state,
        mean_test_sharpe=updated_packet.mean_test_sharpe,
        wfo_efficiency_ratio=updated_packet.wfo_efficiency_ratio,
        placebo_passed=updated_packet.placebo_passed,
        canary_passed=updated_packet.canary_passed,
        cost_stress_passed=updated_packet.cost_stress_passed,
        dataset_manifest_hash=updated_packet.dataset_manifest_hash,
        partition_epoch=updated_packet.partition_epoch,
        code_commit_hash=updated_packet.code_commit_hash,
        signer_key_id=key_id,
        critic_review=updated_packet.critic_review,
        evidence_hash=ev_hash,
        signature=signature,
    )


def verify_evidence_signature(
    packet: EvidencePacket,
    secret_key: bytes,
) -> bool:
    """Verify cryptographic signature on evidence packet against secret key."""
    if not packet.signature or not packet.signer_key_id:
        return False

    ev_hash = compute_packet_hash(packet)
    expected_sig = hmac.new(secret_key, ev_hash.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(packet.signature, expected_sig)
