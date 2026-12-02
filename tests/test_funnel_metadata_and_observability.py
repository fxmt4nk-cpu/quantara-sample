"""Phase E tests: funnel metadata attribution, PREFLIGHT stage reconciliation, and live coverage observability."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from quantara.factory.funnel import (
    FactoryFunnelTracker,
    FunnelEvent,
    FunnelStage,
    FunnelStatus,
    infer_archetype,
)
from quantara.factory.hypothesis_schema import ConditionRule, ParameterBound, StructuredHypothesis
from quantara.factory.preflight import ConditionFunnel, PreflightResult
from quantara.factory.tool_bridge import AlphaFactoryToolBridge
from quantara.judge import StrategyState
from quantara.strategies.spec import parse_strategy_spec
from quantara.trading.coverage import compute_enrolled_live_coverage


class _InMemoryFunnelTracker(FactoryFunnelTracker):
    """Captures recorded FunnelEvents in-memory and derives exact rolling aggregation without PostgreSQL."""

    def __init__(self) -> None:
        super().__init__(engine=MagicMock())
        self.events: list[FunnelEvent] = []

    def record_event(self, event: FunnelEvent) -> None:
        self.events.append(event)

    def summarize(self) -> dict[str, object]:
        stages: dict[str, dict[str, int]] = {}
        themes: dict[str, dict[str, int]] = {}
        instruments: dict[str, dict[str, int]] = {}
        archetypes: dict[str, dict[str, int]] = {}

        for ev in self.events:
            s_key = ev.stage.value
            stages.setdefault(s_key, {"passed": 0, "rejected": 0, "skipped": 0, "error": 0, "total": 0})
            if ev.status == FunnelStatus.PASSED:
                stages[s_key]["passed"] += 1
            elif ev.status == FunnelStatus.REJECTED:
                stages[s_key]["rejected"] += 1
            elif ev.status == FunnelStatus.ERROR:
                stages[s_key]["error"] += 1
            else:
                stages[s_key]["skipped"] += 1
            stages[s_key]["total"] += 1

            for bucket, key in ((themes, ev.theme), (instruments, ev.instrument), (archetypes, ev.archetype)):
                bucket.setdefault(key, {"total_hypotheses": 0, "oos_validated": 0})
                if ev.stage == FunnelStage.HYPOTHESIS_GENERATED:
                    bucket[key]["total_hypotheses"] += 1
                if ev.stage == FunnelStage.OOS_VALIDATED and ev.status == FunnelStatus.PASSED:
                    bucket[key]["oos_validated"] += 1

        return {
            "total_cycles": len({e.cycle_id for e in self.events}),
            "stages": stages,
            "themes": themes,
            "instruments": instruments,
            "archetypes": archetypes,
        }


def _make_structured_hypo(theme: str, timeframe: str = "H1") -> StructuredHypothesis:
    return StructuredHypothesis(
        theme=theme,
        timeframe=timeframe,
        title=f"{theme} Test Setup",
        rationale="Synthetic attribution test hypothesis.",
        entry_trigger=ConditionRule(feature="ema_fast", operator="cross_above", threshold="ema_slow"),
        filters=[],
        exit_rule=ConditionRule(feature="ema_fast", operator="cross_below", threshold="ema_slow"),
        session="global_24_7",
        risk_percent=1.0,
        parameters={"fast_period": 8, "slow_period": 21, "time_stop_bars": 24},
        parameter_bounds=[
            ParameterBound(name="fast_period", min_val=5, max_val=12, default=8),
            ParameterBound(name="slow_period", min_val=15, max_val=30, default=21),
        ],
    )


def test_multi_sprint_funnel_attribution_and_reconciliation() -> None:
    """E1 + E3: Synthetic sprints across 4 instruments & 4 themes reconcile totals with zero combinator/unknown."""
    cases = [
        ("EUR/USD", "TREND_PULLBACK", True, True),
        ("XAU/USD", "VOLATILITY_EXPANSION", False, False),
        ("BTC/USD", "SESSION_EXHAUSTION", True, False),
        ("USD/JPY", "LONDON_SWEEP", True, True),
        ("EUR/USD", "LONDON_SWEEP", False, False),
        ("XAU/USD", "TREND_PULLBACK", True, False),
    ]
    tracker = _InMemoryFunnelTracker()
    mock_candle = SimpleNamespace(availability_time=datetime(2026, 11, 26, tzinfo=UTC))

    for idx, (symbol, theme_name, preflight_ok, wfo_ok) in enumerate(cases, start=1):
        hypo = _make_structured_hypo(theme_name)
        pf_funnel = ConditionFunnel(total_bars=1000, session_bars=1000, trigger_bars=40, combined_bars=40, entries_count=40, trades_count=35 if preflight_ok else 5)
        pf_res = PreflightResult(
            passed=preflight_ok,
            trade_count=35 if preflight_ok else 5,
            reason=None if preflight_ok else "INSUFFICIENT_TRADES",
            relaxed_parameters_tried=1,
            funnel=pf_funnel,
        )

        mock_card = MagicMock()
        mock_card.strategy_key = f"strat_{idx}"
        mock_card.mean_test_sharpe = Decimal("1.4") if wfo_ok else Decimal("-0.3")
        mock_card.holdout_sharpe = Decimal("0")
        mock_card.holdout_trades = 0
        mock_card.cross_instrument_sharpes = ()
        mock_card.portfolio_correlation = None
        mock_card.final_state = StrategyState.ROBUSTNESS_TESTED if wfo_ok else StrategyState.REJECTED
        mock_card.deflated_sharpe = Decimal("0.5")
        mock_card.sharpe_confidence_lower = Decimal("0.3")
        mock_card.cost_stress_expectancy_1_5x = Decimal("1.0")

        mock_fold = MagicMock(test_trades=10, test_sharpe=Decimal("1.2") if wfo_ok else Decimal("-0.2"))
        mock_pipe = MagicMock()
        mock_pipe.wfo_result.passes_walk_forward = wfo_ok
        mock_pipe.wfo_result.mean_test_sharpe = Decimal("1.4") if wfo_ok else Decimal("-0.3")
        mock_pipe.wfo_result.wfo_efficiency_ratio = Decimal("0.75") if wfo_ok else Decimal("0.1")
        mock_pipe.wfo_result.num_folds = 5
        mock_pipe.wfo_result.total_test_trades = 50 if wfo_ok else 12
        mock_pipe.wfo_result.fold_evaluations = [mock_fold] * 5
        mock_pipe.wfo_decision.approved = wfo_ok
        mock_pipe.wfo_decision.reason_code = "WFO_AND_CANARY_PASSED" if wfo_ok else "WFO_DECAY_FAILED"
        mock_pipe.robustness_decision.approved = wfo_ok
        mock_pipe.robustness_decision.reason_code = "ROBUSTNESS_SUITE_PASSED" if wfo_ok else "PLACEBO_TEST_FAILED"
        mock_pipe.robustness_report.placebo.passes_placebo = wfo_ok

        def _fake_run_cycle(
            *,
            scope,
            hypothesis,
            config,
            compiled_spec,
            _pipe=mock_pipe,
            _card=mock_card,
            **kwargs,
        ):
            out = MagicMock()
            out.cycle_id = config.cycle_id
            out.scope = scope
            out.hypothesis = hypothesis
            out.config = config
            out.prompt_manifest = None
            out.compiled_spec = compiled_spec
            out.pipeline_result = _pipe
            out.candidate_card = _card
            out.cross_instrument_wfo = ()
            tracker.record_cycle_events(
                out,
                is_fast_mode=True,
                requested_theme=config.requested_theme,
                executed_theme=config.executed_theme,
                archetype=config.archetype,
                run_id=config.run_id,
            )
            return out

        mock_scope = MagicMock(
            allowed_instruments=(symbol,),
            allowed_timeframes=("H1",),
            min_placebo_trials=100,
        )
        mock_integrity = MagicMock(is_valid=True, research_key=b"r" * 32, judge_key=b"j" * 32, reason="ok")

        with (
            patch.object(AlphaFactoryToolBridge, "__init__", lambda self, db_url=None: None),
            patch("quantara.factory.disk_guard.assert_disk_headroom"),
            patch("quantara.factory.tool_bridge.load_market_candles", return_value=([mock_candle] * 100, [])),
            patch("quantara.factory.tool_bridge.get_instrument_specification", return_value=MagicMock()),
            patch("quantara.factory.tool_bridge.load_or_create_scope", return_value=mock_scope),
            patch("quantara.factory.integrity.validate_integrity_config", return_value=mock_integrity),
            patch("quantara.factory.tool_bridge.compute_dataset_manifest_hash", return_value="h123"),
            patch("quantara.factory.tool_bridge.get_git_commit_hash", return_value="abc123"),
            patch("quantara.factory.funnel.FactoryFunnelTracker", return_value=tracker),
            patch("quantara.ai.nim_client.NimClient", return_value=MagicMock()),
            patch("quantara.discovery.nim_adapter.NimDiscoveryClient", return_value=MagicMock()),
            patch("quantara.factory.prometheus.PrometheusHypothesisEngine") as mock_prom,
            patch("quantara.factory.preflight.attempt_preflight_with_relaxation", return_value=pf_res),
            patch("quantara.factory.cycle.AlphaFactoryCycleRunner.run_cycle", side_effect=_fake_run_cycle),
            patch("quantara.factory.stage2_validator.Stage2Queue", return_value=MagicMock(enqueue=MagicMock(return_value=(MagicMock(job_id="j1"), False)))),
            patch("quantara.factory.data_feed.check_stage2_data_depth", return_value=(True, "OK", {})),
        ):
            mock_prom.return_value.formulate_hypothesis.return_value = MagicMock(hypothesis_id=uuid4(), title=f"{theme_name} [{symbol}]")
            bridge = AlphaFactoryToolBridge()
            bridge.kb = MagicMock()
            bridge.kb.record_trial.return_value = uuid4()
            bridge.macro = MagicMock()
            bridge.is_duplicate_spec = lambda spec: False
            bridge.register_evaluated_spec = lambda spec, t: None

            bridge.run_research_cycle(
                symbol=symbol,
                theme_str=theme_name,
                timeframe="H1",
                fast_mode=True,
                sprint_idx=idx,
                run_id=f"batch_run_{idx}",
                structured_hypothesis=hypo,
            )

    summary = tracker.summarize()
    themes_map = summary["themes"]
    insts_map = summary["instruments"]
    archs_map = summary["archetypes"]
    stages_map = summary["stages"]

    assert "combinator" not in themes_map
    assert "unknown" not in archs_map
    assert "STRUCTURED_HYPOTHESIS" not in archs_map
    assert len(themes_map) == 4
    assert len(insts_map) == 4

    total_hypos = stages_map[FunnelStage.HYPOTHESIS_GENERATED.value]["total"]
    assert total_hypos == len(cases)
    assert sum(v["total_hypotheses"] for v in themes_map.values()) == total_hypos
    assert sum(v["total_hypotheses"] for v in insts_map.values()) == total_hypos
    assert sum(v["total_hypotheses"] for v in archs_map.values()) == total_hypos

    assert stages_map[FunnelStage.PREFLIGHT.value]["passed"] == 4
    assert stages_map[FunnelStage.PREFLIGHT.value]["rejected"] == 2
    assert all(ev.metrics.get("requested_theme") and ev.metrics.get("executed_theme") and ev.metrics.get("run_id") for ev in tracker.events if ev.stage != FunnelStage.RESEARCH_SPRINT)


def test_superset_invariant_and_coverage_helper(tmp_path: Path) -> None:
    """E1 + E2: total_cycles_30d >= 7d >= 24h invariant and read-only coverage summary."""
    assert infer_archetype("TREND_PULLBACK") == "TREND_FOLLOWING"
    assert infer_archetype("ASIAN_LIMIT_FADE") == "MEAN_REVERSION"
    assert infer_archetype("VOLATILITY_EXPANSION") == "VOLATILITY_BREAKOUT"

    mock_engine = MagicMock()
    mock_conn = MagicMock()
    mock_engine.connect.return_value.__enter__.return_value = mock_conn
    # Simulate anomalous historical 30d < 7d < 24h raw counts
    mock_conn.execute.side_effect = [
        MagicMock(fetchall=lambda: []),
        MagicMock(fetchall=lambda: []),
        MagicMock(fetchall=lambda: []),
        MagicMock(fetchall=lambda: []),
        MagicMock(fetchall=lambda: []),
        MagicMock(scalar=lambda: 5),   # window
        MagicMock(scalar=lambda: 10),  # 30d
        MagicMock(scalar=lambda: 25),  # 7d (>30d anomaly)
        MagicMock(scalar=lambda: 30),  # 24h (>7d anomaly)
        MagicMock(scalar=lambda: 1),
        MagicMock(scalar=lambda: 0),
    ]
    stats = FactoryFunnelTracker(engine=mock_engine).get_rolling_stats(days=30)
    assert stats["total_cycles_24h"] == 30
    assert stats["total_cycles_7d"] >= stats["total_cycles_24h"]
    assert stats["total_cycles_30d"] >= stats["total_cycles_7d"]

    spec = parse_strategy_spec(
        {
            "schema_version": "strategy-spec/1",
            "strategy_key": "cov_test_eurusd",
            "hypothesis_id": str(uuid4()),
            "hypothesis_lineage_id": str(uuid4()),
            "universe": {"instruments": ["EUR/USD"], "timeframes": ["H1"], "allowed_sides": ["long"]},
            "inputs": [{"id": "ema_20", "feature": "ema@1.0.0", "series": "close", "params": {"period": 20}}],
            "entry": {"condition": {"op": "gt", "a": "close", "b": "ema_20", "lag": 0}, "filters": []},
            "exit": {"time_stop_bars": 24},
            "execution": {"template": "standard_single_order@1", "intrabar_policy": "pessimistic"},
            "risk_and_sizing": {"sizing_model": "fixed_fractional@1", "risk_fraction": "0.01", "max_volume_participation_pct": "0.02"},
        }
    )
    enrolled_dir = tmp_path / "enrolled"
    enrolled_dir.mkdir(parents=True)
    (enrolled_dir / "cov_test_eurusd.json").write_text(json.dumps(spec.to_dict()), encoding="utf-8")

    cov = compute_enrolled_live_coverage([("cov_test_eurusd", "production")], tmp_path)
    assert cov["total_enrolled_evaluated"] == 1
    assert cov["classification_counts"]["OK"] == 1
