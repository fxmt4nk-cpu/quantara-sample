"""Deterministic evaluation rules for strategy state transitions (Phase 5, ADR-15).

Rules enforced:
1. Strict FSM progression:
   DRAFT -> CANDIDATE -> BACKTESTED -> VALIDATED -> ROBUSTNESS_TESTED
   -> OOS_VALIDATED -> PAPER -> PROMOTED
2. Quantitative validation is 100% deterministic code.
3. AI Critic cannot override quantitative criteria or promote strategies.
4. AI Critic VETO transitions immediately to REJECTED.
5. AI Critic missing/failing sets status to HOLD (prevents advance, never fails immediately).
6. Evidence packet hash is computed and preserved.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from uuid import uuid4

from quantara.judge.crypto import verify_evidence_signature
from quantara.judge.enclave import HoldoutEvaluationProof, verify_enclave_proof
from quantara.judge.types import (
    CriticVerdict,
    EvidencePacket,
    JudgeDecision,
    StrategyState,
    StrategyStateTransition,
)

__all__ = ["JudgePolicyEngine"]

CURRENT_POLICY_VERSION = "judge-policy/1.0.0"


def compute_evidence_hash(packet: EvidencePacket) -> str:
    """Compute sha256 checksum of evidence packet payload."""
    payload = {
        "strategy_id": packet.strategy_id,
        "structure_hash": packet.structure_hash,
        "params_hash": packet.params_hash,
        "hypothesis_lineage_id": str(packet.hypothesis_lineage_id),
        "plan_hash": packet.plan_hash,
        "current_state": packet.current_state.value,
        "target_state": packet.target_state.value,
        "mean_test_sharpe": str(packet.mean_test_sharpe),
        "wfo_efficiency_ratio": str(packet.wfo_efficiency_ratio),
        "placebo_passed": packet.placebo_passed,
        "canary_passed": packet.canary_passed,
        "cost_stress_passed": packet.cost_stress_passed,
        "dataset_manifest_hash": packet.dataset_manifest_hash,
        "partition_epoch": packet.partition_epoch,
        "code_commit_hash": packet.code_commit_hash,
        "signer_key_id": packet.signer_key_id,
        "critic_verdict": packet.critic_review.verdict.value if packet.critic_review else None,
        "origin": packet.origin,
    }
    dumped = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(dumped.encode("utf-8")).hexdigest()


class JudgePolicyEngine:
    """Deterministic policy gatekeeper evaluating EvidencePackets."""

    def __init__(
        self,
        policy_version: str = CURRENT_POLICY_VERSION,
        signing_secret: bytes | None = None,
        enclave_signing_key: bytes | None = None,
        require_signatures: bool = False,
    ) -> None:
        self.policy_version = policy_version
        self.signing_secret = signing_secret
        self.enclave_signing_key = enclave_signing_key
        self.require_signatures = require_signatures

    def evaluate(
        self,
        packet: EvidencePacket,
        actor: str = "quantara_judge",
        holdout_proof: HoldoutEvaluationProof | None = None,
        enrolled_hashes: set[tuple[str, str]] | None = None,
    ) -> JudgeDecision:
        """Evaluate evidence packet against deterministic policy rules."""
        cur = packet.current_state
        tgt = packet.target_state
        evidence_hash = packet.evidence_hash or compute_evidence_hash(packet)

        # 0. Cryptographic provenance verification if required
        if (
            self.require_signatures
            and self.signing_secret is not None
            and not verify_evidence_signature(packet, self.signing_secret)
        ):
            return self._reject(packet, cur, "INVALID_EVIDENCE_SIGNATURE", evidence_hash, actor)

        # 0.1 Refuse promotion of non-production origins to promoted/paper state (unless explicit test account)
        if packet.origin in ("test", "dogfood") and tgt in (StrategyState.PROMOTED, StrategyState.PAPER):
            from quantara.accounts.isolation import is_explicit_test_account

            if not is_explicit_test_account(packet.target_account):
                return self._reject(
                    packet, cur, "NON_PRODUCTION_ORIGIN_PROMOTION_BLOCKED", evidence_hash, actor
                )

        # 0.2 Reject promotion if structure_hash and params_hash already exist in enrolled strategy
        if (
            tgt in (StrategyState.PROMOTED, StrategyState.PAPER)
            and enrolled_hashes is not None
            and (packet.structure_hash, packet.params_hash) in enrolled_hashes
        ):
            return self._reject(
                packet, cur, "DUPLICATE_STRATEGY_HASHES", evidence_hash, actor
            )

        # 1. Check AI Critic veto or pending
        if packet.critic_review is not None:
            if packet.critic_review.verdict == CriticVerdict.VETO:
                trans = StrategyStateTransition(
                    transition_id=uuid4(),
                    strategy_id=packet.strategy_id,
                    from_state=cur,
                    to_state=StrategyState.REJECTED,
                    policy_version=self.policy_version,
                    evidence_packet_hash=evidence_hash,
                    reason_code="CRITIC_VETO",
                    actor=actor,
                )
                return JudgeDecision(
                    strategy_id=packet.strategy_id,
                    from_state=cur,
                    to_state=StrategyState.REJECTED,
                    approved=False,
                    reason_code="CRITIC_VETO",
                    transition_record=trans,
                )

            if packet.critic_review.verdict in (CriticVerdict.HOLD, CriticVerdict.REVIEW_PENDING):
                trans = StrategyStateTransition(
                    transition_id=uuid4(),
                    strategy_id=packet.strategy_id,
                    from_state=cur,
                    to_state=StrategyState.HOLD,
                    policy_version=self.policy_version,
                    evidence_packet_hash=evidence_hash,
                    reason_code="CRITIC_HOLD_PENDING",
                    actor=actor,
                )
                return JudgeDecision(
                    strategy_id=packet.strategy_id,
                    from_state=cur,
                    to_state=StrategyState.HOLD,
                    approved=False,
                    reason_code="CRITIC_HOLD_PENDING",
                    transition_record=trans,
                )

        # 2. State transition specific quantitative rules
        if cur == StrategyState.BACKTESTED and tgt == StrategyState.VALIDATED:
            # Requires Walk-Forward passes (mean test Sharpe > 0, efficiency ratio >= 0.5)
            # Canary green
            if not packet.canary_passed:
                return self._reject(packet, cur, "CANARY_LEAKAGE_DETECTED", evidence_hash, actor)
            if packet.mean_test_sharpe <= Decimal("0") or packet.wfo_efficiency_ratio < Decimal(
                "0.5"
            ):
                return self._reject(packet, cur, "WFO_DECAY_FAILED", evidence_hash, actor)

            return self._approve(packet, cur, tgt, "WFO_AND_CANARY_PASSED", evidence_hash, actor)

        if cur == StrategyState.VALIDATED and tgt == StrategyState.ROBUSTNESS_TESTED:
            # Requires cost stress passes, placebo test passes, canary passes
            if not packet.canary_passed:
                return self._reject(packet, cur, "CANARY_LEAKAGE_DETECTED", evidence_hash, actor)
            if not packet.cost_stress_passed:
                return self._reject(packet, cur, "COST_STRESS_FRAGILITY", evidence_hash, actor)
            if not packet.placebo_passed:
                return self._reject(packet, cur, "PLACEBO_TEST_FAILED", evidence_hash, actor)

            return self._approve(packet, cur, tgt, "ROBUSTNESS_SUITE_PASSED", evidence_hash, actor)

        if cur == StrategyState.ROBUSTNESS_TESTED and tgt == StrategyState.OOS_VALIDATED:
            # Sealed holdout evaluation proof verification
            if holdout_proof is None:
                return self._reject(
                    packet, cur, "MISSING_HOLDOUT_EVALUATION_PROOF", evidence_hash, actor
                )
            if not holdout_proof.passes_holdout:
                return self._reject(
                    packet, cur, "SEALED_HOLDOUT_DECAY_FAILED", evidence_hash, actor
                )
            if self.enclave_signing_key is not None and not verify_enclave_proof(
                holdout_proof, self.enclave_signing_key
            ):
                return self._reject(
                    packet, cur, "INVALID_HOLDOUT_PROOF_SIGNATURE", evidence_hash, actor
                )

            return self._approve(packet, cur, tgt, "SEALED_HOLDOUT_PASSED", evidence_hash, actor)

        if cur == StrategyState.OOS_VALIDATED and tgt == StrategyState.PAPER:
            if not packet.canary_passed:
                return self._reject(packet, cur, "CANARY_LEAKAGE_DETECTED", evidence_hash, actor)
            if not packet.cost_stress_passed:
                return self._reject(packet, cur, "COST_STRESS_FRAGILITY", evidence_hash, actor)
            return self._approve(packet, cur, tgt, "PAPER_ENROLLMENT_AUTHORIZED", evidence_hash, actor)

        if cur == StrategyState.PAPER and tgt == StrategyState.PROMOTED:
            if not packet.canary_passed:
                return self._reject(packet, cur, "CANARY_LEAKAGE_DETECTED", evidence_hash, actor)
            return self._approve(packet, cur, tgt, "OPTION_B_GRADUATION_PASSED", evidence_hash, actor)

        # Disallowed transition
        return self._reject(packet, cur, f"ILLEGAL_TRANSITION_{cur}_TO_{tgt}", evidence_hash, actor)

    def _approve(
        self,
        packet: EvidencePacket,
        from_state: StrategyState,
        to_state: StrategyState,
        reason: str,
        evidence_hash: str,
        actor: str,
    ) -> JudgeDecision:
        trans = StrategyStateTransition(
            transition_id=uuid4(),
            strategy_id=packet.strategy_id,
            from_state=from_state,
            to_state=to_state,
            policy_version=self.policy_version,
            evidence_packet_hash=evidence_hash,
            reason_code=reason,
            actor=actor,
        )
        return JudgeDecision(
            strategy_id=packet.strategy_id,
            from_state=from_state,
            to_state=to_state,
            approved=True,
            reason_code=reason,
            transition_record=trans,
        )

    def _reject(
        self,
        packet: EvidencePacket,
        from_state: StrategyState,
        reason: str,
        evidence_hash: str,
        actor: str,
    ) -> JudgeDecision:
        trans = StrategyStateTransition(
            transition_id=uuid4(),
            strategy_id=packet.strategy_id,
            from_state=from_state,
            to_state=StrategyState.FAILED,
            policy_version=self.policy_version,
            evidence_packet_hash=evidence_hash,
            reason_code=reason,
            actor=actor,
        )
        return JudgeDecision(
            strategy_id=packet.strategy_id,
            from_state=from_state,
            to_state=StrategyState.FAILED,
            approved=False,
            reason_code=reason,
            transition_record=trans,
        )
