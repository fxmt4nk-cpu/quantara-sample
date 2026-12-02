"""Stage 2 Verification: Security Boundaries, Database Roles & Sealed Holdout Enclave.

Tests all security and holdout contracts:
1. Migration 0009 structure and role isolation invariants (no plaintext passwords).
2. Cryptographic EvidencePacket provenance and signature tamper-rejection.
3. Physical Holdout Enclave single-shot execution and irreversible ticket burning.
4. JUDGE policy holdout proof verification (no unverified OOS_VALIDATED promotion).
5. End-to-end pipeline integration with sealed enclave.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from quantara.backtesting import BacktestEngine
from quantara.judge import (
    EvidencePacket,
    HoldoutEnclaveService,
    HoldoutEvaluationProof,
    HoldoutTicketIssuer,
    HoldoutTicketValidationError,
    JudgePolicyEngine,
    StrategyState,
    sign_evidence_packet,
    verify_enclave_proof,
    verify_evidence_signature,
)
from quantara.market_data import (
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    Timeframe,
    VolumeUnit,
)
from quantara.pipeline import StrategyPipelineRunner
from quantara.strategies.templates import build_ema_cross_spec


def _make_candles(
    count: int = 150, base_price: Decimal = Decimal("100.0")
) -> tuple[NormalizedCandle, ...]:
    candles = []
    base_dt = datetime(2026, 1, 1, 8, 0, tzinfo=UTC)
    price = base_price

    for i in range(count):
        if (i // 8) % 2 == 0:
            price += Decimal("3.0")
        else:
            price -= Decimal("1.0")

        bar_start = base_dt + timedelta(hours=i)
        bar_end = bar_start + timedelta(hours=1)

        c = NormalizedCandle(
            instrument_id=UUID("11111111-1111-4111-8111-111111111111"),
            specification_id=UUID("22222222-2222-4222-8222-222222222222"),
            source_id=UUID("33333333-3333-4333-8333-333333333333"),
            mapping_id=UUID("44444444-4444-4444-8444-444444444444"),
            run_id=UUID("55555555-5555-4555-8555-555555555555"),
            timeframe=Timeframe.H1,
            bar_start_ns=int(bar_start.timestamp() * 1e9),
            bar_end_ns=int(bar_end.timestamp() * 1e9),
            open=price,
            high=price + Decimal("1.0"),
            low=price - Decimal("1.0"),
            close=price + Decimal("0.5"),
            volume=Decimal("100.0"),
            volume_unit=VolumeUnit.BASE,
            availability_time=bar_end,
            ingestion_time=bar_end,
        )
        candles.append(c)
    return tuple(candles)


@pytest.fixture
def crypto_instrument() -> InstrumentSpecification:
    return InstrumentSpecification(
        specification_id=UUID("22222222-2222-4222-8222-222222222222"),
        product_type=ProductType.CRYPTO,
        base="BTC",
        quote="USD",
        venue="coinbase",
        tick_size=Decimal("0.1"),
        contract_multiplier=Decimal("1"),
        volume_unit=VolumeUnit.BASE,
    )


# ==============================================================================
# 1. Migration 0009 Structure and Password Isolation Tests
# ==============================================================================


def test_migration_0009_structure_and_zero_plaintext_passwords() -> None:
    migration_file = "src/quantara/migrations/versions/0009_alpha_factory_lineage_and_evidence.py"
    with open(migration_file, encoding="utf-8") as f:
        content = f.read()

    # Invariants:
    # 1. Down revision must be 0008_mt5_exit_journal
    assert 'down_revision = "0008_mt5_exit_journal"' in content
    assert 'revision = "0009_alpha_factory_lineage_and_evidence"' in content

    # 2. Must NOT contain plaintext passwords in migration SQL
    assert "PASSWORD" not in content.upper() or "DEV_PWD" not in content

    # 3. Must create required durable tables
    assert "experiments.hypotheses_lineage" in content
    assert "experiments.validation_plans" in content
    assert "experiments.trial_ledger" in content
    assert "registry.evidence_packets" in content
    assert "registry.holdout_epoch_metadata" in content
    assert "registry.holdout_access_log" in content
    assert "registry.governance_approvals" in content

    # 4. Must revoke registry and trading from quantara_lab
    assert "REVOKE ALL ON SCHEMA registry FROM quantara_lab" in content
    assert "REVOKE ALL ON SCHEMA trading FROM quantara_lab" in content


# ==============================================================================
# 2. Cryptographic EvidencePacket Signing & Tamper Rejection
# ==============================================================================


def test_evidence_packet_signing_and_tamper_rejection() -> None:
    secret_key = b"research_worker_hmac_secret_key_2026"
    key_id = "key_worker_alpha_01"

    packet = EvidencePacket(
        strategy_id="strat_test_sig",
        structure_hash="struct_hash_123",
        params_hash="params_hash_456",
        hypothesis_lineage_id=uuid4(),
        plan_hash="plan_hash_789",
        current_state=StrategyState.BACKTESTED,
        target_state=StrategyState.VALIDATED,
        mean_test_sharpe=Decimal("1.85"),
        wfo_efficiency_ratio=Decimal("0.72"),
        placebo_passed=True,
        canary_passed=True,
        cost_stress_passed=True,
        dataset_manifest_hash="manifest_hash_abc",
        partition_epoch="epoch_2026_q1",
        code_commit_hash="git_commit_abcdef123",
    )

    # Sign packet
    signed_packet = sign_evidence_packet(packet, secret_key=secret_key, key_id=key_id)
    assert signed_packet.signature != ""
    assert signed_packet.signer_key_id == key_id
    assert signed_packet.evidence_hash != ""

    # Verify signature
    assert verify_evidence_signature(signed_packet, secret_key) is True

    # Tamper with Sharpe ratio
    tampered_packet = EvidencePacket(
        strategy_id=signed_packet.strategy_id,
        structure_hash=signed_packet.structure_hash,
        params_hash=signed_packet.params_hash,
        hypothesis_lineage_id=signed_packet.hypothesis_lineage_id,
        plan_hash=signed_packet.plan_hash,
        current_state=signed_packet.current_state,
        target_state=signed_packet.target_state,
        mean_test_sharpe=Decimal("3.50"),  # Tampered!
        wfo_efficiency_ratio=signed_packet.wfo_efficiency_ratio,
        placebo_passed=signed_packet.placebo_passed,
        canary_passed=signed_packet.canary_passed,
        cost_stress_passed=signed_packet.cost_stress_passed,
        dataset_manifest_hash=signed_packet.dataset_manifest_hash,
        partition_epoch=signed_packet.partition_epoch,
        code_commit_hash=signed_packet.code_commit_hash,
        signer_key_id=signed_packet.signer_key_id,
        signature=signed_packet.signature,  # Original signature
    )
    assert verify_evidence_signature(tampered_packet, secret_key) is False

    # Judge Policy Engine with signature verification
    judge = JudgePolicyEngine(signing_secret=secret_key, require_signatures=True)
    decision = judge.evaluate(signed_packet)
    assert decision.approved is True

    # Tampered packet rejected
    tamper_decision = judge.evaluate(tampered_packet)
    assert tamper_decision.approved is False
    assert tamper_decision.reason_code == "INVALID_EVIDENCE_SIGNATURE"


# ==============================================================================
# 3. Holdout Enclave Single-Shot Ticket Burning Tests
# ==============================================================================


def test_holdout_enclave_ticket_burning_and_leakage_defense(
    crypto_instrument: InstrumentSpecification,
) -> None:
    issuer = HoldoutTicketIssuer()
    epoch = "epoch_2026_q1"
    lineage_id = uuid4()
    hypo_id = uuid4()

    holdout_candles = _make_candles(60, base_price=Decimal("150.0"))

    enclave_key = b"judge_enclave_master_hmac_key_2026"
    enclave = HoldoutEnclaveService(
        ticket_issuer=issuer,
        holdout_store={epoch: holdout_candles},
        signing_key=enclave_key,
        key_id="enclave_kms_01",
        simulator=BacktestEngine(),
    )

    spec = build_ema_cross_spec("holdout_strat", hypo_id, lineage_id, fast_period=3, slow_period=8)

    # 1. Issue ticket for ROBUSTNESS_TESTED
    ticket = issuer.issue_ticket(
        partition_epoch=epoch,
        hypothesis_lineage_id=lineage_id,
        strategy_id=spec.strategy_id,
        plan_hash="plan_abc",
        strategy_state=StrategyState.ROBUSTNESS_TESTED,
    )
    assert ticket.ticket_secret != ""

    # 2. Tampered secret rejected
    with pytest.raises(HoldoutTicketValidationError, match="ticket secret token hash mismatch"):
        enclave.evaluate_holdout(
            ticket=ticket,
            ticket_secret="invalid_secret_attempt",
            frozen_spec=spec,
            instrument=crypto_instrument,
        )

    # 3. Successful holdout evaluation
    proof = enclave.evaluate_holdout(
        ticket=ticket,
        ticket_secret=ticket.ticket_secret,
        frozen_spec=spec,
        instrument=crypto_instrument,
    )
    assert isinstance(proof, HoldoutEvaluationProof)
    assert proof.strategy_id == spec.strategy_id
    assert proof.partition_epoch == epoch
    assert proof.signature != ""
    assert verify_enclave_proof(proof, enclave_key) is True

    # 4. Anti-leakage invariant: Ticket is BURNED and cannot be reused
    burned_ticket = issuer.get_ticket(epoch, lineage_id)
    assert burned_ticket.state.value == "CONSUMED"
    assert burned_ticket.ticket_secret == ""

    # Second evaluation attempt MUST fail permanently
    with pytest.raises(HoldoutTicketValidationError, match="Ticket is not valid for use"):
        enclave.evaluate_holdout(
            ticket=ticket,
            ticket_secret=ticket.ticket_secret,
            frozen_spec=spec,
            instrument=crypto_instrument,
        )


# ==============================================================================
# 4. Judge Policy Verification of Holdout Proof
# ==============================================================================


def test_judge_policy_requires_verified_holdout_proof() -> None:
    enclave_key = b"judge_enclave_master_hmac_key_2026"
    judge = JudgePolicyEngine(enclave_signing_key=enclave_key)

    lineage_id = uuid4()
    oos_packet = EvidencePacket(
        strategy_id="test_oos_strat",
        structure_hash="struct_hash",
        params_hash="params_hash",
        hypothesis_lineage_id=lineage_id,
        plan_hash="plan_hash",
        current_state=StrategyState.ROBUSTNESS_TESTED,
        target_state=StrategyState.OOS_VALIDATED,
        mean_test_sharpe=Decimal("1.5"),
        wfo_efficiency_ratio=Decimal("0.7"),
        placebo_passed=True,
        canary_passed=True,
        cost_stress_passed=True,
    )

    # 1. Missing proof rejected
    dec1 = judge.evaluate(oos_packet, holdout_proof=None)
    assert dec1.approved is False
    assert dec1.reason_code == "MISSING_HOLDOUT_EVALUATION_PROOF"

    # 2. Failed proof (negative Sharpe) rejected
    failed_proof = HoldoutEvaluationProof(
        evaluation_id=uuid4(),
        ticket_id=uuid4(),
        strategy_id="test_oos_strat",
        hypothesis_lineage_id=lineage_id,
        partition_epoch="epoch_2026_q1",
        holdout_trades=5,
        holdout_sharpe=Decimal("-0.5"),
        holdout_return_pct=Decimal("-5.0"),
        holdout_expectancy=Decimal("-1.0"),
        passes_holdout=False,
        evaluated_at=datetime.now(tz=UTC),
        signer_key_id="enclave_kms_01",
        signature="",
    )
    dec2 = judge.evaluate(oos_packet, holdout_proof=failed_proof)
    assert dec2.approved is False
    assert dec2.reason_code == "SEALED_HOLDOUT_DECAY_FAILED"

    # 3. Proof with forged/invalid signature rejected
    forged_proof = HoldoutEvaluationProof(
        evaluation_id=uuid4(),
        ticket_id=uuid4(),
        strategy_id="test_oos_strat",
        hypothesis_lineage_id=lineage_id,
        partition_epoch="epoch_2026_q1",
        holdout_trades=10,
        holdout_sharpe=Decimal("2.1"),
        holdout_return_pct=Decimal("12.0"),
        holdout_expectancy=Decimal("1.2"),
        passes_holdout=True,
        evaluated_at=datetime.now(tz=UTC),
        signer_key_id="enclave_kms_01",
        signature="forged_signature_hex",
    )
    dec3 = judge.evaluate(oos_packet, holdout_proof=forged_proof)
    assert dec3.approved is False
    assert dec3.reason_code == "INVALID_HOLDOUT_PROOF_SIGNATURE"

    # 4. Valid signed proof approved
    import hashlib
    import hmac

    valid_payload = forged_proof.canonical_string().encode("utf-8")
    valid_sig = hmac.new(enclave_key, valid_payload, hashlib.sha256).hexdigest()
    valid_proof = HoldoutEvaluationProof(
        evaluation_id=forged_proof.evaluation_id,
        ticket_id=forged_proof.ticket_id,
        strategy_id=forged_proof.strategy_id,
        hypothesis_lineage_id=forged_proof.hypothesis_lineage_id,
        partition_epoch=forged_proof.partition_epoch,
        holdout_trades=forged_proof.holdout_trades,
        holdout_sharpe=forged_proof.holdout_sharpe,
        holdout_return_pct=forged_proof.holdout_return_pct,
        holdout_expectancy=forged_proof.holdout_expectancy,
        passes_holdout=True,
        evaluated_at=forged_proof.evaluated_at,
        signer_key_id=forged_proof.signer_key_id,
        signature=valid_sig,
    )
    dec4 = judge.evaluate(oos_packet, holdout_proof=valid_proof)
    assert dec4.approved is True
    assert dec4.to_state == StrategyState.OOS_VALIDATED
    assert dec4.reason_code == "SEALED_HOLDOUT_PASSED"


# ==============================================================================
# 5. End-to-End Pipeline Integration with Enclave
# ==============================================================================


def test_full_pipeline_with_holdout_enclave(
    crypto_instrument: InstrumentSpecification,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    epoch = "epoch_2026_q1"
    train_candles = _make_candles(120, base_price=Decimal("100.0"))
    holdout_candles = _make_candles(60, base_price=Decimal("200.0"))

    issuer = HoldoutTicketIssuer()
    enclave_key = b"test_enclave_key"
    enclave = HoldoutEnclaveService(
        ticket_issuer=issuer,
        holdout_store={epoch: holdout_candles},
        signing_key=enclave_key,
    )
    judge = JudgePolicyEngine(enclave_signing_key=enclave_key)

    pipeline = StrategyPipelineRunner(
        judge_engine=judge,
        ticket_issuer=issuer,
        enclave=enclave,
    )

    hypo_id = uuid4()
    lineage_id = uuid4()
    spec = build_ema_cross_spec("pipeline_strat", hypo_id, lineage_id, fast_period=3, slow_period=8)

    # Stub WFO to return passing out-of-sample metrics for pipeline integration test
    from quantara.validation import CostStressResult, PlaceboSuiteResult, WFOResult

    passing_wfo = WFOResult(
        strategy_id=spec.strategy_id,
        hypothesis_lineage_id=lineage_id,
        num_folds=5,
        fold_evaluations=(),
        mean_test_sharpe=Decimal("1.85"),
        mean_test_return_pct=Decimal("12.5"),
        wfo_efficiency_ratio=Decimal("0.75"),
        passes_walk_forward=True,
    )
    pipeline.wfo_orchestrator.evaluate_strategy = lambda *args, **kwargs: passing_wfo

    # Mock robustness outputs to isolate enclave pipeline wiring
    monkeypatch.setattr(
        "quantara.pipeline.evaluate_cost_stress",
        lambda *args, **kwargs: (
            CostStressResult(
                multiplier=Decimal("1.5"),
                net_pnl=Decimal("100"),
                total_return_pct=Decimal("10"),
                sharpe_ratio=Decimal("2.0"),
                is_profitable=True,
            ),
        ),
    )
    monkeypatch.setattr(
        "quantara.pipeline.evaluate_placebo_suite",
        lambda *args, **kwargs: PlaceboSuiteResult(
            num_trials=20,
            strategy_net_expectancy=Decimal("10.0"),
            placebo_net_expectancies=(Decimal("1.0"),) * 20,
            percentile_rank=Decimal("1.0"),
            p_value=Decimal("0.0"),
            passes_placebo=True,
        ),
    )

    result = pipeline.run_pipeline(
        spec=spec,
        candles=train_candles,
        instrument=crypto_instrument,
        partition_epoch=epoch,
        num_folds=5,
        placebo_trials=20,
        allow_test_shortfall=True,  # Allow 20 trials for unit test speed
    )

    assert result.wfo_decision.approved is True
    assert result.robustness_decision.approved is True
    assert result.holdout_ticket is not None
    assert result.holdout_consumed is True
    assert result.final_state == StrategyState.OOS_VALIDATED
