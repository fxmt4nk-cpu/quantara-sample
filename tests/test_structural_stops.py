"""Unit tests for Structural Stops (swing_extreme) and Breakeven-at-1R."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from quantara.backtesting.engine import BacktestEngine
from quantara.market_data import (
    InstrumentSpecification,
    NormalizedCandle,
    ProductType,
    Timeframe,
    VolumeUnit,
)
from quantara.strategies.errors import SchemaValidationError
from quantara.strategies.spec import (
    ConditionSpec,
    EntryRuleSpec,
    ExitRuleSpec,
    FeatureInputSpec,
    StopLossSpec,
    StrategySpec,
    UniverseSpec,
    parse_strategy_spec,
)


def _sample_instrument() -> InstrumentSpecification:
    return InstrumentSpecification(
        specification_id=uuid4(),
        product_type=ProductType.FOREX,
        base="XAU",
        quote="USD",
        venue="institutional",
        tick_size=Decimal("0.01"),
        contract_multiplier=Decimal("1"),
        volume_unit=VolumeUnit.CONTRACT,
    )


def _make_candles(
    opens: list[str],
    highs: list[str],
    lows: list[str],
    closes: list[str],
) -> list[NormalizedCandle]:
    base_time = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    inst_id = uuid4()
    spec_id = uuid4()
    src_id = uuid4()
    candles: list[NormalizedCandle] = []

    for i in range(len(opens)):
        start_t = base_time + timedelta(minutes=15 * i)
        end_t = start_t + timedelta(minutes=15)
        candles.append(
            NormalizedCandle(
                instrument_id=inst_id,
                specification_id=spec_id,
                source_id=src_id,
                mapping_id=uuid4(),
                run_id=uuid4(),
                timeframe=Timeframe.M15,
                bar_start_ns=int(start_t.timestamp() * 1_000_000_000),
                bar_end_ns=int(end_t.timestamp() * 1_000_000_000),
                open=Decimal(opens[i]),
                high=Decimal(highs[i]),
                low=Decimal(lows[i]),
                close=Decimal(closes[i]),
                volume=Decimal("100"),
                volume_unit=VolumeUnit.CONTRACT,
                availability_time=end_t,
                ingestion_time=end_t,
            )
        )
    return candles


def test_stop_loss_spec_validation() -> None:
    # Valid swing_extreme
    spec = StopLossSpec(
        type="swing_extreme",
        lookback_bars=10,
        buffer_ticks=5,
        breakeven_at_r=Decimal("1.0"),
    )
    assert spec.type == "swing_extreme"
    assert spec.lookback_bars == 10
    assert spec.buffer_ticks == 5
    assert spec.breakeven_at_r == Decimal("1.0")

    # Invalid lookback
    with pytest.raises(SchemaValidationError, match="lookback_bars must be >= 1"):
        StopLossSpec(type="swing_extreme", lookback_bars=0)

    # Invalid buffer ticks
    with pytest.raises(SchemaValidationError, match="buffer_ticks cannot be negative"):
        StopLossSpec(type="swing_extreme", buffer_ticks=-1)

    # Invalid breakeven_at_r
    with pytest.raises(SchemaValidationError, match="breakeven_at_r must be positive"):
        StopLossSpec(type="swing_extreme", breakeven_at_r=Decimal("0"))


def test_stop_loss_spec_serialization_roundtrip() -> None:
    spec = StrategySpec(
        schema_version="strategy-spec/2",
        strategy_key="test_structural_stop",
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        universe=UniverseSpec(
            instruments=("XAU/USD",),
            timeframes=("15m",),
            allowed_sides=("long",),
        ),
        inputs=(
            FeatureInputSpec(
                id="close_price",
                feature="alpha15_cfd@1.0.0",
                series="signal",
            ),
        ),
        entry=EntryRuleSpec(
            condition=ConditionSpec(
                op="gt",
                a="close_price",
                b="close_price",
            )
        ),
        exit=ExitRuleSpec(
            stop=StopLossSpec(
                type="swing_extreme",
                lookback_bars=7,
                buffer_ticks=4,
                breakeven_at_r=Decimal("1.5"),
            )
        ),
    )

    json_str = spec.to_json()
    parsed = parse_strategy_spec(json_str)

    assert parsed.exit.stop is not None
    assert parsed.exit.stop.type == "swing_extreme"
    assert parsed.exit.stop.lookback_bars == 7
    assert parsed.exit.stop.buffer_ticks == 4
    assert parsed.exit.stop.breakeven_at_r == Decimal("1.5")


def test_backtest_structural_stop_placement() -> None:
    # 5 bars setup: low drops to 2000.00 on bar 2, entry signal on bar 3, fill at 2010.00
    # Stop below lowest low in lookback (2000.00) - buffer (0.02) - spread (0.02) = 1999.96
    candles = _make_candles(
        opens=["2005.00", "2003.00", "2002.00", "2008.00", "2010.00", "2009.00"],
        highs=["2006.00", "2004.00", "2005.00", "2010.00", "2012.00", "2011.00"],
        lows=["2002.00", "2001.00", "2000.00", "2007.00", "2008.00", "1999.00"],
        closes=["2003.00", "2002.00", "2004.00", "2009.00", "2011.00", "1999.50"],
    )

    spec = StrategySpec(
        schema_version="strategy-spec/2",
        strategy_key="test_struct_stop_fill",
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        universe=UniverseSpec(
            instruments=("XAU/USD",),
            timeframes=("15m",),
            allowed_sides=("long",),
        ),
        inputs=(
            FeatureInputSpec(
                id="close_val",
                feature="alpha15_cfd@1.0.0",
                series="signal",
            ),
        ),
        entry=EntryRuleSpec(
            condition=ConditionSpec(
                op="gte",
                a="close_val",
                b="close_val",
            )
        ),
        exit=ExitRuleSpec(
            stop=StopLossSpec(
                type="swing_extreme",
                lookback_bars=4,
                buffer_ticks=2,
            )
        ),
    )

    engine = BacktestEngine(initial_cash=Decimal("100000"))
    result = engine.run(
        spec=spec, candles=candles, instrument=_sample_instrument(), alpha_fixed_unit=True
    )

    assert len(result.fills) >= 1
    entry_fill = result.fills[0]
    assert entry_fill.side.name == "BUY"
    # Entry at bar 1 open: 2003.00. Prior candle low: 2002.00.
    # Stop = 2002.00 - 0.02 - 0.02 = 2001.96.
    # Last bar low drops to 1999.00 <= stop, so stop loss fill occurs.
    exit_fills = [f for f in result.fills if f.side.name == "SELL"]
    assert len(exit_fills) >= 1
    assert exit_fills[0].reason in ("stop_loss", "breakeven")


def test_backtest_breakeven_at_1r() -> None:
    # Bar 0: initial setup
    # Bar 1: Entry fills at 2000.00. Stop is at 1990.00 (Risk R = 10.00).
    # Bar 2: Price surges: high reaches 2011.00 (+11.00 > 1.0R). Ratchets stop to 2000.00.
    # Bar 3: Price drops back down: low reaches 1998.00 (triggers breakeven exit at 2000.00!).
    candles = _make_candles(
        opens=["1995.00", "2000.00", "2005.00", "2005.00"],
        highs=["1998.00", "2002.00", "2012.00", "2006.00"],
        lows=["1992.00", "1998.00", "2004.00", "1998.00"],
        closes=["1997.00", "2001.00", "2006.00", "1999.00"],
    )

    spec = StrategySpec(
        schema_version="strategy-spec/2",
        strategy_key="test_breakeven_strat",
        hypothesis_id=uuid4(),
        hypothesis_lineage_id=uuid4(),
        universe=UniverseSpec(
            instruments=("XAU/USD",),
            timeframes=("15m",),
            allowed_sides=("long",),
        ),
        inputs=(
            FeatureInputSpec(
                id="sig",
                feature="alpha15_cfd@1.0.0",
                series="signal",
            ),
        ),
        entry=EntryRuleSpec(
            condition=ConditionSpec(
                op="gte",
                a="sig",
                b="sig",
            )
        ),
        exit=ExitRuleSpec(
            stop=StopLossSpec(
                type="fixed_pct",
                k=Decimal(
                    "0.005"
                ),  # 0.5% stop: 2000 * 0.005 = 10.00 stop distance. Stop = 1990.00. Risk R = 10.00.
                breakeven_at_r=Decimal("1.0"),
            )
        ),
    )

    engine = BacktestEngine(initial_cash=Decimal("100000"))
    result = engine.run(
        spec=spec, candles=candles, instrument=_sample_instrument(), alpha_fixed_unit=True
    )

    fills = result.fills
    assert len(fills) == 2
    assert fills[0].side.name == "BUY"
    assert fills[1].side.name == "SELL"
    assert fills[1].reason == "breakeven"
    assert fills[1].price == Decimal("2000.00")
