"""Stage 4 Verification: Paper Enrollment and Runtime Boundary (PAPER_RUNTIME_APPROVED).

Tests all paper deployment and boundary contracts:
1. Founder Telegram commands (/review_strategy, /enroll, /reject) with strict RBAC enforcement.
2. Read-only promotion pull and research boundary isolation.
3. FORTRESS mandatory pre-trade risk check on every paper order path.
4. Authoritative ADR-27 drift policy (>2.5 sigma decay or 6% strategy drawdown triggers auto-suspension).
5. Paper pipeline execution halting when a strategy is suspended under ADR-27.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from quantara.cerberus.adapters.simulated import SimulatedPaperAdapter
from quantara.chronos.types import NormalizedL1Quote
from quantara.control.audit import AtlasAuditLogger
from quantara.control.auth import (
    AtlasRBACManager,
    AtlasRole,
    AtlasUser,
)
from quantara.control.router import AtlasRouter
from quantara.control.store import AtlasOperationsStore
from quantara.factory.types import CandidateCard
from quantara.fortress.types import (
    FortressPolicyConfig,
    OrderSide,
)
from quantara.judge import StrategyState
from quantara.market_data import (
    NormalizedCandle,
    Timeframe,
    VolumeUnit,
)
from quantara.trading.drift import (
    BacktestExpectation,
    DriftMetricType,
    DriftStatus,
    DriftThresholdConfig,
    ExecutionDriftEngine,
    ObservedPaperMetrics,
)
from quantara.trading.enrollment import PaperEnrollmentGate
from quantara.trading.pipeline import PaperTradingPipeline, TradeSignal


def _make_candidate_card(strategy_id: str = "strat_ema_cross_001") -> CandidateCard:
    return CandidateCard(
        strategy_id=strategy_id,
        strategy_key="ai_ema_cross_candidate",
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        structure_hash="structure_hash_abc",
        params_hash="params_hash_def",
        wfo_folds=5,
        mean_test_sharpe=Decimal("2.15"),
        wfo_efficiency_ratio=Decimal("0.85"),
        holdout_trades=12,
        holdout_sharpe=Decimal("1.80"),
        holdout_return_pct=Decimal("14.50"),
        holdout_expectancy=Decimal("120.50"),
        holdout_proof_signature="sig_enclave_valid_hmac_proof_2026",
        final_state=StrategyState.OOS_VALIDATED,
        is_enrolled_in_paper=False,
        is_enrolled_in_live=False,
    )


class MockAuditLogger(AtlasAuditLogger):
    def __init__(self) -> None:
        self.logs: list[dict[str, Any]] = []

    def log(self, **kwargs: Any) -> None:
        self.logs.append(kwargs)


# ==============================================================================
# 1. Founder Telegram Operations Console & RBAC Tests
# ==============================================================================


@pytest.mark.anyio
async def test_telegram_enrollment_commands_and_rbac_boundaries() -> None:
    rbac = AtlasRBACManager()
    audit = MockAuditLogger()
    store = AtlasOperationsStore()
    router = AtlasRouter(rbac, audit, store, environment="PAPER")

    founder = AtlasUser(
        user_id=uuid4(),
        telegram_id="1001",
        username="jay_founder",
        display_name="Jay (Founder)",
        role=AtlasRole.SUPER_ADMIN,
    )
    trader = AtlasUser(
        user_id=uuid4(),
        telegram_id="1002",
        username="junior_trader",
        display_name="Junior Trader",
        role=AtlasRole.TRADER,
    )
    risk_manager = AtlasUser(
        user_id=uuid4(),
        telegram_id="1003",
        username="risk_officer",
        display_name="Risk Officer",
        role=AtlasRole.RISK_MANAGER,
    )
    rbac.register_user(founder)
    rbac.register_user(trader)
    rbac.register_user(risk_manager)

    card = _make_candidate_card("strat_test_01")
    store.add_candidate_card(card)

    # 1. Founder reviews strategy candidate
    review_resp = await router.handle_message("1001", "/review_strategy strat_test_01")
    assert "ALPHA FACTORY STRATEGY REVIEW" in review_resp.text
    assert "strat_test_01" in review_resp.text
    assert "2.15" in review_resp.text  # Sharpe
    assert "VERIFIED (KMS)" in review_resp.text
    assert review_resp.reply_markup is not None

    # 2. Trader role forbidden from enrolling strategy
    trader_enroll_resp = await router.handle_message("1002", "/enroll strat_test_01")
    assert (
        "access denied" in trader_enroll_resp.text.lower()
        or "not permitted" in trader_enroll_resp.text.lower()
    )

    # 3. Risk Manager role forbidden from enrolling strategy (Super Admin / Admin only)
    rm_enroll_resp = await router.handle_message("1003", "/enroll strat_test_01")
    assert (
        "access denied" in rm_enroll_resp.text.lower()
        or "not allowed" in rm_enroll_resp.text.lower()
    )

    # 4. Founder successfully enrolls strategy
    founder_enroll_resp = await router.handle_message("1001", "/enroll strat_test_01")
    assert "STRATEGY ENROLLED TO PAPER TRADING" in founder_enroll_resp.text
    assert "strat_test_01" in founder_enroll_resp.text
    assert "OOS_VALIDATED ➔ PAPER" in founder_enroll_resp.text
    assert store.enrolled_strategies["strat_test_01"]["status"] == "ACTIVE"

    # 5. Review callback navigation
    cb_review_resp = await router.handle_callback(
        "1001", "review:strat_test_01", callback_id="cb_001"
    )
    assert "ALPHA FACTORY STRATEGY REVIEW" in cb_review_resp.text

    # 6. Rejection workflow: Founder rejects second candidate
    card2 = _make_candidate_card("strat_test_02")
    store.add_candidate_card(card2)
    reject_resp = await router.handle_message("1001", "/reject strat_test_02")
    assert "STRATEGY CANDIDATE REJECTED" in reject_resp.text
    assert "strat_test_02" in store.rejected_strategies

    # Attempting to enroll a rejected strategy fails
    re_enroll_resp = await router.handle_message("1001", "/enroll strat_test_02")
    assert "was rejected" in re_enroll_resp.text


# ==============================================================================
# 2. Authoritative Drift Policy (ADR-27) Tests
# ==============================================================================


def test_adr27_drift_tracking_decay_and_drawdown_triggers() -> None:
    engine = ExecutionDriftEngine(
        config=DriftThresholdConfig(
            max_tracking_error_sigma=Decimal("2.5"),
            max_strategy_drawdown_pct=Decimal("0.06"),
            min_observations=5,
        )
    )

    expectations = BacktestExpectation(
        strategy_id="strat_drift_test",
        mean_slippage_bps=Decimal("2.0"),
        expected_sharpe_ratio=Decimal("2.0"),
        min_sharpe_ci95=Decimal("1.0"),
    )
    account_id = uuid4()

    # 1. Healthy forward metrics
    healthy_metrics = ObservedPaperMetrics(
        total_orders=10,
        filled_orders=10,
        mean_slippage_bps=Decimal("2.1"),
        mean_spread_bps=Decimal("4.8"),
        fill_rate=Decimal("0.99"),
        mean_holding_time_seconds=Decimal("3500.0"),
        realized_sharpe_ratio=Decimal("1.95"),
        max_drawdown_pct=Decimal("0.02"),
        tracking_error_sigma=Decimal("0.5"),
    )
    rep_healthy = engine.evaluate(expectations, healthy_metrics, account_id)
    assert rep_healthy.status == DriftStatus.HEALTHY
    assert len(rep_healthy.breached_metrics) == 0

    # 2. Tracking Error Decay > 2.5 sigma triggers DRIFT_DETECTED
    tracking_drift_metrics = ObservedPaperMetrics(
        total_orders=10,
        filled_orders=10,
        mean_slippage_bps=Decimal("2.1"),
        mean_spread_bps=Decimal("4.8"),
        fill_rate=Decimal("0.99"),
        mean_holding_time_seconds=Decimal("3500.0"),
        realized_sharpe_ratio=Decimal("1.95"),
        max_drawdown_pct=Decimal("0.02"),
        tracking_error_sigma=Decimal("2.8"),  # > 2.5 sigma
    )
    rep_tracking = engine.evaluate(expectations, tracking_drift_metrics, account_id)
    assert rep_tracking.status == DriftStatus.DRIFT_DETECTED
    breached_types = [b.metric for b in rep_tracking.breached_metrics]
    assert DriftMetricType.TRACKING_ERROR in breached_types

    # 3. Strategy Drawdown >= 6.0% triggers IMMEDIATE suspension even with low observations
    drawdown_drift_metrics = ObservedPaperMetrics(
        total_orders=2,  # Fewer than min_observations (5)
        filled_orders=2,
        mean_slippage_bps=Decimal("2.0"),
        mean_spread_bps=Decimal("4.8"),
        fill_rate=Decimal("0.99"),
        mean_holding_time_seconds=Decimal("3500.0"),
        realized_sharpe_ratio=Decimal("0.5"),
        max_drawdown_pct=Decimal("0.065"),  # 6.5% DD >= 6.0% limit
        tracking_error_sigma=Decimal("0.8"),
    )
    rep_dd = engine.evaluate(expectations, drawdown_drift_metrics, account_id)
    # Must immediately trigger DRIFT_DETECTED (not WARNING) on critical drawdown breach
    assert rep_dd.status == DriftStatus.DRIFT_DETECTED
    breached_types_dd = [b.metric for b in rep_dd.breached_metrics]
    assert DriftMetricType.DRAWDOWN in breached_types_dd


# ==============================================================================
# 3. Paper Pipeline Execution & FORTRESS Risk Firewall Invariant
# ==============================================================================


@pytest.mark.anyio
async def test_paper_pipeline_suspension_halts_execution() -> None:
    account_id = uuid4()
    strategy_id = "strat_suspended_test"
    instrument_id = uuid4()
    adapter = SimulatedPaperAdapter()

    # Mock enrollment gate that reports strategy as suspended (not active)
    mock_gate = MagicMock(spec=PaperEnrollmentGate)
    mock_gate.is_enrolled.return_value = False

    pipeline = PaperTradingPipeline(
        account_id=account_id,
        strategy_id=strategy_id,
        instrument_id=instrument_id,
        symbol="BTCUSD",
        adapter=adapter,
        enrollment_gate=mock_gate,
        strategy_signal_fn=lambda candles: TradeSignal(side=OrderSide.BUY, quantity=Decimal("1.0")),
    )

    base_dt = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    candle = NormalizedCandle(
        instrument_id=instrument_id,
        specification_id=uuid4(),
        source_id=uuid4(),
        mapping_id=uuid4(),
        run_id=uuid4(),
        timeframe=Timeframe.M1,
        bar_start_ns=int(base_dt.timestamp() * 1e9),
        bar_end_ns=int((base_dt + timedelta(minutes=1)).timestamp() * 1e9),
        open=Decimal("50000"),
        high=Decimal("50100"),
        low=Decimal("49900"),
        close=Decimal("50050"),
        volume=Decimal("10"),
        volume_unit=VolumeUnit.BASE,
        availability_time=base_dt + timedelta(minutes=1),
        ingestion_time=base_dt + timedelta(minutes=1),
    )
    quote = NormalizedL1Quote(
        instrument_id=instrument_id,
        source="coinbase",
        bid=Decimal("50040"),
        ask=Decimal("50060"),
        bid_size=Decimal("5"),
        ask_size=Decimal("5"),
        sequence=candle.bar_start_ns,
        event_time_ns=candle.bar_start_ns,
        received_time_ns=candle.bar_start_ns,
    )

    # When strategy is suspended under ADR-27, pipeline reports SUSPENDED and blocks execution
    report = await pipeline.step_candle(candle, quote)
    assert report.risk_verdict == "SUSPENDED"
    assert len(adapter._orders) == 0  # Zero broker orders placed


@pytest.mark.anyio
async def test_fortress_pre_trade_firewall_blocks_excessive_risk() -> None:
    account_id = uuid4()
    strategy_id = "strat_fortress_test"
    instrument_id = uuid4()
    adapter = SimulatedPaperAdapter()

    mock_gate = MagicMock(spec=PaperEnrollmentGate)
    mock_gate.is_enrolled.return_value = True

    # Policy with tight maximum order notional limit ($1,000)
    strict_policy = FortressPolicyConfig(
        max_order_notional=Decimal("1000.00"),
    )

    pipeline = PaperTradingPipeline(
        account_id=account_id,
        strategy_id=strategy_id,
        instrument_id=instrument_id,
        symbol="BTCUSD",
        adapter=adapter,
        enrollment_gate=mock_gate,
        policy_config=strict_policy,
        # Strategy attempts to buy 1.0 BTC at $50,000 = $50,000 notional > $1,000 limit
        strategy_signal_fn=lambda candles: TradeSignal(side=OrderSide.BUY, quantity=Decimal("1.0")),
    )

    base_dt = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    candle = NormalizedCandle(
        instrument_id=instrument_id,
        specification_id=uuid4(),
        source_id=uuid4(),
        mapping_id=uuid4(),
        run_id=uuid4(),
        timeframe=Timeframe.M1,
        bar_start_ns=int(base_dt.timestamp() * 1e9),
        bar_end_ns=int((base_dt + timedelta(minutes=1)).timestamp() * 1e9),
        open=Decimal("50000"),
        high=Decimal("50100"),
        low=Decimal("49900"),
        close=Decimal("50050"),
        volume=Decimal("10"),
        volume_unit=VolumeUnit.BASE,
        availability_time=base_dt + timedelta(minutes=1),
        ingestion_time=base_dt + timedelta(minutes=1),
    )
    quote = NormalizedL1Quote(
        instrument_id=instrument_id,
        source="coinbase",
        bid=Decimal("50040"),
        ask=Decimal("50060"),
        bid_size=Decimal("5"),
        ask_size=Decimal("5"),
        sequence=candle.bar_start_ns,
        event_time_ns=candle.bar_start_ns,
        received_time_ns=candle.bar_start_ns,
    )

    # FORTRESS must intercept and REJECT the order intent
    report = await pipeline.step_candle(candle, quote)
    assert report.risk_verdict.startswith("REJECT_")
    assert len(adapter._orders) == 0  # Zero broker orders reach execution


def test_research_boundary_isolation_and_unpromoted_enrollment_rejection() -> None:
    # 1. AST Research Boundary Integrity (zero execution/broker/trading imports from research)
    from quantara.research.boundary import assert_boundary_integrity

    assert_boundary_integrity()  # Must not raise RuntimeError

    # 2. PaperEnrollmentGate rejects unpromoted/unvalidated strategy
    mock_conn = MagicMock()
    mock_conn.execute.return_value.fetchone.return_value = None  # Strategy not found in registry

    gate = PaperEnrollmentGate(engine=MagicMock())
    with pytest.raises(ValueError, match="is not in registry.promoted_strategies or OOS_VALIDATED"):
        gate.enroll_strategy(
            strategy_id="unpromoted_draft_strat",
            account_id=uuid4(),
            policy_config=FortressPolicyConfig(),
            connection=mock_conn,
        )
