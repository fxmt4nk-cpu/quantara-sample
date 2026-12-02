"""Unit tests for Phase 8 Historical Macro News Replay in Backtesting."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

from quantara.backtesting.engine import AuthoritativeSimulator
from quantara.market_data import (
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    Timeframe,
    VolumeUnit,
)
from quantara.strategies.context import (
    HistoricalNewsEvaluator,
    HistoricalNewsEvent,
    evaluate_bar_context,
)
from quantara.strategies.spec import (
    ContextFilterSpec,
    EntryRuleSpec,
    ExecutionSpec,
    ExitRuleSpec,
    NewsFilterSpec,
    RiskAndSizingSpec,
    StopLossSpec,
    StrategySpec,
    UniverseSpec,
)
from quantara.trading.news_guard import (
    BENCHMARK_HISTORICAL_EVENTS,
    EconomicEvent,
    NewsCalendarGuard,
)


def test_duck_typed_economic_event_conversion():
    raw_event = EconomicEvent(
        event_id="test_cpi_001",
        name="US Core CPI",
        currency="USD",
        impact="HIGH",
        event_time=datetime(2026, 2, 10, 13, 30, tzinfo=UTC),
        forecast="0.3%",
        previous="0.2%",
    )
    evaluator = HistoricalNewsEvaluator([raw_event], enforce_all=True)
    assert len(evaluator.events) == 1
    ev = evaluator.events[0]
    assert ev.currency == "USD"
    assert ev.impact_level == "HIGH"
    # Pre-event blackout 15m: 13:15 to 13:45
    assert (
        evaluator.is_blackout(
            datetime(2026, 2, 10, 13, 20, tzinfo=UTC),
            instrument_currencies=("USD", "EUR"),
        )
        is True
    )
    # Outside blackout window
    assert (
        evaluator.is_blackout(
            datetime(2026, 2, 10, 14, 0, tzinfo=UTC),
            instrument_currencies=("USD", "EUR"),
        )
        is False
    )


def test_news_calendar_guard_to_historical_evaluator():
    guard = NewsCalendarGuard()
    evaluator = guard.to_historical_evaluator(enforce_all=True)
    assert len(evaluator.events) == len(BENCHMARK_HISTORICAL_EVENTS)
    assert evaluator.enforce_all is True


def test_evaluate_bar_context_news_filter():
    nfp_event = HistoricalNewsEvent(
        event_id="nfp_2026_01",
        currency="USD",
        impact_level="HIGH",
        scheduled_time=datetime(2026, 1, 9, 13, 30, tzinfo=UTC),
        release_time=datetime(2026, 1, 9, 13, 30, tzinfo=UTC),
        known_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
        actual_val=None,
        forecast_val="180K",
        previous_val="215K",
        revision_id="rev_0",
        dataset_manifest_hash="news_v1",
    )
    news_eval = HistoricalNewsEvaluator([nfp_event])

    context_spec = ContextFilterSpec(
        news=NewsFilterSpec(
            blackout_pre_event_minutes=30,
            blackout_post_event_minutes=15,
            impact_levels=("HIGH",),
        )
    )

    # 13:05 -> 25m before NFP (inside 30m pre-event blackout) -> False
    dt_inside_blackout = datetime(2026, 1, 9, 13, 5, tzinfo=UTC)
    permitted = evaluate_bar_context(
        dt_utc=dt_inside_blackout,
        context=context_spec,
        news_evaluator=news_eval,
        instrument_currencies=("EUR", "USD"),
    )
    assert permitted is False

    # 14:00 -> 30m after NFP release (outside 15m post-event blackout) -> True
    dt_outside_blackout = datetime(2026, 1, 9, 14, 0, tzinfo=UTC)
    permitted_after = evaluate_bar_context(
        dt_utc=dt_outside_blackout,
        context=context_spec,
        news_evaluator=news_eval,
        instrument_currencies=("EUR", "USD"),
    )
    assert permitted_after is True


def test_authoritative_simulator_news_blackout_suppression():
    # Construct a high-impact event at 13:30 on EURUSD
    event_time = datetime(2026, 3, 1, 13, 30, tzinfo=UTC)
    news_event = EconomicEvent(
        event_id="fomc_test",
        name="FOMC Decision",
        currency="USD",
        impact="HIGH",
        event_time=event_time,
    )
    news_eval = HistoricalNewsEvaluator([news_event], enforce_all=True)

    sim_with_news = AuthoritativeSimulator(news_evaluator=news_eval, enforce_news_blackout=True)
    sim_without_news = AuthoritativeSimulator()

    # Create dummy bars spanning 13:00 to 14:00 (15m bars)
    instrument = InstrumentSpecification(
        specification_id=uuid4(),
        product_type=ProductType.FOREX,
        base="EUR",
        quote="USD",
        tick_size=Decimal("0.00001"),
        contract_multiplier=Decimal("100000"),
        volume_unit=VolumeUnit.BASE,
    )

    candles: list[NormalizedCandle] = []
    base_t = datetime(2026, 3, 1, 13, 0, tzinfo=UTC)
    for i in range(5):
        bar_start = base_t + timedelta(minutes=15 * i)
        bar_end = bar_start + timedelta(minutes=15)
        # Bar 1 (13:15-13:30) ends at 13:30 (exact event time -> inside blackout)
        candles.append(
            NormalizedCandle(
                instrument_id=uuid4(),
                specification_id=instrument.specification_id,
                source_id=uuid4(),
                mapping_id=uuid4(),
                run_id=uuid4(),
                timeframe=Timeframe.M15,
                bar_start_ns=int(bar_start.timestamp() * 1_000_000_000),
                bar_end_ns=int(bar_end.timestamp() * 1_000_000_000),
                open=Decimal("1.08000"),
                high=Decimal("1.08500"),
                low=Decimal("1.07900"),
                close=Decimal("1.08400"),
                volume=Decimal("1000.0"),
                volume_unit=VolumeUnit.BASE,
                availability_time=bar_end,
                ingestion_time=bar_end,
            )
        )

    # Strategy with a valid ConditionSpec
    from quantara.strategies.spec import ConditionSpec, FeatureInputSpec

    spec = StrategySpec(
        schema_version="strategy-spec/1",
        strategy_key="test_always_enter",
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        universe=UniverseSpec(instruments=("EURUSD",), timeframes=("15m",)),
        inputs=(
            FeatureInputSpec(
                id="fast", feature="ema@1.0.0", series="close", params={"period": "2"}
            ),
            FeatureInputSpec(
                id="slow", feature="ema@1.0.0", series="close", params={"period": "3"}
            ),
        ),
        entry=EntryRuleSpec(condition=ConditionSpec(op="gte", a="fast", b="slow")),
        exit=ExitRuleSpec(stop=StopLossSpec(type="fixed_pct", k=Decimal("1.5"))),
        risk_and_sizing=RiskAndSizingSpec(
            sizing_model="fixed_fractional@1",
            risk_fraction=Decimal("0.01"),
        ),
        execution=ExecutionSpec(template="standard_single_order@1"),
    )

    res_with_news = sim_with_news.run(spec, candles, instrument)
    res_without_news = sim_without_news.run(spec, candles, instrument)

    # Without news guard, enters immediately once EMA warms up (bar 2 close -> bar 3 fill)
    assert len(res_without_news.fills) >= 1
    assert res_without_news.fills[0].bar_index == 3

    # With news guard active, bar 2 close is inside 15m blackout; entry is suppressed until bar 4
    assert len(res_with_news.fills) >= 1
    assert res_with_news.fills[0].bar_index == 4
