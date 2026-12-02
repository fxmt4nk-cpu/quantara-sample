"""Verification tests for Phase 6 Milestone M7 (End-to-End Paper Trading Pipeline)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import make_url

from quantara.cerberus.adapters.simulated import (
    SimulatedExecutionConfig,
    SimulatedPaperAdapter,
)
from quantara.chronos.types import NormalizedL1Quote
from quantara.fortress.types import FortressPolicyConfig, OrderSide
from quantara.market_data import NormalizedCandle, Timeframe, VolumeUnit, _as_decimal
from quantara.trading import (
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


class TestPaperTradingPipelineE2E:
    """Verify End-to-End live forward paper trading pipeline execution."""

    @pytest.mark.anyio
    async def test_dogfood_baseline_strategy_e2e_run(
        self, trade_db_engine: Engine, migrator_engine: Engine
    ) -> None:
        """Run complete forward paper execution on dogfood trend-following signal."""
        journal = SQLAlchemyExecutionJournal(trade_db_engine)
        gate = PaperEnrollmentGate(trade_db_engine)

        acc_id = uuid4()
        journal.create_paper_account(acc_id, f"e2e_acc_{acc_id.hex[:8]}", Decimal("200000.00"))
        strat_id = f"promoted_dogfood_{uuid4().hex[:8]}"

        # Promote in registry
        from sqlalchemy import text

        with migrator_engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO trading.account_profiles (
                        account_id, account_name, account_type, broker_id,
                        currency, nominal_size, status
                    ) VALUES (
                        :acc_id, :acc_name, 'paper_research', 'simulated',
                        'USD', 200000.00, 'active'
                    ) ON CONFLICT (account_id) DO NOTHING
                    """
                ),
                {"acc_id": acc_id, "acc_name": f"e2e_acc_{acc_id.hex[:8]}"},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO registry.promoted_strategies (
                        strategy_id, structure_hash, spec_json,
                        promoted_by, validation_scope
                    ) VALUES (
                        :strat_id, 'hash_dogfood', '{"type": "ema_cross"}',
                        'JUDGE', '{"tier": "oos"}'
                    )
                    """
                ),
                {"strat_id": strat_id},
            )

        policy = FortressPolicyConfig(max_order_notional=Decimal("50000.00"))
        gate.enroll_strategy(strat_id, acc_id, policy)

        instrument_id = uuid4()
        adapter = SimulatedPaperAdapter(
            config=SimulatedExecutionConfig(default_base_currency="BTC")
        )
        adapter.set_market_quote(
            symbol="BTC",
            bid_price=Decimal("100.00"),
            ask_price=Decimal("100.20"),
            bar_volume=Decimal("500.0"),
            atr=Decimal("1.50"),
        )

        # Baseline Strategy Signal Fn: Buys on bar 2, sells on bar 4
        def _baseline_signal_fn(
            candles: list[NormalizedCandle],
        ) -> tuple[OrderSide, Decimal] | None:
            if len(candles) == 2:
                return (OrderSide.BUY, Decimal("1.0"))
            elif len(candles) == 4:
                return (OrderSide.SELL, Decimal("1.0"))
            return None

        pipeline = PaperTradingPipeline(
            account_id=acc_id,
            strategy_id=strat_id,
            instrument_id=instrument_id,
            symbol="BTC",
            adapter=adapter,
            journal=journal,
            policy_config=policy,
            strategy_signal_fn=_baseline_signal_fn,
            initial_cash=Decimal("200000.00"),
        )

        reports = []
        for i in range(5):
            price = Decimal("100.00") + Decimal(str(i * 2))
            candle, quote = _make_sample_candle_and_quote(i, price, instrument_id)
            adapter.set_market_quote(
                symbol="BTC",
                bid_price=quote.bid,
                ask_price=quote.ask,
                bar_volume=_as_decimal(candle.volume or Decimal("0"), field_name="volume"),
                atr=Decimal("1.0"),
            )
            report = await pipeline.step_candle(candle, quote)
            reports.append(report)

        # Step 2: Triggered BUY order
        rep_buy = reports[1]
        assert rep_buy.signal_emitted is True
        assert rep_buy.risk_verdict == "approve"
        assert rep_buy.order_id is not None
        assert rep_buy.fill_price is not None
        assert rep_buy.fill_price >= Decimal("100.20")  # Crossed ask
        assert rep_buy.reconciled is True

        # Step 4: Triggered SELL order (closes existing long position)
        rep_sell = reports[3]
        assert rep_sell.signal_emitted is True
        assert rep_sell.risk_verdict in ("approve", "POSITION_CLOSED")
        assert rep_sell.order_id is not None
        assert rep_sell.fill_price is not None
        assert rep_sell.reconciled is True

        # Verify active reconciliation
        is_reconciled = await pipeline.run_reconciliation()
        assert is_reconciled is True

    @pytest.mark.anyio
    async def test_fortress_risk_rejection_halts_submission(self, trade_db_engine: Engine) -> None:
        """FORTRESS rejects order violating max notional; CERBERUS does not dispatch."""
        journal = SQLAlchemyExecutionJournal(trade_db_engine)
        acc_id = uuid4()
        journal.create_paper_account(acc_id, f"risk_acc_{acc_id.hex[:8]}", Decimal("10000.00"))

        policy = FortressPolicyConfig(max_order_notional=Decimal("1000.00"))
        instrument_id = uuid4()
        adapter = SimulatedPaperAdapter()

        # Strategy attempts to submit order exceeding notional (5.0 * $1000 = $5000 > $1000)
        def _oversized_signal_fn(
            candles: list[NormalizedCandle],
        ) -> tuple[OrderSide, Decimal] | None:
            return (OrderSide.BUY, Decimal("5.0"))

        pipeline = PaperTradingPipeline(
            account_id=acc_id,
            strategy_id="strat_test_risk",
            instrument_id=instrument_id,
            symbol="BTC",
            adapter=adapter,
            journal=journal,
            policy_config=policy,
            strategy_signal_fn=_oversized_signal_fn,
            initial_cash=Decimal("10000.00"),
        )

        candle, quote = _make_sample_candle_and_quote(1, Decimal("1000.00"), instrument_id)
        report = await pipeline.step_candle(candle, quote)

        assert report.signal_emitted is True
        assert report.risk_verdict == "REJECT_max_order_size_exceeded"
        assert report.order_id is None
        assert "FORTRESS rejected" in report.notes

    @pytest.mark.anyio
    async def test_unknown_state_activates_risk_freeze(self) -> None:
        """Indeterminate adapter timeout freezes gateway from subsequent intents."""
        instrument_id = uuid4()
        from quantara.cerberus.adapters.coinbase import CoinbaseSandboxAdapter, MockHttpTransport

        transport = MockHttpTransport()
        transport.raise_timeout_on_paths.add("/orders")
        adapter = CoinbaseSandboxAdapter(transport=transport)

        def _always_buy(candles: list[NormalizedCandle]) -> tuple[OrderSide, Decimal] | None:
            return (OrderSide.BUY, Decimal("0.1"))

        pipeline = PaperTradingPipeline(
            account_id=uuid4(),
            strategy_id="strat_timeout",
            instrument_id=instrument_id,
            symbol="BTC",
            adapter=adapter,
            strategy_signal_fn=_always_buy,
        )

        candle, quote = _make_sample_candle_and_quote(1, Decimal("100.00"), instrument_id)
        report1 = await pipeline.step_candle(candle, quote)

        assert report1.signal_emitted is True
        assert "UNKNOWN risk freeze" in report1.notes
        assert pipeline.gateway.has_unknown_risk_freeze is True

        # Second bar attempt fails immediately closed under risk freeze
        from quantara.cerberus.types import UnknownStateRiskFreezeError

        candle2, quote2 = _make_sample_candle_and_quote(2, Decimal("101.00"), instrument_id)
        with pytest.raises(UnknownStateRiskFreezeError):
            await pipeline.step_candle(candle2, quote2)
