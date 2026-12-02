"""Tests for DynamicSpecEvaluator (Phase 6 Priority #1)."""

import json
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from quantara.strategies.templates import build_rsi_reversion_spec
from quantara.trading.spec_evaluator import (
    DynamicSpecEvaluator,
    normalize_symbol,
    timeframe_to_minutes,
)


def test_symbol_normalization():
    assert normalize_symbol("XAU/USD") == "XAUUSD"
    assert normalize_symbol("xauusd") == "XAUUSD"
    assert normalize_symbol("BTC/USD") == "BTCUSD"
    assert normalize_symbol("BTCUSDT") == "BTCUSD"
    assert normalize_symbol("EUR/USD") == "EURUSD"
    assert normalize_symbol("USD/JPY") == "USDJPY"


def test_timeframe_to_minutes():
    assert timeframe_to_minutes("H1") == 60
    assert timeframe_to_minutes("M15") == 15
    assert timeframe_to_minutes("M5") == 5
    assert timeframe_to_minutes("D1") == 1440


def _build_test_candles(count: int = 40, rsi_dip: bool = True, tf_minutes: int = 15) -> list[list]:
    """Generate synthetic candles in format: [open_time, open, high, low, close, volume, close_time]."""
    bars = []
    base_time = 1700000000000
    price = Decimal("2000.0")

    for i in range(count):
        start_ms = base_time + (i * tf_minutes * 60_000)
        end_ms = start_ms + (tf_minutes * 60_000) - 1

        if rsi_dip and i == count - 1:
            price -= Decimal("100.0")
        else:
            price += Decimal("2.0")

        o = price + Decimal("1.0")
        h = max(o, price) + Decimal("2.0")
        low_val = min(o, price) - Decimal("2.0")
        c = price
        v = Decimal("100.0")
        bars.append([start_ms, str(o), str(h), str(low_val), str(c), str(v), end_ms])

    return bars


def test_dynamic_spec_evaluator_load_and_evaluate():
    with TemporaryDirectory() as tmpdir:
        specs_dir = Path(tmpdir)

        # 1. Create a canonical StrategySpec JSON
        from uuid import uuid4

        spec = build_rsi_reversion_spec(
            strategy_key="test_rsi_gold",
            hypothesis_id=uuid4(),
            hypothesis_lineage_id=uuid4(),
            instruments=("XAU/USD",),
            timeframes=("M15",),
            rsi_period=14,
            oversold=Decimal("30"),
            overbought=Decimal("70"),
        )
        (specs_dir / "test_rsi_gold.json").write_text(spec.to_json(), encoding="utf-8")

        evaluator = DynamicSpecEvaluator(specs_dir=specs_dir)
        assert len(evaluator.active_strategies) == 1
        assert "test_rsi_gold" in evaluator.active_strategies

        # 2. Evaluate with no matching symbol -> 0 setups
        candles = _build_test_candles(count=40, rsi_dip=True)
        setups_btc = evaluator.evaluate(
            symbol="BTCUSDT",
            bars={15: candles},
            account_balance=Decimal("1000.0"),
        )
        assert len(setups_btc) == 0

        # 3. Evaluate on matching symbol (XAUUSD)
        setups_gold = evaluator.evaluate(
            symbol="XAUUSD",
            bars={15: candles},
            account_balance=Decimal("1000.0"),
        )

        # If oversold condition triggered, setup is emitted
        if setups_gold:
            setup = setups_gold[0]
            assert setup.strategy_name == "test_rsi_gold"
            assert setup.symbol == "XAUUSD"
            assert setup.side == "LONG"
            assert setup.entry_price > Decimal("0")
            assert setup.stop_loss < setup.entry_price
            assert setup.take_profit > setup.entry_price
            assert setup.reason.startswith("Closed-bar signal ")
            assert '"condition"' in setup.reason and '"filters"' in setup.reason

            # Deduplication: re-evaluating on same closed bar returns 0
            dup_setups = evaluator.evaluate(
                symbol="XAUUSD",
                bars={15: candles},
                account_balance=Decimal("1000.0"),
            )
            assert len(dup_setups) == 0


def test_hot_reload_and_enrollment_filter():
    with TemporaryDirectory() as tmpdir:
        specs_dir = Path(tmpdir)
        from uuid import uuid4

        spec1 = build_rsi_reversion_spec(
            strategy_key="strat_alpha",
            hypothesis_id=uuid4(),
            hypothesis_lineage_id=uuid4(),
            instruments=("BTC/USD",),
        )
        spec2 = build_rsi_reversion_spec(
            strategy_key="strat_beta",
            hypothesis_id=uuid4(),
            hypothesis_lineage_id=uuid4(),
            instruments=("EUR/USD",),
        )

        (specs_dir / "strat_alpha.json").write_text(spec1.to_json())
        (specs_dir / "strat_beta.json").write_text(spec2.to_json())

        evaluator = DynamicSpecEvaluator(specs_dir=specs_dir)
        assert len(evaluator.active_strategies) == 2

        # Enroll only strat_alpha
        enrolled_data = {"strat_alpha": {"status": "ACTIVE", "account": "ACC-PAPER"}}
        (specs_dir / "enrolled_strategies.json").write_text(json.dumps(enrolled_data))

        evaluator.reload_specs()
        assert len(evaluator.active_strategies) == 1
        assert "strat_alpha" in evaluator.active_strategies
        assert "strat_beta" not in evaluator.active_strategies


def test_dynamic_spec_evaluator_h1_timeframe():
    with TemporaryDirectory() as tmpdir:
        specs_dir = Path(tmpdir)
        from uuid import uuid4

        # Strategy specifically requiring H1 timeframe
        spec = build_rsi_reversion_spec(
            strategy_key="scraped_diamond_xauusd",
            hypothesis_id=uuid4(),
            hypothesis_lineage_id=uuid4(),
            instruments=("XAU/USD",),
            timeframes=("H1",),
            rsi_period=14,
            oversold=Decimal("30"),
            overbought=Decimal("70"),
        )
        (specs_dir / "scraped_diamond_xauusd.json").write_text(spec.to_json(), encoding="utf-8")

        evaluator = DynamicSpecEvaluator(specs_dir=specs_dir)
        assert len(evaluator.active_strategies) == 1

        # Provide H1 (60m) candles
        h1_candles = _build_test_candles(count=40, rsi_dip=True, tf_minutes=60)
        setups = evaluator.evaluate(
            symbol="XAUUSD",
            bars={60: h1_candles},
            account_balance=Decimal("1000.0"),
        )
        assert len(setups) == 1
        assert setups[0].strategy_name == "scraped_diamond_xauusd"
        assert setups[0].symbol == "XAUUSD"
        assert setups[0].side == "LONG"


def test_regime_multiplier_reduces_live_setup_size():
    from uuid import uuid4

    candles = _build_test_candles(count=40, rsi_dip=True)
    with TemporaryDirectory() as tmpdir:
        root = Path(tmpdir)
        sizes = []
        for strategy_key, multiplier in (("baseline", Decimal("1")), ("reduced", Decimal("0.5"))):
            specs_dir = root / strategy_key
            specs_dir.mkdir()
            spec = build_rsi_reversion_spec(
                strategy_key=strategy_key,
                hypothesis_id=uuid4(),
                hypothesis_lineage_id=uuid4(),
                instruments=("BTC/USD",),
                timeframes=("M15",),
                rsi_period=14,
                oversold=Decimal("30"),
                overbought=Decimal("70"),
            )
            (specs_dir / f"{strategy_key}.json").write_text(spec.to_json(), encoding="utf-8")
            evaluator = DynamicSpecEvaluator(specs_dir=specs_dir)
            evaluator.regime_selector.position_size_multiplier = lambda *_args, value=multiplier: (
                value
            )
            setups = evaluator.evaluate(
                symbol="BTC/USD",
                bars={15: candles},
                account_balance=Decimal("10000"),
            )
            assert len(setups) == 1
            sizes.append(setups[0].quantity)

    assert Decimal("0") < sizes[1] < sizes[0]
