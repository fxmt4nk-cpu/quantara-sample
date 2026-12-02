"""Tests for live paper execution fixes: active_keys filter, FX sizing, and bracket guards."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from quantara.cerberus.adapters.simulated import SimulatedExecutionConfig, SimulatedPaperAdapter
from quantara.chronos.types import NormalizedL1Quote
from quantara.fortress.types import FortressPolicyConfig, OrderSide
from quantara.market_data import NormalizedCandle, Timeframe, VolumeUnit
from quantara.trading.pipeline import PaperTradingPipeline, TradeSignal
from quantara.trading.position_sizing import (
    calculate_paper_order_quantity,
    resolve_quote_to_account_rate,
)
from quantara.trading.spec_evaluator import DynamicSpecEvaluator


def test_resolve_quote_to_account_rate_and_paper_units() -> None:
    usd_rate = resolve_quote_to_account_rate("EUR/USD", Decimal("1.10"))
    assert usd_rate == Decimal("1.0")

    jpy_rate = resolve_quote_to_account_rate("USD/JPY", Decimal("159.38"))
    assert jpy_rate == Decimal("1.0") / Decimal("159.38")

    # USD/JPY: 1% of $100k = $1000 risk with 10 pip (0.10) SL; units capped safely below $25k FORTRESS ceiling
    jpy_units = calculate_paper_order_quantity(
        account_equity=Decimal("100000.00"),
        risk_pct=Decimal("0.01"),
        entry_price=Decimal("159.38"),
        stop_loss=Decimal("159.28"),
        symbol="USD/JPY",
        max_order_notional=Decimal("25000.00"),
    )
    assert jpy_units > Decimal("100.00")
    assert jpy_units * Decimal("159.38") <= Decimal("25000.00")

    # EUR/USD: converts lots to base units and fits within FORTRESS max_order_notional
    eur_units = calculate_paper_order_quantity(
        account_equity=Decimal("100000.00"),
        risk_pct=Decimal("0.01"),
        entry_price=Decimal("1.1000"),
        stop_loss=Decimal("1.0900"),
        symbol="EUR/USD",
        max_order_notional=Decimal("25000.00"),
    )
    assert eur_units > Decimal("1000.00")
    assert eur_units * Decimal("1.1000") <= Decimal("25000.00")


def test_spec_evaluator_active_keys_skips_unenrolled(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    spec_data = {
        "schema_version": "strategy-spec/1",
        "strategy_key": "unenrolled_heavy_btc",
        "hypothesis_id": str(uuid4()),
        "hypothesis_lineage_id": str(uuid4()),
        "universe": {"instruments": ["BTC/USD"], "timeframes": ["H1"], "allowed_sides": ["long"]},
        "inputs": [
            {"id": "ema_slow", "feature": "ema@1.0.0", "series": "close", "params": {"period": "310"}},
            {"id": "atr_val", "feature": "atr@1.0.0", "series": "ohlcv", "params": {"period": "14"}},
        ],
        "parameters": {},
        "entry": {"condition": {"a": "close", "op": "gt", "b": "ema_slow", "lag": 0}, "filters": []},
        "exit": {"stop": {"type": "atr_multiple", "atr_id": "atr_val", "k": "2.0"}, "target_r": "1.5"},
        "execution": {"template": "standard_single_order@1", "intrabar_policy": "pessimistic"},
        "risk_and_sizing": {"sizing_model": "fixed_fractional@1", "risk_fraction": "0.01"},
    }
    (tmp_path / "unenrolled_heavy_btc.json").write_text(json.dumps(spec_data), encoding="utf-8")

    ev = DynamicSpecEvaluator(specs_dir=tmp_path)
    assert "unenrolled_heavy_btc" in ev.active_strategies
    bars = {60: [[1_700_000_000_000, 100, 101, 99, 100.5, 10, 1_700_003_599_999] for _ in range(50)]}
    caplog.clear()
    res = ev.evaluate("BTC/USD", bars, active_keys={"some_other_strategy"})
    assert res == []
    assert ev.insufficient_warmup_count == 0
    assert "insufficient_warmup" not in caplog.text


@pytest.mark.asyncio
async def test_pipeline_clears_stale_take_profit_on_wrong_side_of_fill() -> None:
    inst_id = uuid4()
    adapter = SimulatedPaperAdapter(config=SimulatedExecutionConfig(default_base_currency="USD"))
    policy = FortressPolicyConfig(max_order_notional=Decimal("50000.00"))

    def _sig_fn(_candles: list[NormalizedCandle]) -> TradeSignal | None:
        if len(_candles) == 1:
            return TradeSignal(
                side=OrderSide.BUY,
                quantity=Decimal("100.00"),
                stop_loss=Decimal("159.00"),
                take_profit=Decimal("159.22"),  # Below ask 159.43
            )
        return None

    pipeline = PaperTradingPipeline(
        account_id=uuid4(),
        strategy_id="asian_reversion_usdjpy",
        instrument_id=inst_id,
        symbol="USD/JPY",
        adapter=adapter,
        policy_config=policy,
        strategy_signal_fn=_sig_fn,
    )

    t0 = datetime(2026, 11, 26, 22, 30, tzinfo=UTC)
    c1 = NormalizedCandle(
        instrument_id=inst_id,
        specification_id=uuid4(),
        source_id=uuid4(),
        mapping_id=uuid4(),
        run_id=uuid4(),
        timeframe=Timeframe.M15,
        bar_start_ns=int(t0.timestamp() * 1e9),
        bar_end_ns=int((t0.timestamp() + 899.999) * 1e9),
        open=Decimal("159.40"),
        high=Decimal("159.44"),
        low=Decimal("159.38"),
        close=Decimal("159.42"),
        volume=Decimal("100"),
        volume_unit=VolumeUnit.BASE,
        availability_time=t0,
        ingestion_time=t0,
    )
    q1 = NormalizedL1Quote(
        instrument_id=inst_id,
        source="test",
        sequence=1,
        event_time_ns=c1.bar_end_ns,
        bid=Decimal("159.41"),
        ask=Decimal("159.43"),
        bid_size=Decimal("1000"),
        ask_size=Decimal("1000"),
        received_time_ns=c1.bar_end_ns,
    )
    adapter.set_market_quote("USD/JPY", q1.bid, q1.ask, Decimal("10000"), instrument_id=inst_id)
    r1 = await pipeline.step_candle(c1, q1)
    assert r1.fill_quantity == Decimal("100.00")
    assert pipeline.current_take_profit is None  # Invalid TP cleared instead of closing at a loss
    assert pipeline.current_stop_loss == Decimal("159.00")
