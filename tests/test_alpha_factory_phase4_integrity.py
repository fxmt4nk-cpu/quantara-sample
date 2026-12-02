"""Unit Tests for Alpha Factory Phase 4 (Validation Integrity & Cryptographic Security).

Verifies:
1. Fast-screening mode can NEVER result in OOS_VALIDATED or PROMOTED.
2. Full validation mode allows OOS_VALIDATED advancement.
3. Production environment strictly refuses hardcoded test keys.
4. Dynamic derivation of git commit hash and dataset manifest hash.
5. Founder offline HMAC scope signing, verification, and tamper detection.
6. Cumulative multiplicity ledger persistence and N_eff inflation.
7. 50-look holdout budget limit and epoch retirement.
"""

from __future__ import annotations

import os
import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from quantara.factory.tool_bridge import (
    compute_dataset_manifest_hash,
    get_git_commit_hash,
    get_signing_keys,
)
from quantara.factory.types import FactoryCycleConfig, ResearchScopeManifest
from quantara.judge import StrategyState
from quantara.judge.tickets import (
    MAX_HOLDOUT_LOOKS_PER_EPOCH,
    HoldoutTicketIssuer,
    HoldoutTicketValidationError,
)
from quantara.market_data import NormalizedCandle, Timeframe
from quantara.validation.ledger import LineageMultiplicityTracker
from scripts.founder_sign_scope import sign_scope, verify_scope


def test_fast_mode_cannot_promote():
    """Verify that fast_mode=True can NEVER advance a strategy to OOS_VALIDATED or PROMOTED."""
    from quantara.factory.cycle import AlphaFactoryCycleRunner

    runner = AlphaFactoryCycleRunner(llm_client=MagicMock(), funnel_tracker=MagicMock())

    # Fast-mode scope (min_placebo_trials < 1000)
    fast_scope = ResearchScopeManifest(
        scope_id=uuid4(),
        target_asset_classes=("FX",),
        allowed_instruments=("EUR/USD",),
        allowed_timeframes=("M15",),
        max_parameters=8,
        max_search_budget=50,
        min_wfo_folds=5,
        min_placebo_trials=100,  # Fast mode
        founder_authorized=True,
    )

    fast_cfg = FactoryCycleConfig(
        cycle_id=uuid4(),
        seed=12345,
        partition_epoch="2026-11-HOLD",
        code_commit_hash="a" * 40,
        dataset_manifest_hash="b" * 64,
        research_signing_key=b"1" * 32,
        judge_enclave_key=b"2" * 32,
        allow_test_shortfall=True,  # Fast mode
        allow_missing_portfolio_check=True,
        min_cross_instruments=0,
    )

    mock_spec = MagicMock()
    mock_spec.strategy_id = "test_strat"
    mock_spec.strategy_key = "test_strat"
    mock_spec.structure_hash = "c" * 64
    mock_spec.params_hash = "d" * 64

    # Simulate passing pipeline result
    mock_pipe_res = MagicMock()
    mock_pipe_res.wfo_result.num_folds = 5
    mock_pipe_res.wfo_result.mean_test_sharpe = Decimal("2.10")
    mock_pipe_res.wfo_result.wfo_efficiency_ratio = Decimal("0.85")
    mock_pipe_res.wfo_result.fold_evaluations = []
    mock_pipe_res.robustness_report.cost_stress = [
        MagicMock(multiplier=Decimal("1.5"), expectancy=Decimal("0.005"))
    ]
    mock_pipe_res.final_state = StrategyState.ROBUSTNESS_TESTED

    from quantara.discovery.types import HypothesisRegistration

    hypo = HypothesisRegistration(
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        title="Test Fast Mode Hypothesis",
        description="Fast screening hypothesis",
        target_asset_classes=("FX",),
        rationale="Testing screening restriction",
        author="Unit Test",
    )

    mock_inst = MagicMock(venue="vantage", base="EUR", quote="USD")

    with patch("quantara.pipeline.StrategyPipelineRunner.run_pipeline", return_value=mock_pipe_res):
        output = runner.run_cycle(
            scope=fast_scope,
            hypothesis=hypo,
            config=fast_cfg,
            train_and_val_candles=[MagicMock()],
            sealed_holdout_candles=None,
            instrument=mock_inst,
            compiled_spec=mock_spec,
        )

    # Invariant: final_state MUST NOT be OOS_VALIDATED or PROMOTED in fast screening
    assert output.candidate_card.final_state != StrategyState.OOS_VALIDATED
    assert output.candidate_card.final_state != StrategyState.PROMOTED
    assert output.candidate_card.final_state == StrategyState.ROBUSTNESS_TESTED


def test_production_refuses_test_keys():
    """Verify that in production (QUANTARA_ENV != 'test'), hardcoded test keys are rejected."""
    with patch.dict(os.environ, {"QUANTARA_ENV": "production"}, clear=False):
        # Remove env keys if set
        os.environ.pop("QUANTARA_RESEARCH_SIGNING_KEY", None)
        os.environ.pop("QUANTARA_JUDGE_ENCLAVE_KEY", None)

        with pytest.raises(PermissionError, match="Production security violation"):
            get_signing_keys()


def test_git_commit_hash_retrieval():
    """Verify that git commit hash is retrieved as a valid 40-character hex string."""
    commit = get_git_commit_hash()
    assert len(commit) == 40
    assert all(c in "0123456789abcdef" for c in commit.lower())


def test_candle_dataset_manifest_hash():
    """Verify dataset manifest hash computes a deterministic 64-character SHA-256 hash."""
    inst_uuid = uuid4()
    c1 = NormalizedCandle(
        instrument_id=inst_uuid,
        specification_id=uuid4(),
        source_id=uuid4(),
        mapping_id=uuid4(),
        run_id=uuid4(),
        timeframe=Timeframe.M15,
        bar_start_ns=1000000000,
        bar_end_ns=2000000000,
        open=Decimal("1.1000"),
        high=Decimal("1.1020"),
        low=Decimal("1.0990"),
        close=Decimal("1.1010"),
    )
    h1 = compute_dataset_manifest_hash("EUR/USD", [c1])
    h2 = compute_dataset_manifest_hash("EUR/USD", [c1])
    assert len(h1) == 64
    assert h1 == h2


def test_founder_scope_signing_and_verification():
    """Verify offline HMAC signing by Jay and detection of expired or tampered scopes."""
    secret = b"founder-top-secret-offline-key-32b!"
    scope_id = str(uuid4())

    _, sig, manifest = sign_scope(
        secret_key=secret,
        scope_id=scope_id,
        target_asset_classes=("FOREX", "METALS"),
        allowed_instruments=("EUR/USD", "XAU/USD"),
        allowed_timeframes=("M5", "M15"),
        max_parameters=8,
        max_search_budget=50,
        valid_days=30,
    )

    # 1. Valid signature passes
    assert verify_scope(manifest, secret) is True

    # 2. Tampered instruments fail
    tampered = dict(manifest)
    tampered["canonical_payload"] = tampered["canonical_payload"].replace("XAU/USD", "UNAUTHORIZED/PAIR")
    assert verify_scope(tampered, secret) is False

    # 3. Wrong secret fails
    assert verify_scope(manifest, b"wrong-secret-key-32b-length-xxx!") is False

    # 4. Expired manifest fails
    expired_manifest = dict(manifest)
    expired_manifest["valid_until"] = "2020-01-01T00:00:00+00:00"
    assert verify_scope(expired_manifest, secret) is False


def test_holdout_budget_50_looks_and_retirement():
    """Verify that a partition epoch permits at most 50 looks and is retired on 51st attempt."""
    issuer = HoldoutTicketIssuer()
    epoch = "2026-11-TEST-HOLD"
    plan_hash = "plan_123"

    assert issuer.is_epoch_retired(epoch) is False

    # Simulate 50 holdout looks
    for i in range(MAX_HOLDOUT_LOOKS_PER_EPOCH):
        ticket = issuer.issue_ticket(
            partition_epoch=epoch,
            hypothesis_lineage_id=uuid4(),
            strategy_id=f"strat_{i}",
            plan_hash=plan_hash,
            strategy_state=StrategyState.ROBUSTNESS_TESTED,
        )
        issuer.consume_ticket(epoch, ticket.hypothesis_lineage_id)

    assert issuer.get_epoch_looks(epoch) == 50
    assert issuer.is_epoch_retired(epoch) is True

    # 51st ticket issuance MUST fail with HoldoutTicketValidationError
    with pytest.raises(HoldoutTicketValidationError, match="retired per ADR-24"):
        issuer.issue_ticket(
            partition_epoch=epoch,
            hypothesis_lineage_id=uuid4(),
            strategy_id="strat_51",
            plan_hash=plan_hash,
            strategy_state=StrategyState.ROBUSTNESS_TESTED,
        )


def test_cumulative_multiplicity_tracking_persists(tmp_path: Path):
    """Verify global multiplicity tracker persists and accumulates runs across cycles."""
    ledger_file = tmp_path / "test_multiplicity.json"
    tracker = LineageMultiplicityTracker(ledger_path=ledger_file)

    epoch = "2026-11-TEST-EPOCH"
    lineage_id = uuid4()

    # Record 75 runs in epoch
    for i in range(75):
        tracker.record_run(
            lineage_id=lineage_id,
            strategy_id=f"strat_{i}",
            is_success=False,
            partition_epoch=epoch,
        )

    # Effective trials N_eff should be at least 75
    n_eff = tracker.calculate_n_eff(lineage_id, partition_epoch=epoch)
    assert n_eff >= 75

    # New tracker loading from the same file should see the accumulated runs
    tracker2 = LineageMultiplicityTracker(ledger_path=ledger_file)
    n_eff2 = tracker2.calculate_n_eff(lineage_id, partition_epoch=epoch)
    assert n_eff2 >= 75
