"""Phase D tests: pooled_oos_enabled feature flag (default OFF vs opt-in ON) and bootstrap CI invariants."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

from quantara.backtesting.types import SimulationMetrics
from quantara.factory.data_feed import get_instrument_specification
from quantara.market_data import NormalizedCandle, Timeframe, VolumeUnit
from quantara.strategies.spec import parse_strategy_spec
from quantara.validation.orchestrator import WalkForwardOrchestrator
from quantara.validation.statistics import calculate_pooled_oos_bootstrap_ci
from quantara.validation.types import SearchSpace, ValidationPlan


def _make_dummy_spec():
    return parse_strategy_spec(
        {
            "schema_version": "strategy-spec/1",
            "strategy_key": "pooled_oos_unit_test",
            "hypothesis_id": str(uuid4()),
            "hypothesis_lineage_id": str(uuid4()),
            "universe": {"instruments": ["EUR/USD"], "timeframes": ["H1"], "allowed_sides": ["long"]},
            "inputs": [
                {"id": "ema_fast", "feature": "ema@1.0.0", "series": "close", "params": {"period": 8}},
                {"id": "ema_slow", "feature": "ema@1.0.0", "series": "close", "params": {"period": 21}},
            ],
            "entry": {"condition": {"op": "cross_above", "a": "ema_fast", "b": "ema_slow", "lag": 0}, "filters": []},
            "exit": {"time_stop_bars": 24},
            "execution": {"template": "standard_single_order@1", "intrabar_policy": "pessimistic"},
            "risk_and_sizing": {
                "sizing_model": "fixed_fractional@1",
                "risk_fraction": "0.01",
                "max_volume_participation_pct": "0.02",
            },
        }
    )


def _make_candles(n: int = 200) -> list[NormalizedCandle]:
    inst = get_instrument_specification("EUR/USD")
    start_ns = int(datetime(2024, 1, 1, tzinfo=UTC).timestamp() * 1e9)
    day_ns = 86400 * 1_000_000_000
    candles = []
    for i in range(n):
        ts = start_ns + i * day_ns
        candles.append(
            NormalizedCandle(
                instrument_id=uuid4(),
                specification_id=inst.specification_id,
                source_id=uuid4(),
                mapping_id=uuid4(),
                run_id=uuid4(),
                timeframe=Timeframe.H1,
                bar_start_ns=ts,
                bar_end_ns=ts + day_ns,
                open=Decimal("1.1000"),
                high=Decimal("1.1020"),
                low=Decimal("1.0980"),
                close=Decimal("1.1010"),
                volume=Decimal("1000"),
                volume_unit=VolumeUnit.CONTRACT,
            )
        )
    return candles


def _make_bt_result(
    *,
    timestamps: list[int],
    daily_rets: list[Decimal],
    trades: int,
    initial_cash: Decimal = Decimal("10000"),
) -> SimpleNamespace:
    eq = initial_cash
    curve = []
    for ts, r in zip(timestamps, daily_rets, strict=False):
        eq = eq * (Decimal("1") + r)
        curve.append((ts, eq))
    metrics = SimulationMetrics(
        initial_cash=initial_cash,
        final_cash=eq,
        net_pnl=eq - initial_cash,
        total_return_pct=((eq - initial_cash) / initial_cash) * Decimal("100"),
        total_commission=Decimal("0"),
        total_trades=trades,
        winning_trades=max(0, trades // 2),
        losing_trades=max(0, trades - trades // 2),
        win_rate=Decimal("0.5"),
        profit_factor=Decimal("1.5"),
        max_drawdown_cash=Decimal("100"),
        max_drawdown_pct=Decimal("1.0"),
    )
    trade_returns = tuple([Decimal("0.01")] * trades)
    return SimpleNamespace(
        strategy_id="pooled_oos_unit_test",
        metrics=metrics,
        trades=(),
        equity_curve=tuple(curve),
        trade_returns=trade_returns,
    )


def test_pooled_oos_bootstrap_ci_rejects_noise_and_rewards_drift() -> None:
    """Block bootstrap CI lower bound separates genuine positive drift from zero-mean noise."""
    drift = [Decimal("0.004") if i % 5 != 0 else Decimal("-0.002") for i in range(60)]
    sh_drift, ci_drift = calculate_pooled_oos_bootstrap_ci(drift, seed=42)
    assert sh_drift > Decimal("1.0")
    assert ci_drift > Decimal("0")

    noise = [Decimal("0.005") if i % 2 == 0 else Decimal("-0.005") for i in range(60)]
    sh_noise, ci_noise = calculate_pooled_oos_bootstrap_ci(noise, seed=42)
    assert ci_noise <= Decimal("0")


def test_orchestrator_flag_default_off_vs_on_on_underpowered_folds() -> None:
    """D2: Default OFF uses fold average; Flag ON pools OOS + enforces min 30 trades + CI > 0."""
    candles = _make_candles(250)
    inst = get_instrument_specification("EUR/USD")
    spec = _make_dummy_spec()
    plan = ValidationPlan(
        plan_id=uuid4(),
        hypothesis_id=spec.hypothesis_id,
        hypothesis_lineage_id=spec.hypothesis_lineage_id,
        search_space=SearchSpace(parameters=()),
        num_folds=5,
        purge_pct=Decimal("0.01"),
        embargo_pct=Decimal("0.01"),
    )

    # Fold 0 has huge single-trade outlier loss (-5 trades/fold noisy fold), while folds 1-4 are consistently profitable.
    # Total OOS trades = 2 + 8 + 8 + 8 + 8 = 34 (>= 30), every fold < 15 trades (underpowered).
    day_ns = 86400 * 1_000_000_000
    t0 = candles[0].bar_end_ns

    fold_counter = {"idx": 0}

    def _mock_run(_spec, sub_candles, _inst):
        k = fold_counter["idx"]
        fold_counter["idx"] += 1
        is_train = k % 2 == 0
        f_idx = k // 2
        ts_list = [t0 + (f_idx * 40 + j) * day_ns for j in range(12)]
        if is_train:
            rets = [Decimal("0.003") if j % 3 != 0 else Decimal("-0.0015") for j in range(12)]
            return _make_bt_result(timestamps=ts_list, daily_rets=rets, trades=20)
        if f_idx == 0:
            # Tiny 2-trade noisy fold with sharp negative Sharpe
            rets = [Decimal("-0.012"), Decimal("-0.010"), Decimal("0.001"), Decimal("-0.008")] + [Decimal("0")] * 8
            return _make_bt_result(timestamps=ts_list, daily_rets=rets, trades=2)
        rets = [Decimal("0.004") if j % 4 != 0 else Decimal("-0.001") for j in range(12)]
        return _make_bt_result(timestamps=ts_list, daily_rets=rets, trades=8)

    mock_engine = MagicMock()
    mock_engine.initial_cash = Decimal("10000")
    mock_engine.run.side_effect = _mock_run

    # 1. Default OFF: preserves exact current fold-mean behavior
    orch_off = WalkForwardOrchestrator(engine=mock_engine)
    assert orch_off.pooled_oos_enabled is False
    res_off = orch_off.evaluate_strategy(spec, candles, inst, plan)
    assert res_off.pooled_oos_used is False
    assert res_off.underpowered_fold_count == 5

    # 2. Flag ON: evaluates pooled OOS equity returns with block-bootstrap CI
    fold_counter["idx"] = 0
    orch_on = WalkForwardOrchestrator(engine=mock_engine, pooled_oos_enabled=True)
    res_on = orch_on.evaluate_strategy(spec, candles, inst, plan)
    assert res_on.pooled_oos_used is True
    assert res_on.total_test_trades == 34
    assert res_on.pooled_oos_sharpe > Decimal("0")
    assert res_on.pooled_oos_ci_lower > Decimal("0")
    assert res_on.passes_walk_forward is True
    assert res_on.fold_mean_test_sharpe == res_off.mean_test_sharpe

    # 3. Flag ON rejects if total_test_trades < 30 even with positive Sharpe
    fold_counter["idx"] = 0

    def _mock_run_low_trades(_spec, sub_candles, _inst):
        k = fold_counter["idx"]
        fold_counter["idx"] += 1
        is_train = k % 2 == 0
        f_idx = k // 2
        ts_list = [t0 + (f_idx * 40 + j) * day_ns for j in range(12)]
        rets = [Decimal("0.004") if j % 4 != 0 else Decimal("-0.001") for j in range(12)]
        return _make_bt_result(timestamps=ts_list, daily_rets=rets, trades=20 if is_train else 4)

    mock_engine.run.side_effect = _mock_run_low_trades
    res_low = WalkForwardOrchestrator(engine=mock_engine, pooled_oos_enabled=True).evaluate_strategy(
        spec, candles, inst, plan
    )
    assert res_low.total_test_trades == 20
    assert res_low.passes_walk_forward is False
