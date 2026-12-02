"""Adversarial failure injection and hardening drills for Phase 6 (Milestone M9).

Drills executed:
1. Indeterminate broker network timeout / socket drop engages UNKNOWN risk freeze and active recon.
2. Market data sequence gap and staleness trigger fail-closed pre-trade risk rejections.
3. Order intent idempotency replay attack blocked at gateway boundary.
4. AI lockout from risk parameter mutation and formal founder-only kill switch hierarchy.
5. Cross-schema PostgreSQL penetration blocked across judge, lab, and trade roles.
6. Append-only PostgreSQL triggers block UPDATE/DELETE tampering on execution audit tables.
7. Automated execution drift suspension halts pipeline and verifies manual founder reactivation.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from quantara.cerberus.adapters.coinbase import CoinbaseSandboxAdapter, MockHttpTransport
from quantara.cerberus.adapters.protocol import BrokerOrderState
from quantara.cerberus.adapters.simulated import SimulatedPaperAdapter
from quantara.cerberus.gateway import CerberusGateway
from quantara.cerberus.types import (
    CerberusOrderRecord,
    IdempotencyDuplicateError,
    OrderExecutionState,
    UnknownStateRiskFreezeError,
)
from quantara.chronos.sequencing import SequenceGuard
from quantara.chronos.types import (
    DataQualityStatus,
    MarketState,
    NormalizedL1Quote,
    StreamMessage,
)
from quantara.fortress.engine import FortressRiskEngine
from quantara.fortress.kill_switch import KillSwitchManager
from quantara.fortress.types import (
    AccountRiskSnapshot,
    ApprovedOrderIntent,
    FortressPolicyConfig,
    KillSwitchState,
    OrderIntent,
    OrderSide,
    OrderType,
    RiskDecisionVerdict,
    RiskRejectionReason,
    TimeInForce,
)
from quantara.market_data import NormalizedCandle, Timeframe, VolumeUnit
from quantara.trading import (
    BacktestExpectation,
    CausalExecutionRecord,
    DriftStatus,
    ExecutionDriftEngine,
    ObservedPaperMetrics,
    PaperEnrollmentGate,
    PaperTradingPipeline,
    SQLAlchemyExecutionJournal,
)


@pytest.fixture
def trade_db_engine() -> Iterator[Engine]:
    """Engine connected as quantara_trade role."""
    base_url = os.environ.get("QUANTARA_TEST_DATABASE_URL")
    if not base_url:
        pytest.skip("PostgreSQL test URLs not set")
    url = make_url(base_url)
    trade_url = url.set(
        username="quantara_trade",
        password=os.environ.get("QUANTARA_TRADE_PASSWORD", "trade_only_dev_pwd_rotate_in_prod"),
    )
    engine = create_engine(trade_url)
    yield engine
    engine.dispose()


@pytest.fixture
def migrator_engine() -> Iterator[Engine]:
    """Engine connected as quantara_migrator role."""
    migrator_url = os.environ.get("QUANTARA_TEST_MIGRATION_URL")
    if not migrator_url:
        pytest.skip("PostgreSQL test URLs not set")
    engine = create_engine(migrator_url)
    yield engine
    engine.dispose()


@pytest.fixture
def judge_engine() -> Iterator[Engine]:
    """Engine connected as quantara_judge role."""
    base_url = os.environ.get("QUANTARA_TEST_DATABASE_URL")
    if not base_url:
        pytest.skip("PostgreSQL test URLs not set")
    url = make_url(base_url)
    judge_url = url.set(
        username="quantara_judge",
        password=os.environ.get("QUANTARA_JUDGE_PASSWORD", "judge_only_dev_pwd_rotate_in_prod"),
    )
    engine = create_engine(judge_url)
    yield engine
    engine.dispose()


@pytest.fixture
def lab_engine() -> Iterator[Engine]:
    """Engine connected as quantara_lab role."""
    base_url = os.environ.get("QUANTARA_TEST_DATABASE_URL")
    if not base_url:
        pytest.skip("PostgreSQL test URLs not set")
    url = make_url(base_url)
    lab_url = url.set(
        username="quantara_lab",
        password=os.environ.get("QUANTARA_LAB_PASSWORD", "lab_only_dev_pwd_rotate_in_prod"),
    )
    engine = create_engine(lab_url)
    yield engine
    engine.dispose()


def _make_sample_candle_and_quote(
    bar_index: int,
    base_price: Decimal,
    instrument_id: UUID,
) -> tuple[NormalizedCandle, NormalizedL1Quote]:
    dt = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=bar_index)
    bar_start_ns = int(dt.timestamp() * 1e9)
    bar_end_ns = bar_start_ns + 60_000_000_000

    candle = NormalizedCandle(
        instrument_id=instrument_id,
        specification_id=uuid4(),
        source_id=uuid4(),
        mapping_id=uuid4(),
        run_id=uuid4(),
        timeframe=Timeframe.M1,
        bar_start_ns=bar_start_ns,
        bar_end_ns=bar_end_ns,
        open=base_price,
        high=base_price + Decimal("0.50"),
        low=base_price - Decimal("0.50"),
        close=base_price + Decimal("0.10"),
        volume=Decimal("100.0"),
        volume_unit=VolumeUnit.BASE,
        availability_time=dt + timedelta(minutes=1),
        ingestion_time=dt + timedelta(minutes=1),
    )

    quote = NormalizedL1Quote(
        instrument_id=instrument_id,
        source="coinbase",
        sequence=bar_start_ns,
        event_time_ns=bar_start_ns,
        bid=base_price,
        ask=base_price + Decimal("0.20"),
        bid_size=Decimal("50.0"),
        ask_size=Decimal("50.0"),
        received_time_ns=bar_start_ns,
    )
    return candle, quote


def _make_sample_order_intent(
    strategy_id: UUID,
    account_id: UUID,
    instrument_id: UUID,
    bar_start_ns: int = 1767225600000000000,
    side: OrderSide = OrderSide.BUY,
    qty: Decimal = Decimal("1.0"),
) -> OrderIntent:
    return OrderIntent.create(
        intent_id=uuid4(),
        strategy_id=strategy_id,
        strategy_version="v1.0.0",
        account_id=account_id,
        instrument_id=instrument_id,
        side=side,
        order_type=OrderType.MARKET,
        quantity=qty,
        limit_price=None,
        time_in_force=TimeInForce.IOC,
        signal_timestamp=datetime.now(UTC),
        market_state_id="ms_test_drill",
        feature_context_version="fc_v1",
        bar_start_ns=bar_start_ns,
    )


class TestMilestoneM9FailureDrills:
    """Hardening and adversarial drill suite for Phase 6 (Milestone M9)."""

    @pytest.mark.anyio
    async def test_drill_1_indeterminate_network_timeout_causes_risk_freeze(self) -> None:
        """Drill 1: Broker timeout flags UNKNOWN state, freezing gateway until out-of-band recon."""
        gateway = CerberusGateway()
        transport = MockHttpTransport()
        transport.raise_timeout_on_paths.add("/orders")
        adapter = CoinbaseSandboxAdapter(transport=transport)

        strat_id = uuid4()
        acc_id = uuid4()
        inst_id = uuid4()

        intent1 = _make_sample_order_intent(strat_id, acc_id, inst_id, bar_start_ns=1000)
        approved1 = ApprovedOrderIntent.stamp(intent1, uuid4(), "fortress.v1.0")

        # 1. Register & Submit
        record1 = gateway.register_intent(approved1)
        gateway.mark_submitted(record1.order_id)

        # 2. Broker timeout maps to UNKNOWN
        ack = await adapter.submit_order(approved1)
        assert ack.state == BrokerOrderState.UNKNOWN

        gateway.flag_unknown_state(record1.order_id, reason="Timeout on /orders")
        assert gateway.has_unknown_risk_freeze is True
        assert record1.current_state == OrderExecutionState.UNKNOWN

        # 3. Subsequent order attempt blocked fail-closed under risk freeze
        intent2 = _make_sample_order_intent(strat_id, acc_id, inst_id, bar_start_ns=2000)
        approved2 = ApprovedOrderIntent.stamp(intent2, uuid4(), "fortress.v1.0")
        with pytest.raises(UnknownStateRiskFreezeError):
            gateway.register_intent(approved2)

        # 4. Out-of-band reconciliation resolves order
        recon_event = gateway.reconcile_unknown_order(
            order_id=record1.order_id,
            broker_found=True,
            resolved_broker_state=OrderExecutionState.FILLED,
            broker_order_id="cb_resolved_123",
        )
        assert recon_event.broker_found is True
        assert recon_event.resolved_state == OrderExecutionState.FILLED
        assert gateway.has_unknown_risk_freeze is False
        assert record1.current_state == OrderExecutionState.FILLED

        # 5. Gateway unfreezes: subsequent intent succeeds
        record2 = gateway.register_intent(approved2)
        assert record2.current_state == OrderExecutionState.RISK_VALIDATED

    def test_drill_2_duplicate_and_gap_market_data_fail_closed(self) -> None:
        """Drill 2: CHRONOS detects gaps/duplicates, FORTRESS blocks degraded/stale data."""
        guard = SequenceGuard()
        inst_id = uuid4()

        # Pristine sequence
        msg1 = StreamMessage(
            source="coinbase",
            channel="ticker",
            sequence=100,
            received_time_ns=1000,
            raw_payload="{}",
            client_received_at=datetime.now(UTC),
        )
        res1 = guard.check_and_update(msg1)
        assert res1.is_valid is True
        assert res1.quality_status == DataQualityStatus.PRISTINE

        # Duplicate sequence
        res_dup = guard.check_and_update(msg1)
        assert res_dup.is_duplicate is True
        assert res_dup.quality_status == DataQualityStatus.DEGRADED

        # Sequence gap (100 -> 105)
        msg_gap = StreamMessage(
            source="coinbase",
            channel="ticker",
            sequence=105,
            received_time_ns=1005,
            raw_payload="{}",
            client_received_at=datetime.now(UTC),
        )
        res_gap = guard.check_and_update(msg_gap)
        assert res_gap.is_gap is True
        assert res_gap.gap_size == 4
        assert res_gap.quality_status == DataQualityStatus.GAP_DETECTED

        # FORTRESS evaluates intent against degraded market state
        risk_engine = FortressRiskEngine()
        intent = _make_sample_order_intent(uuid4(), uuid4(), inst_id)
        account = AccountRiskSnapshot(
            equity=Decimal("10000.00"),
            balance=Decimal("10000.00"),
            available_margin=Decimal("10000.00"),
            peak_equity=Decimal("10000.00"),
            daily_starting_equity=Decimal("10000.00"),
            gross_exposure=Decimal("0.0"),
            net_exposure=Decimal("0.0"),
        )
        degraded_state = MarketState.create(
            instrument_id=inst_id,
            source="coinbase",
            event_timestamp_ns=1000,
            received_timestamp_ns=1000,
            sequence_number=105,
            best_bid=Decimal("100.00"),
            best_ask=Decimal("100.20"),
            best_bid_size=Decimal("10.0"),
            best_ask_size=Decimal("10.0"),
            data_quality=DataQualityStatus.DEGRADED,
        )
        eval_degraded = risk_engine.evaluate_intent(intent, account, degraded_state)
        assert eval_degraded.verdict == RiskDecisionVerdict.REJECT
        assert eval_degraded.reason == RiskRejectionReason.DATA_QUALITY_DEGRADED

        # FORTRESS evaluates intent against stale market data (> 2.0s tolerance)
        stale_state = MarketState.create(
            instrument_id=inst_id,
            source="coinbase",
            event_timestamp_ns=1000,
            received_timestamp_ns=1000,
            sequence_number=106,
            best_bid=Decimal("100.00"),
            best_ask=Decimal("100.20"),
            best_bid_size=Decimal("10.0"),
            best_ask_size=Decimal("10.0"),
            freshness_ns=3_000_000_000,  # 3.0 seconds
        )
        eval_stale = risk_engine.evaluate_intent(intent, account, stale_state)
        assert eval_stale.verdict == RiskDecisionVerdict.REJECT
        assert eval_stale.reason == RiskRejectionReason.STALE_MARKET_DATA

    def test_drill_3_duplicate_intent_idempotency_replay_blocked(self) -> None:
        """Drill 3: Replay attack with duplicate idempotency key rejected at gateway."""
        gateway = CerberusGateway()
        strat_id = uuid4()
        acc_id = uuid4()
        inst_id = uuid4()

        intent1 = _make_sample_order_intent(strat_id, acc_id, inst_id, bar_start_ns=5000)
        approved1 = ApprovedOrderIntent.stamp(intent1, uuid4(), "fortress.v1.0")

        # First submission succeeds
        record1 = gateway.register_intent(approved1)
        assert record1.current_state == OrderExecutionState.RISK_VALIDATED

        # Replay attempt with identical idempotency key fails closed
        intent_replay = _make_sample_order_intent(strat_id, acc_id, inst_id, bar_start_ns=5000)
        approved_replay = ApprovedOrderIntent.stamp(intent_replay, uuid4(), "fortress.v1.0")
        assert intent_replay.idempotency_key == intent1.idempotency_key

        with pytest.raises(IdempotencyDuplicateError):
            gateway.register_intent(approved_replay)

    def test_drill_4_ai_lockout_and_kill_switch_hierarchy(self) -> None:
        """Drill 4: AI locked out from altering risk limits and kill-switch hierarchy."""
        # 1. FortressPolicyConfig immutability
        config = FortressPolicyConfig(max_drawdown_pct=Decimal("0.10"))
        with pytest.raises((FrozenInstanceError, AttributeError)):
            config.max_drawdown_pct = Decimal("0.50")  # type: ignore[misc]

        # 2. AI agent escalation blocked
        ks = KillSwitchManager()
        with pytest.raises(PermissionError, match="AI agents are strictly locked out"):
            ks.trigger_escalation(
                target_state=KillSwitchState.EMERGENCY_STOP,
                triggered_by="omniroute_ai_discovery_agent",
                reason="Adversarial prompt injection",
            )

        # 3. Unauthorized recovery blocked
        ks.trigger_escalation(
            target_state=KillSwitchState.EMERGENCY_STOP,
            triggered_by="system_hardware_monitor",
            reason="Thermal anomaly",
        )
        assert ks.current_state.value == KillSwitchState.EMERGENCY_STOP.value

        with pytest.raises(PermissionError, match="Only Founder JAY"):
            ks.founder_override_recovery(
                to_state=KillSwitchState.NORMAL,
                authorized_by="malicious_user",
                reason="Unauthorized reset attempt",
            )

        # 4. Founder recovery succeeds
        ks.founder_override_recovery(
            to_state=KillSwitchState.NORMAL,
            authorized_by="JAY",
            reason="Founder verified operational normalcy",
        )
        assert ks.current_state.value == KillSwitchState.NORMAL.value

    def test_drill_5_cross_schema_role_isolation_penetration_blocked(
        self,
        judge_engine: Engine,
        lab_engine: Engine,
        trade_db_engine: Engine,
    ) -> None:
        """Drill 5: Cross-schema queries rejected at PostgreSQL permission boundary (ADR-23)."""
        # quantara_judge cannot access trading schema
        with pytest.raises(DBAPIError) as exc_judge, judge_engine.connect() as conn:
            conn.execute(text("SELECT * FROM trading.active_orders LIMIT 1"))
        assert "permission denied for schema trading" in str(exc_judge.value).lower()

        # quantara_lab cannot access trading schema
        with pytest.raises(DBAPIError) as exc_lab, lab_engine.connect() as conn:
            conn.execute(text("SELECT * FROM trading.paper_positions LIMIT 1"))
        assert "permission denied for schema trading" in str(exc_lab.value).lower()

        # quantara_trade cannot access experiments schema
        with pytest.raises(DBAPIError) as exc_trade, trade_db_engine.connect() as conn:
            conn.execute(
                text(
                    "INSERT INTO experiments.runs (run_id, hypothesis_id) "
                    "VALUES (gen_random_uuid(), gen_random_uuid())"
                )
            )
        assert "permission denied for schema experiments" in str(exc_trade.value).lower()

    def test_drill_6_append_only_immutability_triggers_block_tampering(
        self, trade_db_engine: Engine, migrator_engine: Engine
    ) -> None:
        """Drill 6: Dual-layer protection: zero UPDATE grants + append-only trigger."""
        journal = SQLAlchemyExecutionJournal(trade_db_engine)
        acc_id = uuid4()
        journal.create_paper_account(acc_id, f"audit_drill_{acc_id.hex[:8]}", Decimal("100000.00"))

        # Setup active order, order event, and execution row
        order_intent = _make_sample_order_intent(uuid4(), acc_id, uuid4())
        approved = ApprovedOrderIntent.stamp(order_intent, uuid4(), "fortress.v1.0")
        record = CerberusOrderRecord(
            order_id=uuid4(),
            approved_intent=approved,
            client_order_id=f"coi_{uuid4().hex[:8]}",
            current_state=OrderExecutionState.SUBMITTED,
        )
        journal.record_order(record, acc_id, "drill6_strat", order_intent.instrument_id)
        journal.record_state_transition(
            record.order_id,
            OrderExecutionState.CREATED.value,
            OrderExecutionState.SUBMITTED.value,
            "Drill 6 initial transition",
        )
        fill = CausalExecutionRecord(
            fill_id=uuid4(),
            order_id=record.order_id,
            client_order_id=record.client_order_id,
            broker_fill_id=f"bfi_{uuid4().hex[:8]}",
            market_state_id="ms_d6",
            feature_context_version="1.0.0",
            intent_id=order_intent.intent_id,
            risk_evaluation_id=approved.evaluation_id,
            fill_price=Decimal("100.00"),
            fill_quantity=Decimal("1.0"),
            fee=Decimal("0.10"),
            fee_currency="USD",
            filled_at=datetime.now(UTC),
        )
        journal.record_execution(fill)

        recon_id = journal.record_reconciliation_event(
            order_id=record.order_id,
            client_order_id=record.client_order_id,
            discrepancy_type="DRILL_CHECK",
            resolved=False,
            notes="Audit tampering test",
        )

        # 1. Layer 1: quantara_trade has no UPDATE privilege
        with (
            pytest.raises(DBAPIError, match="permission denied"),
            trade_db_engine.begin() as conn,
        ):
            conn.execute(
                text(
                    "UPDATE trading.reconciliation_events SET resolved = TRUE "
                    "WHERE reconciliation_id = :rid"
                ),
                {"rid": recon_id},
            )

        # Layer 2: trigger strictly append-only blocks even privileged migrator
        with (
            pytest.raises(DBAPIError, match="strictly append-only"),
            migrator_engine.begin() as conn,
        ):
            conn.execute(
                text(
                    "UPDATE trading.reconciliation_events SET resolved = TRUE "
                    "WHERE reconciliation_id = :rid"
                ),
                {"rid": recon_id},
            )

        # 2. Tampering with order_events blocked by trigger
        with (
            pytest.raises(DBAPIError, match="strictly append-only"),
            migrator_engine.begin() as conn,
        ):
            conn.execute(
                text("DELETE FROM trading.order_events WHERE order_id = :oid"),
                {"oid": record.order_id},
            )

        # 3. Tampering with executions blocked by trigger
        with (
            pytest.raises(DBAPIError, match="strictly append-only"),
            migrator_engine.begin() as conn,
        ):
            conn.execute(
                text("UPDATE trading.executions SET fill_price = 1000000.00 WHERE fill_id = :fid"),
                {"fid": fill.fill_id},
            )

    @pytest.mark.anyio
    async def test_drill_7_execution_drift_suspension_halts_trading(
        self, trade_db_engine: Engine, migrator_engine: Engine
    ) -> None:
        """Drill 7: Drift breach suspends strategy; pipeline halts until Founder resets."""
        journal = SQLAlchemyExecutionJournal(trade_db_engine)
        gate = PaperEnrollmentGate(trade_db_engine)

        acc_id = uuid4()
        journal.create_paper_account(acc_id, f"drift_d7_{acc_id.hex[:8]}", Decimal("50000.00"))
        strat_id = f"drift_d7_strat_{uuid4().hex[:8]}"

        with migrator_engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO registry.promoted_strategies (
                        strategy_id, structure_hash, spec_json, promoted_by, validation_scope
                    ) VALUES (
                        :strat_id, 'hash_d7', '{"type": "ema_cross"}', 'JUDGE', '{"tier": "oos"}'
                    )
                    """
                ),
                {"strat_id": strat_id},
            )

        policy = FortressPolicyConfig()
        gate.enroll_strategy(strat_id, acc_id, policy)
        assert gate.is_enrolled(strat_id, acc_id) is True

        # Run drift engine with severe slippage (3.5 sigma > 2.0 sigma limit)
        engine = ExecutionDriftEngine()
        expectations = BacktestExpectation(
            strategy_id=strat_id,
            mean_slippage_bps=Decimal("2.0"),
            std_slippage_bps=Decimal("0.5"),
        )
        observed = ObservedPaperMetrics(
            total_orders=10,
            filled_orders=10,
            mean_slippage_bps=Decimal("3.8"),  # 3.6 sigma breach
            mean_spread_bps=Decimal("5.0"),
            fill_rate=Decimal("1.0"),
            mean_holding_time_seconds=Decimal("3600.0"),
            realized_sharpe_ratio=Decimal("2.0"),
            realized_pnl=Decimal("0.0"),
        )

        report = engine.evaluate_and_enforce(
            expectations=expectations,
            observed=observed,
            account_id=acc_id,
            enrollment_gate=gate,
            journal=journal,
        )
        assert report.status == DriftStatus.SUSPENDED
        assert report.is_suspended is True
        assert gate.is_enrolled(strat_id, acc_id) is False

        # Forward pipeline receives signal: immediately halts without dispatch
        instrument_id = uuid4()
        adapter = SimulatedPaperAdapter()

        def _signal_buy(candles: list[NormalizedCandle]) -> tuple[OrderSide, Decimal] | None:
            return (OrderSide.BUY, Decimal("1.0"))

        pipeline = PaperTradingPipeline(
            account_id=acc_id,
            strategy_id=strat_id,
            instrument_id=instrument_id,
            symbol="BTC",
            adapter=adapter,
            journal=journal,
            enrollment_gate=gate,
            strategy_signal_fn=_signal_buy,
            initial_cash=Decimal("50000.00"),
        )

        candle, quote = _make_sample_candle_and_quote(1, Decimal("100.00"), instrument_id)
        step_rep = await pipeline.step_candle(candle, quote)

        assert step_rep.risk_verdict == "SUSPENDED"
        assert step_rep.order_id is None
        assert "suspended" in step_rep.notes.lower()
        assert len(pipeline.gateway._orders_by_id) == 0

        # Founder manual reactivation recovers pipeline
        gate.reactivate_strategy(strat_id, acc_id)
        assert gate.is_enrolled(strat_id, acc_id) is True

        candle2, quote2 = _make_sample_candle_and_quote(2, Decimal("101.00"), instrument_id)
        step_rep2 = await pipeline.step_candle(candle2, quote2)
        assert step_rep2.risk_verdict == "approve"
        assert step_rep2.order_id is not None
