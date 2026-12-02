"""Tests for Milestone M7: Deterministic JUDGE Service & Sealed Holdout Ticket Issuer."""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest

from quantara.judge import (
    CriticReview,
    CriticVerdict,
    EvidencePacket,
    HoldoutReader,
    HoldoutTicketIssuer,
    HoldoutTicketState,
    HoldoutTicketValidationError,
    JudgePolicyEngine,
    StrategyState,
    compute_evidence_hash,
)


def test_evidence_packet_hashing_determinism() -> None:
    lineage_id = uuid4()
    packet = EvidencePacket(
        strategy_id="strat_123",
        structure_hash="struct_abc",
        params_hash="params_def",
        hypothesis_lineage_id=lineage_id,
        plan_hash="plan_ghi",
        current_state=StrategyState.BACKTESTED,
        target_state=StrategyState.VALIDATED,
        mean_test_sharpe=Decimal("1.5"),
        wfo_efficiency_ratio=Decimal("0.75"),
        placebo_passed=True,
        canary_passed=True,
        cost_stress_passed=True,
    )
    h1 = compute_evidence_hash(packet)
    h2 = compute_evidence_hash(packet)
    assert h1 == h2
    assert len(h1) == 64


def test_judge_policy_approves_valid_wfo_transition() -> None:
    lineage_id = uuid4()
    packet = EvidencePacket(
        strategy_id="strat_wfo_pass",
        structure_hash="struct_1",
        params_hash="params_1",
        hypothesis_lineage_id=lineage_id,
        plan_hash="plan_1",
        current_state=StrategyState.BACKTESTED,
        target_state=StrategyState.VALIDATED,
        mean_test_sharpe=Decimal("1.2"),
        wfo_efficiency_ratio=Decimal("0.65"),
        placebo_passed=True,
        canary_passed=True,
        cost_stress_passed=True,
    )

    engine = JudgePolicyEngine()
    decision = engine.evaluate(packet)

    assert decision.approved is True
    assert decision.to_state == StrategyState.VALIDATED
    assert decision.reason_code == "WFO_AND_CANARY_PASSED"
    assert decision.transition_record is not None
    assert decision.transition_record.actor == "quantara_judge"


def test_judge_policy_rejects_wfo_decay_or_canary_leakage() -> None:
    lineage_id = uuid4()
    engine = JudgePolicyEngine()

    # Canary leakage
    packet_leak = EvidencePacket(
        strategy_id="strat_leak",
        structure_hash="struct_1",
        params_hash="params_1",
        hypothesis_lineage_id=lineage_id,
        plan_hash="plan_1",
        current_state=StrategyState.BACKTESTED,
        target_state=StrategyState.VALIDATED,
        mean_test_sharpe=Decimal("1.5"),
        wfo_efficiency_ratio=Decimal("0.8"),
        placebo_passed=True,
        canary_passed=False,  # Canary failed
        cost_stress_passed=True,
    )
    decision = engine.evaluate(packet_leak)
    assert decision.approved is False
    assert decision.to_state == StrategyState.FAILED
    assert decision.reason_code == "CANARY_LEAKAGE_DETECTED"

    # WFO decay (efficiency ratio < 0.5)
    packet_decay = EvidencePacket(
        strategy_id="strat_decay",
        structure_hash="struct_1",
        params_hash="params_1",
        hypothesis_lineage_id=lineage_id,
        plan_hash="plan_1",
        current_state=StrategyState.BACKTESTED,
        target_state=StrategyState.VALIDATED,
        mean_test_sharpe=Decimal("1.5"),
        wfo_efficiency_ratio=Decimal("0.4"),  # < 0.5
        placebo_passed=True,
        canary_passed=True,
        cost_stress_passed=True,
    )
    decision2 = engine.evaluate(packet_decay)
    assert decision2.approved is False
    assert decision2.to_state == StrategyState.FAILED
    assert decision2.reason_code == "WFO_DECAY_FAILED"


def test_ai_critic_veto_and_hold_semantics() -> None:
    lineage_id = uuid4()
    engine = JudgePolicyEngine()

    # VETO transitions directly to REJECTED
    packet_veto = EvidencePacket(
        strategy_id="strat_veto",
        structure_hash="struct_1",
        params_hash="params_1",
        hypothesis_lineage_id=lineage_id,
        plan_hash="plan_1",
        current_state=StrategyState.VALIDATED,
        target_state=StrategyState.ROBUSTNESS_TESTED,
        mean_test_sharpe=Decimal("2.0"),
        wfo_efficiency_ratio=Decimal("0.9"),
        placebo_passed=True,
        canary_passed=True,
        cost_stress_passed=True,
        critic_review=CriticReview(
            verdict=CriticVerdict.VETO,
            critic_id="critic_agent_1",
            rationale="Regime overfit on low volatility environment",
        ),
    )
    decision = engine.evaluate(packet_veto)
    assert decision.approved is False
    assert decision.to_state == StrategyState.REJECTED
    assert decision.reason_code == "CRITIC_VETO"

    # Pending AI review transitions to HOLD, not FAILED
    packet_hold = EvidencePacket(
        strategy_id="strat_hold",
        structure_hash="struct_1",
        params_hash="params_1",
        hypothesis_lineage_id=lineage_id,
        plan_hash="plan_1",
        current_state=StrategyState.VALIDATED,
        target_state=StrategyState.ROBUSTNESS_TESTED,
        mean_test_sharpe=Decimal("2.0"),
        wfo_efficiency_ratio=Decimal("0.9"),
        placebo_passed=True,
        canary_passed=True,
        cost_stress_passed=True,
        critic_review=CriticReview(
            verdict=CriticVerdict.REVIEW_PENDING,
            critic_id="critic_gateway",
            rationale="Gateway timeout",
        ),
    )
    decision_hold = engine.evaluate(packet_hold)
    assert decision_hold.approved is False
    assert decision_hold.to_state == StrategyState.HOLD
    assert decision_hold.reason_code == "CRITIC_HOLD_PENDING"


def test_sealed_holdout_ticket_lifecycle_and_single_use() -> None:
    issuer = HoldoutTicketIssuer()
    reader = HoldoutReader(issuer)
    lineage_id = uuid4()
    epoch = "epoch_2026_h1"

    # 1. Issuance fails if strategy is not ROBUSTNESS_TESTED
    with pytest.raises(HoldoutTicketValidationError, match="ROBUSTNESS_TESTED"):
        issuer.issue_ticket(
            partition_epoch=epoch,
            hypothesis_lineage_id=lineage_id,
            strategy_id="strat_premature",
            plan_hash="plan_hash_1",
            strategy_state=StrategyState.BACKTESTED,
        )

    # 2. Issuance succeeds when in ROBUSTNESS_TESTED
    ticket = issuer.issue_ticket(
        partition_epoch=epoch,
        hypothesis_lineage_id=lineage_id,
        strategy_id="strat_robust",
        plan_hash="plan_hash_1",
        strategy_state=StrategyState.ROBUSTNESS_TESTED,
    )
    assert ticket.state == HoldoutTicketState.ISSUED
    assert len(ticket.ticket_secret) == 64
    assert len(ticket.ticket_token_hash) == 64

    # 3. Issuance cannot be repeated for same (epoch, lineage)
    with pytest.raises(HoldoutTicketValidationError, match="already exists"):
        issuer.issue_ticket(
            partition_epoch=epoch,
            hypothesis_lineage_id=lineage_id,
            strategy_id="strat_variant",
            plan_hash="plan_hash_2",
            strategy_state=StrategyState.ROBUSTNESS_TESTED,
        )

    # 4. Reader verification with wrong secret fails
    with pytest.raises(HoldoutTicketValidationError, match="Invalid ticket secret"):
        reader.unlock_and_consume(ticket, "wrong_secret_12345678901234567890123456789012")

    # 5. Reader consumes ticket with valid secret
    consumed = reader.unlock_and_consume(ticket, ticket.ticket_secret)
    assert consumed is True

    # 6. Reusing ticket fails immediately
    with pytest.raises(HoldoutTicketValidationError, match="not valid"):
        reader.unlock_and_consume(ticket, ticket.ticket_secret)
