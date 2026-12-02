"""CI-Lite Benchmark Validation Tests for Alpha Factory (Phase 10).

Ensures deterministic proof harness executes quickly in CI (< 60s runtime)
while mathematically enforcing:
1. Pure-noise random walks have 0% false-promotion rate.
2. Decaying edges have 100% rejection rate.
3. Planted causal edges are detected with >= 50% recall.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from quantara.discovery.types import HypothesisRegistration
from quantara.factory.cycle import AlphaFactoryCycleRunner
from quantara.factory.data_feed import get_instrument_specification
from quantara.factory.hypothesis_schema import (
    ConditionRule,
    ParameterBound,
    StructuredHypothesis,
    compile_structured_hypothesis_to_spec,
)
from quantara.factory.synthetic_generator import (
    generate_decaying_edge_candles,
    generate_planted_edge_candles,
    generate_pure_noise_candles,
)
from quantara.factory.types import FactoryCycleConfig, FactoryCycleOutput, ResearchScopeManifest
from quantara.market_data import InstrumentSpecification, NormalizedCandle
from quantara.strategies.spec import StrategySpec


@pytest.fixture
def benchmark_strategy() -> tuple[StructuredHypothesis, StrategySpec]:
    symbol = "EUR/USD"
    hypo = StructuredHypothesis(
        theme="TREND_PULLBACK",
        timeframe="M15",
        title="CI Lite Trend Strategy",
        rationale="Tests regime responses under CI constraints",
        entry_trigger=ConditionRule(feature="ema_fast", operator="cross_above", threshold="ema_slow"),
        filters=[],
        exit_rule=ConditionRule(feature="ema_fast", operator="cross_below", threshold="ema_slow"),
        session="global_24_7",
        risk_percent=1.0,
        parameters={
            "fast_period": 3,
            "slow_period": 8,
            "ema_fast_period": 3,
            "ema_slow_period": 8,
            "time_stop_bars": 15,
        },
        parameter_bounds=[
            ParameterBound(name="fast_period", min_val=3, max_val=5, default=3),
            ParameterBound(name="slow_period", min_val=8, max_val=10, default=8),
        ],
    )
    spec = compile_structured_hypothesis_to_spec(hypo, symbol=symbol, timeframe="M15")
    return hypo, spec


@pytest.fixture
def eur_instrument() -> InstrumentSpecification:
    return get_instrument_specification("EUR/USD")


def _run_lite_cycle(
    spec: StrategySpec,
    candles: tuple[NormalizedCandle, ...],
    instrument: InstrumentSpecification,
    seed: int = 100,
) -> FactoryCycleOutput:
    scope = ResearchScopeManifest(
        scope_id=uuid4(),
        target_asset_classes=("FX",),
        allowed_instruments=("EUR/USD",),
        allowed_timeframes=("M15",),
        max_parameters=8,
        max_search_budget=50,
        min_wfo_folds=5,
        min_placebo_trials=100,
        founder_authorized=True,
    )
    cfg = FactoryCycleConfig(
        cycle_id=uuid4(),
        seed=seed,
        partition_epoch=f"2026-11-LITE-{seed}",
        code_commit_hash="ci_lite_hash",
        dataset_manifest_hash="ci_lite_dataset_hash",
        research_signing_key=b"1" * 32,
        judge_enclave_key=b"2" * 32,
        allow_test_shortfall=True,
        allow_missing_portfolio_check=True,
        min_cross_instruments=0,
    )
    hypo_reg = HypothesisRegistration(
        hypothesis_id=spec.hypothesis_id,
        hypothesis_lineage_id=spec.hypothesis_lineage_id,
        title=f"CI Lite Trial {seed}",
        description="CI trial",
        target_asset_classes=("FX",),
        rationale="CI lite",
        author="CI",
    )
    runner = AlphaFactoryCycleRunner()
    return runner.run_cycle(
        scope=scope,
        hypothesis=hypo_reg,
        config=cfg,
        train_and_val_candles=candles,
        instrument=instrument,
        compiled_spec=spec,
    )


def test_pure_noise_zero_false_promotion(
    benchmark_strategy: tuple[StructuredHypothesis, StrategySpec], eur_instrument: InstrumentSpecification
) -> None:
    """Verify that pure noise random walks never result in strategy promotion."""
    _, spec = benchmark_strategy
    # Test 3 different random seeds on pure noise
    for seed in (42, 101, 777):
        candles = generate_pure_noise_candles(count=800, seed=seed, symbol="EUR/USD")
        out = _run_lite_cycle(spec, candles, eur_instrument, seed=seed)
        final_state = str(out.candidate_card.final_state.value if out.candidate_card and hasattr(out.candidate_card.final_state, "value") else (out.candidate_card.final_state if out.candidate_card else "REJECTED"))
        assert final_state == "REJECTED", f"Pure noise trial with seed {seed} falsely promoted with state {final_state}"


def test_decaying_edge_full_rejection(
    benchmark_strategy: tuple[StructuredHypothesis, StrategySpec], eur_instrument: InstrumentSpecification
) -> None:
    """Verify that in-sample edges that collapse out-of-sample are rejected by WFO."""
    _, spec = benchmark_strategy
    for seed in (55, 123):
        candles = generate_decaying_edge_candles(count=1000, seed=seed, split_ratio=0.60, symbol="EUR/USD")
        out = _run_lite_cycle(spec, candles, eur_instrument, seed=seed)
        final_state = str(out.candidate_card.final_state.value if out.candidate_card and hasattr(out.candidate_card.final_state, "value") else (out.candidate_card.final_state if out.candidate_card else "REJECTED"))
        assert final_state == "REJECTED", f"Decaying edge trial with seed {seed} leaked through with state {final_state}"
        assert not out.pipeline_result.wfo_result.passes_walk_forward


def test_planted_edge_detection_and_recall(
    benchmark_strategy: tuple[StructuredHypothesis, StrategySpec], eur_instrument: InstrumentSpecification
) -> None:
    """Verify that causal planted edge is detected by WFO and achieves >= 50% recall."""
    _, spec = benchmark_strategy
    promoted = 0
    seeds = (42, 88)
    for seed in seeds:
        candles = generate_planted_edge_candles(count=2500, seed=seed, symbol="EUR/USD")
        out = _run_lite_cycle(spec, candles, eur_instrument, seed=seed)
        final_state = str(out.candidate_card.final_state.value if out.candidate_card and hasattr(out.candidate_card.final_state, "value") else (out.candidate_card.final_state if out.candidate_card else "REJECTED"))
        if final_state in ("ROBUSTNESS_TESTED", "OOS_VALIDATED"):
            promoted += 1

    recall = promoted / len(seeds)
    assert recall >= 0.50, f"Planted edge recall {recall*100:.1f}% below target 50%"
