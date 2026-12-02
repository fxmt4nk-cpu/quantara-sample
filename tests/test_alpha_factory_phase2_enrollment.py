"""Unit tests for Phase 2: Origin segregation, deduplication, and bulk enrollment gates."""

from __future__ import annotations

import json
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from quantara.fortress.types import FortressPolicyConfig
from quantara.judge.policy import JudgePolicyEngine
from quantara.judge.types import EvidencePacket, StrategyState
from quantara.strategies.spec import classify_strategy_origin
from quantara.trading.enrollment import (
    DEFAULT_PAPER_ACCOUNT_ID,
    PaperEnrollmentGate,
    is_explicit_test_account,
)


def test_origin_classification():
    assert classify_strategy_origin("promoted_dogfood_12345678") == "dogfood"
    assert classify_strategy_origin("dogfood_test_strat") == "dogfood"
    assert classify_strategy_origin("test_ema_cross") == "test"
    assert classify_strategy_origin("strat_breakout") == "test"
    assert classify_strategy_origin("vwap_strat_1") == "test"
    assert classify_strategy_origin("mock_strategy") == "test"
    assert classify_strategy_origin("asian_reversion_eurusd") == "production"
    assert classify_strategy_origin("mtf_consensus_btc_usd") == "production"
    # Explicit origin overrides naming
    assert classify_strategy_origin("test_strat", explicit_origin="production") == "production"


def test_is_explicit_test_account():
    assert is_explicit_test_account("test_account_01") is True
    assert is_explicit_test_account("e2e_acc_12345678") is True
    assert is_explicit_test_account("mock_paper_acc") is True
    assert is_explicit_test_account("QUANTARA_PAPER_PRIMARY") is False
    assert is_explicit_test_account("QUANTARA_PAPER_V2") is False
    assert is_explicit_test_account("ACC-VANTAGE") is False
    assert is_explicit_test_account(DEFAULT_PAPER_ACCOUNT_ID) is False


def test_judge_rejects_non_production_origin():
    engine = JudgePolicyEngine()
    packet = EvidencePacket(
        strategy_id="promoted_dogfood_abc",
        structure_hash="hash_dogfood",
        params_hash="hash_params",
        hypothesis_lineage_id=uuid4(),
        plan_hash="hash_plan",
        current_state=StrategyState.OOS_VALIDATED,
        target_state=StrategyState.PROMOTED,
        mean_test_sharpe=Decimal("2.0"),
        wfo_efficiency_ratio=Decimal("0.8"),
        placebo_passed=True,
        canary_passed=True,
        cost_stress_passed=True,
        origin="dogfood",
        target_account="QUANTARA_PAPER_V2",
    )
    decision = engine.evaluate(packet)
    assert not decision.approved
    assert decision.reason_code == "NON_PRODUCTION_ORIGIN_PROMOTION_BLOCKED"


def test_judge_allows_non_production_origin_for_explicit_test_account():
    engine = JudgePolicyEngine()
    packet = EvidencePacket(
        strategy_id="test_strat_123",
        structure_hash="hash_test",
        params_hash="hash_params",
        hypothesis_lineage_id=uuid4(),
        plan_hash="hash_plan",
        current_state=StrategyState.PAPER,
        target_state=StrategyState.PROMOTED,
        mean_test_sharpe=Decimal("2.0"),
        wfo_efficiency_ratio=Decimal("0.8"),
        placebo_passed=True,
        canary_passed=True,
        cost_stress_passed=True,
        origin="test",
        target_account="test_account_sandbox",
    )
    decision = engine.evaluate(packet)
    assert decision.approved


def test_judge_rejects_duplicate_strategy_hashes():
    engine = JudgePolicyEngine()
    enrolled_hashes = {("struct_abc", "params_123")}
    packet = EvidencePacket(
        strategy_id="strat_clone",
        structure_hash="struct_abc",
        params_hash="params_123",
        hypothesis_lineage_id=uuid4(),
        plan_hash="hash_plan",
        current_state=StrategyState.OOS_VALIDATED,
        target_state=StrategyState.PROMOTED,
        mean_test_sharpe=Decimal("2.0"),
        wfo_efficiency_ratio=Decimal("0.8"),
        placebo_passed=True,
        canary_passed=True,
        cost_stress_passed=True,
        origin="production",
    )
    decision = engine.evaluate(packet, enrolled_hashes=enrolled_hashes)
    assert not decision.approved
    assert decision.reason_code == "DUPLICATE_STRATEGY_HASHES"


def test_bulk_enrollment_requires_founder_authorization():
    mock_engine = MagicMock()
    gate = PaperEnrollmentGate(mock_engine)
    policy = FortressPolicyConfig()

    with pytest.raises(PermissionError, match="founder authorization"):
        gate.bulk_enroll_strategies(
            strategy_ids=["strat_1", "strat_2"],
            account_id=DEFAULT_PAPER_ACCOUNT_ID,
            policy_config=policy,
            founder_authorized=False,
        )

    with pytest.raises(ValueError, match="authorization_reason"):
        gate.bulk_enroll_strategies(
            strategy_ids=["strat_1", "strat_2"],
            account_id=DEFAULT_PAPER_ACCOUNT_ID,
            policy_config=policy,
            founder_authorized=True,
            authorization_reason="",
        )


def test_enroll_strategy_rejects_non_production_in_production_account():
    mock_conn = MagicMock()
    # Strategy found in registry.promoted_strategies as dogfood
    mock_conn.execute.side_effect = [
        MagicMock(fetchone=lambda: ("promoted_dogfood_1", "hash_dogfood", '{"origin": "dogfood"}', "dogfood")),
        MagicMock(fetchone=lambda: (DEFAULT_PAPER_ACCOUNT_ID, "QUANTARA_PAPER_PRIMARY", "paper")),
    ]
    gate = PaperEnrollmentGate(MagicMock())
    policy = FortressPolicyConfig()

    with pytest.raises(ValueError, match="Cannot enroll non-production strategy"):
        gate.enroll_strategy(
            strategy_id="promoted_dogfood_1",
            account_id=DEFAULT_PAPER_ACCOUNT_ID,
            policy_config=policy,
            connection=mock_conn,
        )


def test_enroll_strategy_rejects_duplicate_structure_and_params():
    mock_conn = MagicMock()
    spec_json = json.dumps({"parameters": {"fast": 10, "slow": 20}})
    # 1. Fetch strat: ok
    # 2. Fetch account: ok
    # 3. Existing enrolled strategies: has identical struct hash and params
    mock_conn.execute.side_effect = [
        MagicMock(fetchone=lambda: ("strat_b", "struct_123", spec_json, "production")),
        MagicMock(fetchone=lambda: (DEFAULT_PAPER_ACCOUNT_ID, "QUANTARA_PAPER_PRIMARY", "paper")),
        MagicMock(fetchall=lambda: [("strat_a", "struct_123", spec_json)]),
    ]
    gate = PaperEnrollmentGate(MagicMock())
    policy = FortressPolicyConfig()

    with pytest.raises(ValueError, match="Duplicate strategy rejected"):
        gate.enroll_strategy(
            strategy_id="strat_b",
            account_id=DEFAULT_PAPER_ACCOUNT_ID,
            policy_config=policy,
            connection=mock_conn,
        )
