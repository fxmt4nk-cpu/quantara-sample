"""Verification tests for Phase 6 Milestone M8 (Execution Drift Engine & Suspension Policy)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url

from quantara.cerberus.adapters.simulated import SimulatedPaperAdapter
from quantara.chronos.types import NormalizedL1Quote
from quantara.fortress.types import FortressPolicyConfig, OrderSide
from quantara.market_data import NormalizedCandle, Timeframe, VolumeUnit
from quantara.trading import (
    BacktestExpectation,
    DriftMetricType,
    DriftStatus,
    DriftThresholdConfig,
    ExecutionDriftEngine,
    ObservedPaperMetrics,
    PaperEnrollmentGate,
    PaperTelemetryMonitor,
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


class TestExecutionDriftEngine:
    """Test suite for execution drift monitoring and automated suspension (ADR-27)."""

    def test_nominal_execution_reports_healthy(self) -> None:
        """Paper metrics aligning with backtest expectations return HEALTHY status."""
        engine = ExecutionDriftEngine()
        expectations = BacktestExpectation(
            strategy_id="strat_nominal",
            mean_slippage_bps=Decimal("2.0"),
            std_slippage_bps=Decimal("1.0"),
            mean_spread_bps=Decimal("5.0"),
            std_spread_bps=Decimal("1.5"),
            expected_fill_rate=Decimal("0.95"),
            mean_holding_time_seconds=Decimal("1800.0"),
            expected_sharpe_ratio=Decimal("2.2"),
            min_sharpe_ci95=Decimal("1.2"),
        )
        observed = ObservedPaperMetrics(
            total_orders=20,
            filled_orders=19,
            mean_slippage_bps=Decimal("2.2"),  # +0.2 sigma < 2.0 sigma
            mean_spread_bps=Decimal("5.5"),  # +0.33 sigma < 2.5 sigma
            fill_rate=Decimal("0.95"),  # 0% drop
            mean_holding_time_seconds=Decimal("1900.0"),  # ~5.5% variance < 30%
            realized_sharpe_ratio=Decimal("2.1"),  # > 1.2
            realized_pnl=Decimal("1500.00"),
        )

        report = engine.evaluate(expectations, observed, uuid4())

        assert report.status == DriftStatus.HEALTHY
        assert len(report.breached_metrics) == 0
        assert report.is_suspended is False

    def test_slippage_drift_exceeds_two_sigma_triggers_drift(self) -> None:
        """Observed slippage diverging by > 2.0 sigma triggers DRIFT_DETECTED."""
        engine = ExecutionDriftEngine()
        expectations = BacktestExpectation(
            strategy_id="strat_slippage_drift",
            mean_slippage_bps=Decimal("2.0"),
            std_slippage_bps=Decimal("0.5"),  # 2.0 sigma = 1.0 bps -> threshold is 3.0 bps
        )
        observed = ObservedPaperMetrics(
            total_orders=10,
            filled_orders=10,
            mean_slippage_bps=Decimal("3.5"),  # Divergence = +1.5 / 0.5 = 3.0 sigma > 2.0 sigma
            mean_spread_bps=Decimal("5.0"),
            fill_rate=Decimal("1.0"),
            mean_holding_time_seconds=Decimal("3600.0"),
            realized_sharpe_ratio=Decimal("2.0"),
            realized_pnl=Decimal("0.0"),
        )

        report = engine.evaluate(expectations, observed, uuid4())

        assert report.status == DriftStatus.DRIFT_DETECTED
        assert any(
            m.metric == DriftMetricType.SLIPPAGE and m.breached for m in report.breached_metrics
        )

    def test_spread_drift_exceeds_two_point_five_sigma_triggers_drift(self) -> None:
        """Observed market spread diverging by > 2.5 sigma triggers DRIFT_DETECTED."""
        engine = ExecutionDriftEngine()
        expectations = BacktestExpectation(
            strategy_id="strat_spread_drift",
            mean_spread_bps=Decimal("5.0"),
            std_spread_bps=Decimal("1.0"),  # 2.5 sigma = 2.5 bps -> threshold is 7.5 bps
        )
        observed = ObservedPaperMetrics(
            total_orders=10,
            filled_orders=10,
            mean_slippage_bps=Decimal("2.0"),
            mean_spread_bps=Decimal("8.0"),  # Divergence = +3.0 / 1.0 = 3.0 sigma > 2.5 sigma
            fill_rate=Decimal("1.0"),
            mean_holding_time_seconds=Decimal("3600.0"),
            realized_sharpe_ratio=Decimal("2.0"),
            realized_pnl=Decimal("0.0"),
        )

        report = engine.evaluate(expectations, observed, uuid4())

        assert report.status == DriftStatus.DRIFT_DETECTED
        assert any(
            m.metric == DriftMetricType.SPREAD and m.breached for m in report.breached_metrics
        )

    def test_fill_rate_drop_exceeding_twenty_percent_triggers_drift(self) -> None:
        """Observed fill rate dropping > 20% relative to expected rate triggers DRIFT_DETECTED."""
        engine = ExecutionDriftEngine()
        expectations = BacktestExpectation(
            strategy_id="strat_fill_drift",
            expected_fill_rate=Decimal("1.0"),  # 20% drop limit -> fill rate < 0.80
        )
        observed = ObservedPaperMetrics(
            total_orders=10,
            filled_orders=7,
            mean_slippage_bps=Decimal("2.0"),
            mean_spread_bps=Decimal("5.0"),
            fill_rate=Decimal("0.70"),  # 30% drop > 20% limit
            mean_holding_time_seconds=Decimal("3600.0"),
            realized_sharpe_ratio=Decimal("2.0"),
            realized_pnl=Decimal("0.0"),
        )

        report = engine.evaluate(expectations, observed, uuid4())

        assert report.status == DriftStatus.DRIFT_DETECTED
        assert any(
            m.metric == DriftMetricType.FILL_RATE and m.breached for m in report.breached_metrics
        )

    def test_holding_time_variance_exceeding_thirty_percent_triggers_drift(self) -> None:
        """Holding time variance exceeding 30% triggers DRIFT_DETECTED."""
        engine = ExecutionDriftEngine()
        expectations = BacktestExpectation(
            strategy_id="strat_ht_drift",
            mean_holding_time_seconds=Decimal("1000.0"),  # 30% variance limit -> [700, 1300]
        )
        observed = ObservedPaperMetrics(
            total_orders=10,
            filled_orders=10,
            mean_slippage_bps=Decimal("2.0"),
            mean_spread_bps=Decimal("5.0"),
            fill_rate=Decimal("1.0"),
            mean_holding_time_seconds=Decimal("1500.0"),  # 50% variance > 30%
            realized_sharpe_ratio=Decimal("2.0"),
            realized_pnl=Decimal("0.0"),
        )

        report = engine.evaluate(expectations, observed, uuid4())

        assert report.status == DriftStatus.DRIFT_DETECTED
        assert any(
            m.metric == DriftMetricType.HOLDING_TIME and m.breached for m in report.breached_metrics
        )

    def test_sharpe_ci95_breach_triggers_drift(self) -> None:
        """Realized Sharpe ratio falling below lower 95% CI bound triggers DRIFT_DETECTED."""
        engine = ExecutionDriftEngine()
        expectations = BacktestExpectation(
            strategy_id="strat_sharpe_drift",
            expected_sharpe_ratio=Decimal("2.5"),
            min_sharpe_ci95=Decimal("1.2"),
        )
        observed = ObservedPaperMetrics(
            total_orders=10,
            filled_orders=10,
            mean_slippage_bps=Decimal("2.0"),
            mean_spread_bps=Decimal("5.0"),
            fill_rate=Decimal("1.0"),
            mean_holding_time_seconds=Decimal("3600.0"),
            realized_sharpe_ratio=Decimal("0.8"),  # 0.8 < 1.2
            realized_pnl=Decimal("0.0"),
        )

        report = engine.evaluate(expectations, observed, uuid4())

        assert report.status == DriftStatus.DRIFT_DETECTED
        assert any(
            m.metric == DriftMetricType.SHARPE_RATIO and m.breached for m in report.breached_metrics
        )

    def test_insufficient_sample_size_emits_warning_not_suspension(self) -> None:
        """Breach with fewer observations than min_observations results in WARNING."""
        engine = ExecutionDriftEngine(config=DriftThresholdConfig(min_observations=10))
        expectations = BacktestExpectation(
            strategy_id="strat_small_sample",
            mean_slippage_bps=Decimal("2.0"),
            std_slippage_bps=Decimal("0.5"),
        )
        observed = ObservedPaperMetrics(
            total_orders=3,
            filled_orders=3,  # 3 < 10 minimum
            mean_slippage_bps=Decimal("4.0"),  # 4.0 sigma breach
            mean_spread_bps=Decimal("5.0"),
            fill_rate=Decimal("1.0"),
            mean_holding_time_seconds=Decimal("3600.0"),
            realized_sharpe_ratio=Decimal("2.0"),
            realized_pnl=Decimal("0.0"),
        )

        report = engine.evaluate(expectations, observed, uuid4())

        assert report.status == DriftStatus.WARNING
        assert "sample size" in report.action_taken

    def test_evaluate_and_enforce_suspends_in_database(
        self, trade_db_engine: Engine, migrator_engine: Engine
    ) -> None:
        """Enforcing suspension marks active=FALSE in database and logs reconciliation event."""
        journal = SQLAlchemyExecutionJournal(trade_db_engine)
        gate = PaperEnrollmentGate(trade_db_engine)

        acc_id = uuid4()
        journal.create_paper_account(acc_id, f"drift_acc_{acc_id.hex[:8]}", Decimal("50000.00"))
        strat_id = f"drift_db_strat_{uuid4().hex[:8]}"

        # Promote in registry
        with migrator_engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO registry.promoted_strategies (
                        strategy_id, structure_hash, spec_json, promoted_by, validation_scope
                    ) VALUES (
                        :strat_id, 'hash_drift', '{"type": "ema_cross"}', 'JUDGE', '{"tier": "oos"}'
                    )
                    """
                ),
                {"strat_id": strat_id},
            )

        policy = FortressPolicyConfig()
        gate.enroll_strategy(strat_id, acc_id, policy)
        assert gate.is_enrolled(strat_id, acc_id) is True

        engine = ExecutionDriftEngine()
        expectations = BacktestExpectation(
            strategy_id=strat_id,
            mean_slippage_bps=Decimal("2.0"),
            std_slippage_bps=Decimal("0.5"),
        )
        # Severe slippage breach (3.0 sigma)
        observed = ObservedPaperMetrics(
            total_orders=10,
            filled_orders=10,
            mean_slippage_bps=Decimal("3.5"),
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

        # Database state: active = False
        assert gate.is_enrolled(strat_id, acc_id) is False

        # Founder manual reactivation
        gate.reactivate_strategy(strat_id, acc_id)
        assert gate.is_enrolled(strat_id, acc_id) is True

    @pytest.mark.anyio
    async def test_suspended_strategy_halts_forward_pipeline(
        self, trade_db_engine: Engine, migrator_engine: Engine
    ) -> None:
        """Suspended strategy in pipeline returns SUSPENDED and emits zero broker orders."""
        journal = SQLAlchemyExecutionJournal(trade_db_engine)
        gate = PaperEnrollmentGate(trade_db_engine)

        acc_id = uuid4()
        journal.create_paper_account(acc_id, f"halt_acc_{acc_id.hex[:8]}", Decimal("50000.00"))
        strat_id = f"halt_strat_{uuid4().hex[:8]}"

        with migrator_engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO registry.promoted_strategies (
                        strategy_id, structure_hash, spec_json, promoted_by, validation_scope
                    ) VALUES (
                        :strat_id, 'hash_halt', '{"type": "ema_cross"}', 'JUDGE', '{"tier": "oos"}'
                    )
                    """
                ),
                {"strat_id": strat_id},
            )

        policy = FortressPolicyConfig()
        gate.enroll_strategy(strat_id, acc_id, policy)

        # Manually suspend under ADR-27
        gate.suspend_strategy(strat_id, acc_id, reason="Drift threshold exceeded")
        assert gate.is_enrolled(strat_id, acc_id) is False

        instrument_id = uuid4()
        adapter = SimulatedPaperAdapter()

        def _always_buy(candles: list[NormalizedCandle]) -> tuple[OrderSide, Decimal] | None:
            return (OrderSide.BUY, Decimal("1.0"))

        pipeline = PaperTradingPipeline(
            account_id=acc_id,
            strategy_id=strat_id,
            instrument_id=instrument_id,
            symbol="BTC",
            adapter=adapter,
            journal=journal,
            enrollment_gate=gate,
            strategy_signal_fn=_always_buy,
        )

        candle, quote = _make_sample_candle_and_quote(1, Decimal("100.00"), instrument_id)
        report = await pipeline.step_candle(candle, quote)

        assert report.risk_verdict == "SUSPENDED"
        assert report.order_id is None
        assert "suspended" in report.notes.lower()
        assert len(pipeline.gateway._orders_by_id) == 0

    def test_pipeline_telemetry_monitor_snapshot(self) -> None:
        """PaperTelemetryMonitor records execution metrics and produces consolidated snapshot."""
        monitor = PaperTelemetryMonitor()

        from quantara.cerberus.adapters.protocol import BrokerOrderState
        from quantara.trading.pipeline import PipelineStepReport

        r1 = PipelineStepReport(
            timestamp=datetime.now(UTC),
            market_state_id="ms_1",
            feature_context_version="fc_v1",
            signal_emitted=True,
            risk_verdict="approve",
            order_id=uuid4(),
            client_order_id="ord_1",
            broker_state=BrokerOrderState.FILLED,
            fill_price=Decimal("100.50"),
            fill_quantity=Decimal("1.5"),
            reconciled=True,
        )
        r2 = PipelineStepReport(
            timestamp=datetime.now(UTC),
            market_state_id="ms_2",
            feature_context_version="fc_v1",
            signal_emitted=True,
            risk_verdict="reject",
            order_id=None,
            client_order_id=None,
            broker_state=None,
            fill_price=None,
            fill_quantity=None,
            reconciled=True,
            notes="Rejected by risk",
        )

        monitor.record_step(r1)
        monitor.record_step(r2)

        snapshot = monitor.take_snapshot(
            current_cash=Decimal("95000.00"),
            current_position_qty=Decimal("1.5"),
        )

        assert snapshot.total_bars == 2
        assert snapshot.signals_emitted == 2
        assert snapshot.orders_submitted == 1
        assert snapshot.orders_filled == 1
        assert snapshot.orders_rejected == 1
        assert snapshot.fill_rate == Decimal("1.0")
        assert snapshot.total_volume_traded == Decimal("1.5")
        assert snapshot.current_cash == Decimal("95000.00")
        assert snapshot.current_position_qty == Decimal("1.5")
        assert snapshot.reconciliation_healthy is True
        assert snapshot.drift_status == DriftStatus.HEALTHY
