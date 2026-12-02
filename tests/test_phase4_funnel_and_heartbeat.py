"""Phase 4 Funnel Event Attribution and Heartbeat Reconciliation Test Suite.

Verifies:
1. Ground truth attribution:
   - Funnel events extract instrument from spec.universe.primary_symbol (never defaulting to AUD/USD).
   - Funnel events extract theme and archetype from prompt_manifest (never defaulting to combinator/unknown).
2. Query bounds and rolling stats:
   - total_cycles_30d is strictly a mathematical superset of total_cycles_7d and total_cycles_24h.
   - total_cycles_30d >= total_cycles_7d is guaranteed regardless of the `days` parameter.
3. FactoryHeartbeat resilience:
   - recent_sprint_timestamps is preserved across sprint_started, record_error, and sprint_finished.
   - sprints_24h accurately increments and never resets to 0 while sprints are actively running.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

from quantara.factory.funnel import (
    FactoryFunnelTracker,
)
from quantara.factory.heartbeat import FactoryHeartbeat
from quantara.factory.types import FactoryCycleOutput, ResearchScopeManifest
from quantara.judge import StrategyState
from quantara.strategies.spec import StrategySpec, parse_strategy_spec


def _make_spec(symbol: str, theme: str) -> StrategySpec:
    spec_dict = {
        "schema_version": "strategy-spec/1",
        "strategy_key": f"strat_{symbol.lower().replace('/', '_')}_{theme.lower()}",
        "hypothesis_id": str(uuid4()),
        "hypothesis_lineage_id": str(uuid4()),
        "universe": {"primary_symbol": symbol, "instruments": [symbol], "timeframes": ["M15"]},
        "parameters": {"fast_period": 10, "slow_period": 30, "theme": theme},
        "inputs": [
            {"id": "ema_fast", "feature": "ema@1.0.0", "params": {"period": 10}},
            {"id": "ema_slow", "feature": "ema@1.0.0", "params": {"period": 30}},
        ],
        "entry": {"condition": {"op": "gt", "a": "ema_fast", "b": "ema_slow"}},
        "exit": {},
    }
    return parse_strategy_spec(spec_dict)


def test_funnel_event_attribution_ground_truth() -> None:
    funnel = FactoryFunnelTracker()
    spec = _make_spec("USD/JPY", "MOMENTUM_BREAKOUT")

    mock_output = MagicMock(spec=FactoryCycleOutput)
    mock_output.cycle_id = uuid4()
    mock_output.hypothesis = MagicMock(hypothesis_id=uuid4(), theme="MOMENTUM_BREAKOUT")
    mock_output.compiled_spec = spec
    mock_output.prompt_manifest = MagicMock(theme="MOMENTUM_BREAKOUT", archetype="VOLATILITY")

    mock_output.scope = ResearchScopeManifest(
        scope_id=uuid4(),
        target_asset_classes=("forex",),
        allowed_instruments=("AUD/USD", "EUR/USD", "USD/JPY"),  # AUD/USD is first in scope!
        allowed_timeframes=("M15",),
        max_parameters=10,
        max_search_budget=50,
        min_wfo_folds=5,
        min_placebo_trials=100,
        founder_authorized=True,
    )

    mock_output.pipeline_result = MagicMock()
    mock_output.pipeline_result.wfo_decision.passes_walk_forward = True
    mock_output.pipeline_result.wfo_result.mean_test_sharpe = Decimal("1.5")
    mock_output.pipeline_result.wfo_result.wfo_efficiency_ratio = Decimal("0.8")
    mock_output.pipeline_result.robustness_report.placebo.passes_placebo = True

    mock_output.candidate_card = MagicMock()
    mock_output.candidate_card.holdout_trades = 0
    mock_output.candidate_card.cross_instrument_sharpes = ()
    mock_output.candidate_card.portfolio_correlation = None
    mock_output.candidate_card.final_state = StrategyState.ROBUSTNESS_TESTED

    events = funnel.record_cycle_events(mock_output, is_fast_mode=True)
    assert len(events) >= 4

    # Every event must have instrument="USD/JPY" (NOT AUD/USD which was allowed_instruments[0])
    for ev in events:
        assert ev.instrument == "USD/JPY", f"Attribution leaked allowed_instruments[0]: {ev.instrument}"
        assert ev.theme == "MOMENTUM_BREAKOUT", f"Attribution leaked theme: {ev.theme}"
        assert ev.archetype == "VOLATILITY", f"Attribution leaked archetype: {ev.archetype}"


def test_funnel_rolling_stats_mathematical_superset_invariant() -> None:
    tracker = FactoryFunnelTracker()

    # Query with days=2 (mimicking the 2-day summary call that triggered 880 < 931)
    stats_2d = tracker.get_rolling_stats(days=2)
    assert "total_cycles_30d" in stats_2d
    assert "total_cycles_7d" in stats_2d
    assert "total_cycles_24h" in stats_2d
    assert "total_cycles" in stats_2d

    c30 = stats_2d["total_cycles_30d"]
    c7 = stats_2d["total_cycles_7d"]
    c24h = stats_2d["total_cycles_24h"]

    # Superset invariant: 30d must strictly be >= 7d >= 24h
    assert c30 >= c7, f"Invariant violated: 30d ({c30}) < 7d ({c7})"
    assert c7 >= c24h, f"Invariant violated: 7d ({c7}) < 24h ({c24h})"
    assert stats_2d["oos_validated_30d"] >= stats_2d["oos_validated_7d"]


def test_heartbeat_preserves_timestamps_and_sprints_24h(tmp_path: Path) -> None:
    hb_file = tmp_path / "factory_heartbeat.json"
    hb = FactoryHeartbeat(filepath=hb_file)

    # Initial state
    initial = hb.read_heartbeat()
    assert initial["sprints_24h"] == 0

    # Sprint 1 starts
    hb.sprint_started(sprint_id=1, symbol="EUR/USD", timeframe="M15", theme="TREND_PULLBACK")
    state1 = hb.read_heartbeat()
    assert state1["status"] == "RUNNING"
    assert state1["current_sprint_id"] == 1
    assert state1["sprints_24h"] == 0

    # Sprint 1 finishes
    hb.sprint_finished(sprint_id=1, symbol="EUR/USD", verdict="PASSED_FAST_SCREENING", strategy_id="strat_1")
    state1_fin = hb.read_heartbeat()
    assert state1_fin["status"] == "IDLE"
    assert state1_fin["sprints_24h"] == 1
    assert "recent_sprint_timestamps" in state1_fin
    assert len(state1_fin["recent_sprint_timestamps"]) == 1

    # Sprint 2 starts -> MUST NOT WIPE recent_sprint_timestamps OR RESET sprints_24h TO 0!
    hb.sprint_started(sprint_id=2, symbol="GBP/USD", timeframe="M15", theme="MOMENTUM_BREAKOUT")
    state2_start = hb.read_heartbeat()
    assert state2_start["status"] == "RUNNING"
    assert state2_start["current_sprint_id"] == 2
    assert state2_start["sprints_24h"] == 1, f"sprints_24h dropped to 0 upon sprint start! State: {state2_start}"
    assert "recent_sprint_timestamps" in state2_start
    assert len(state2_start["recent_sprint_timestamps"]) == 1

    # Sprint 2 finishes
    hb.sprint_finished(sprint_id=2, symbol="GBP/USD", verdict="FAILED_PLACEBO", strategy_id="strat_2")
    state2_fin = hb.read_heartbeat()
    assert state2_fin["sprints_24h"] == 2
    assert len(state2_fin["recent_sprint_timestamps"]) == 2

    # Record error -> MUST ALSO NOT WIPE recent_sprint_timestamps!
    hb.record_error("Simulated timeout", sprint_id=3)
    state_err = hb.read_heartbeat()
    assert state_err["status"] == "ERROR"
    assert state_err["sprints_24h"] == 2
    assert len(state_err["recent_sprint_timestamps"]) == 2
