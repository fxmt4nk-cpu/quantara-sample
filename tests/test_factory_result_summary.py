from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from quantara.factory.persistence import _serialize_cycle_result_summary
from quantara.judge.types import StrategyState


def test_persisted_cycle_summary_is_explicitly_not_full_output():
    output = SimpleNamespace(
        cycle_id=uuid4(),
        scope=SimpleNamespace(
            scope_id=uuid4(),
            target_asset_classes=("forex",),
            allowed_instruments=("EUR/USD",),
            allowed_timeframes=("H1",),
            max_parameters=4,
            max_search_budget=10,
            min_wfo_folds=5,
            min_placebo_trials=1000,
            founder_authorized=True,
            scope_signature="scope-signature",
        ),
        hypothesis=SimpleNamespace(
            hypothesis_id=uuid4(),
            hypothesis_lineage_id=uuid4(),
            title="Hypothesis",
            description="Summary test",
            target_asset_classes=("forex",),
            rationale="Test",
            author="test",
        ),
        compiled_spec=SimpleNamespace(strategy_id="strategy-1", strategy_key="strategy-key"),
        candidate_card=SimpleNamespace(
            mean_test_sharpe=Decimal("1.25"),
            holdout_sharpe=Decimal("0.75"),
            holdout_trades=8,
            wfo_folds=5,
            final_state=StrategyState.ROBUSTNESS_TESTED,
        ),
        cycle_fingerprint="fingerprint",
    )

    summary = _serialize_cycle_result_summary(output)

    assert summary["contract"] == "factory-cycle-summary/v1"
    assert summary["cycle_id"] == str(output.cycle_id)
    assert summary["strategy_id"] == "strategy-1"
    assert summary["final_state"] == StrategyState.ROBUSTNESS_TESTED.value
    assert "pipeline_result" not in summary
    assert "validation_plan" not in summary
