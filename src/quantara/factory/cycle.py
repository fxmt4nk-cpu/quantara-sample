"""Deterministic Alpha Factory execution cycle runner (Phase 5, ADR-13, ADR-18).

Orchestrates the 14-step discovery, compilation, validation, and holdout cycle:
1. Founder-approved research scope verification.
2. Durable lineage registration in multiplicity ledger.
3. Immutable context prompt manifest compilation.
4. PROMETHEUS produces one economic hypothesis.
5. FORGE compiles hypothesis into strict StrategySpec.
6. FORGE creates finite ValidationPlan (SearchSpace).
7. Plan and budget pre-registered before execution.
8. SENTINEL runs nested WFO and robustness tests.
9. Evidence packet generated and signed with HMAC-SHA256 research key.
10. JUDGE independently verifies evidence, signatures, and deterministic policy.
11. JUDGE executes single-shot holdout pass in isolated enclave memory.
12. JUDGE registers OOS_VALIDATED if all gates pass.
13. Strategy surfaced as immutable CandidateCard for founder review.
14. Zero automated paper enrollment verified.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from decimal import Decimal

from quantara.discovery.adapter import DiscoveryAgentAdapter, LLMClientProtocol, MockOmniRouteClient
from quantara.discovery.manifests import compile_discovery_manifest
from quantara.discovery.types import HypothesisRegistration, LLMModelConfig
from quantara.factory.funnel import FactoryFunnelTracker
from quantara.factory.portfolio_optimizer import PortfolioCorrelationTracker
from quantara.factory.types import (
    CandidateCard,
    FactoryCycleConfig,
    FactoryCycleOutput,
    ResearchScopeManifest,
)
from quantara.features.registry import default_registry
from quantara.judge import (
    HoldoutEnclaveService,
    HoldoutTicketIssuer,
    JudgePolicyEngine,
    StrategyState,
)
from quantara.market_data import InstrumentSpecification, NormalizedCandle
from quantara.pipeline import StrategyPipelineRunner
from quantara.strategies.spec import StrategySpec
from quantara.validation.ledger import LineageMultiplicityTracker, get_global_multiplicity_tracker
from quantara.validation.statistics import (
    calculate_deflated_sharpe,
    calculate_sharpe_confidence_lower,
    evaluate_cross_instrument_gate,
)
from quantara.validation.types import ParameterRange, SearchSpace

logger = logging.getLogger("quantara.factory.cycle")

__all__ = ["AlphaFactoryCycleRunner", "verify_bit_for_bit_replay"]


def _compute_cycle_fingerprint(
    scope: ResearchScopeManifest,
    hypothesis: HypothesisRegistration,
    spec: StrategySpec,
    plan_cardinality: int,
    mean_sharpe: Decimal,
    holdout_sharpe: Decimal,
    commit_hash: str,
    cross_instrument_sharpes: tuple[tuple[str, Decimal], ...] = (),
) -> str:
    """Compute SHA-256 fingerprint over all canonical artifacts of the cycle."""
    payload = {
        "scope_id": str(scope.scope_id),
        "hypothesis_id": str(hypothesis.hypothesis_id),
        "lineage_id": str(hypothesis.hypothesis_lineage_id),
        "strategy_id": spec.strategy_id,
        "structure_hash": spec.structure_hash,
        "params_hash": spec.params_hash,
        "plan_cardinality": plan_cardinality,
        "mean_sharpe": str(mean_sharpe),
        "holdout_sharpe": str(holdout_sharpe),
        "cross_instrument_sharpes": [
            (instrument, str(sharpe)) for instrument, sharpe in cross_instrument_sharpes
        ],
        "commit_hash": commit_hash,
    }
    dumped = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(dumped.encode("utf-8")).hexdigest()


class AlphaFactoryCycleRunner:
    """Deterministic orchestrator executing exactly one Alpha Factory cycle end-to-end."""

    def __init__(
        self,
        llm_client: LLMClientProtocol | None = None,
        multiplicity_tracker: LineageMultiplicityTracker | None = None,
        ticket_issuer: HoldoutTicketIssuer | None = None,
        portfolio_tracker: PortfolioCorrelationTracker | None = None,
        funnel_tracker: FactoryFunnelTracker | None = None,
    ) -> None:
        self.llm_client = llm_client or MockOmniRouteClient()
        self.multiplicity_tracker = multiplicity_tracker or get_global_multiplicity_tracker()
        self.ticket_issuer = ticket_issuer or HoldoutTicketIssuer()
        self.portfolio_tracker = portfolio_tracker
        self.funnel_tracker = funnel_tracker

    def run_cycle(
        self,
        scope: ResearchScopeManifest,
        hypothesis: HypothesisRegistration,
        config: FactoryCycleConfig,
        train_and_val_candles: Sequence[NormalizedCandle],
        sealed_holdout_candles: Sequence[NormalizedCandle] | None = None,
        instrument: InstrumentSpecification | None = None,
        search_space: SearchSpace | None = None,
        llm_config: LLMModelConfig | None = None,
        instrument_validation_data: Mapping[
            str, tuple[InstrumentSpecification, Sequence[NormalizedCandle]]
        ]
        | None = None,
        compiled_spec: StrategySpec | None = None,
    ) -> FactoryCycleOutput:
        """Execute one complete Alpha Factory cycle offline and deterministically.
        
        ADR-15: sealed_holdout_candles optional for worker-based execution.
        When None/empty, holdout evaluation skipped; enclave service must be invoked separately.
        """
        if instrument is None:
            raise ValueError("instrument parameter is required")
        
        if len(train_and_val_candles) > 0:
            first_candle = train_and_val_candles[0]
            logger.info(
                "Data validation: inst_id=%s, timeframe=%s, candles=%d",
                first_candle.instrument_id,
                first_candle.timeframe,
                len(train_and_val_candles),
            )

        # 1. Founder-approved research scope verification
        if not scope.founder_authorized:
            raise PermissionError("Cycle rejected: ResearchScope is not founder-authorized")
        if instrument.venue.lower() not in [i.lower() for i in scope.allowed_instruments] and (
            f"{instrument.base}/{instrument.quote}".upper()
            not in [i.upper() for i in scope.allowed_instruments]
        ):
            # Check if base/quote or venue matches scope
            matching = any(
                inst.upper()
                in (instrument.base.upper(), f"{instrument.base}/{instrument.quote}".upper())
                for inst in scope.allowed_instruments
            )
            if not matching:
                inst_str = f"{instrument.base}/{instrument.quote}"
                raise ValueError(f"Instrument {inst_str} not permitted by ResearchScope")

        # 2. Durable Lineage Registration in Multiplicity Ledger
        lineage_id = hypothesis.hypothesis_lineage_id
        hypo_id = hypothesis.hypothesis_id

        # 3. Immutable Context Manifest Compilation
        model_config = llm_config or LLMModelConfig(
            model_name="claude-3-5-sonnet",
            temperature=0.0,
            model_version=f"deterministic_seed_{config.seed}",
        )
        all_features = tuple(s.reference for s in default_registry().specs())
        prompt_manifest = compile_discovery_manifest(
            hypothesis=hypothesis,
            config=model_config,
            allowed_features=all_features,
            allowed_instruments=scope.allowed_instruments,
            allowed_timeframes=scope.allowed_timeframes,
        )

        # 4 & 5. PROMETHEUS hypothesis -> FORGE strict StrategySpec compilation
        if compiled_spec is None:
            adapter = DiscoveryAgentAdapter(self.llm_client, model_config)
            compiled_spec, candidate_response = adapter.discover_candidate(prompt_manifest)

        # 6. FORGE creates finite ValidationPlan (SearchSpace)
        if search_space is None:
            # Extract tunable parameters from compiled strategy spec
            search_space = self._extract_search_space_from_spec(compiled_spec)
            if search_space.cardinality == 0:
                # No tunable parameters found - use minimal single-point validation
                logger.warning(
                    f"No tunable parameters found in spec '{compiled_spec.strategy_key}'. "
                    f"Using single-point validation (no parameter sweep)."
                )
                # Create single-point search space (validates spec as-is)
                search_space = SearchSpace(parameters=())

        # Validate against scope budget
        if search_space.cardinality > scope.max_search_budget:
            raise ValueError(
                f"Search space cardinality {search_space.cardinality} exceeds "
                f"scope budget {scope.max_search_budget}"
            )

        # 7. Pre-register validation plan in multiplicity ledger before execution
        plan = self.multiplicity_tracker.register_plan(
            lineage_id=lineage_id,
            hypothesis_id=hypo_id,
            search_space=search_space,
            num_folds=scope.min_wfo_folds,
        )

        # 8-12. SENTINEL nested WFO, robustness, signature, and JUDGE holdout enclave
        # ADR-15: Holdout evaluation optional; worker executes WFO only, enclave evaluates holdout separately
        holdout_store_data = {}
        if sealed_holdout_candles is not None and len(sealed_holdout_candles) > 0:
            holdout_store_data = {config.partition_epoch: sealed_holdout_candles}
            enclave = HoldoutEnclaveService(
                ticket_issuer=self.ticket_issuer,
                holdout_store=holdout_store_data,
                signing_key=config.judge_enclave_key,
                key_id=config.judge_key_id,
            )
        else:
            enclave = None

        judge_engine = JudgePolicyEngine(
            signing_secret=config.research_signing_key,
            enclave_signing_key=config.judge_enclave_key,
            require_signatures=True,
        )

        pipeline_runner = StrategyPipelineRunner(
            multiplicity_tracker=self.multiplicity_tracker,
            judge_engine=judge_engine,
            ticket_issuer=self.ticket_issuer,
            enclave=enclave,
            research_signing_key=config.research_signing_key,
            research_key_id=config.research_key_id,
            pooled_oos_enabled=config.pooled_oos_enabled,
        )

        pipeline_result = pipeline_runner.run_pipeline(
            spec=compiled_spec,
            candles=train_and_val_candles,
            instrument=instrument,
            search_space=search_space,
            partition_epoch=config.partition_epoch,
            num_folds=scope.min_wfo_folds,
            placebo_trials=scope.min_placebo_trials,
            allow_test_shortfall=config.allow_test_shortfall,
            code_commit_hash=config.code_commit_hash,
            dataset_manifest_hash=config.dataset_manifest_hash,
            short_circuit_on_wfo_failure=True,
        )

        cross_instrument_wfo = []
        validation_data = instrument_validation_data or {}
        for instrument_key, (other_instrument, other_candles) in validation_data.items():
            canonical_key = f"{other_instrument.base}/{other_instrument.quote}".upper()
            compact_key = canonical_key.replace("/", "")
            if instrument_key.upper() not in (canonical_key, compact_key):
                raise ValueError(
                    f"Instrument validation key '{instrument_key}' must identify {canonical_key}"
                )
            allowed = {item.upper() for item in scope.allowed_instruments}
            if canonical_key not in allowed and compact_key not in allowed:
                raise ValueError(
                    f"Instrument {canonical_key} is outside the authorized research scope"
                )
            if other_instrument.specification_id == instrument.specification_id:
                raise ValueError(
                    f"Instrument validation data repeats primary instrument {canonical_key}"
                )
            result = pipeline_runner.wfo_orchestrator.evaluate_strategy(
                spec=compiled_spec,
                candles=other_candles,
                instrument=other_instrument,
                plan=plan,
            )
            cross_instrument_wfo.append((canonical_key, result))
        cross_instrument_sharpes = tuple(
            (key, result.mean_test_sharpe) for key, result in cross_instrument_wfo
        )
        cross_instruments_passed, _cross_diag = evaluate_cross_instrument_gate(
            cross_instrument_wfo,
            min_cross_instruments=config.min_cross_instruments,
            pooled_enabled=config.cross_instrument_pooled_enabled,
        )

        portfolio_check = None
        if self.portfolio_tracker is not None:
            cand_archetype = getattr(prompt_manifest, "theme", None)
            cand_instrument = getattr(prompt_manifest, "instrument", None)
            if not cand_instrument and hasattr(compiled_spec, "universe") and hasattr(compiled_spec.universe, "primary_symbol"):
                cand_instrument = compiled_spec.universe.primary_symbol
            cand_session = (
                compiled_spec.parameters.get("session")
                if hasattr(compiled_spec, "parameters") and isinstance(compiled_spec.parameters, dict)
                else None
            )

            portfolio_check = self.portfolio_tracker.check_candidate(
                candidate_key=compiled_spec.strategy_key,
                candidate_returns=dict(pipeline_result.wfo_result.test_period_returns),
                candidate_sharpe=pipeline_result.wfo_result.mean_test_sharpe,
                candidate_archetype=cand_archetype,
                candidate_instrument=cand_instrument,
                candidate_session=cand_session,
            )
            portfolio_passed = portfolio_check.is_accepted
        else:
            portfolio_passed = config.allow_missing_portfolio_check

        # 13. Surface immutable CandidateCard for Founder HITL Review
        proof = pipeline_result.holdout_proof
        holdout_trades = proof.holdout_trades if proof else 0
        holdout_sharpe = proof.holdout_sharpe if proof else Decimal("0")
        holdout_ret = proof.holdout_return_pct if proof else Decimal("0")
        holdout_exp = proof.holdout_expectancy if proof else Decimal("0")
        holdout_sig = proof.signature if proof else ""

        # Deflated Sharpe Ratio (DSR) using lineage multiplicity ledger
        total_test_trades = sum(f.test_trades for f in pipeline_result.wfo_result.fold_evaluations)
        test_sharpe = pipeline_result.wfo_result.mean_test_sharpe

        n_eff = self.multiplicity_tracker.calculate_n_eff(
            lineage_id, partition_epoch=config.partition_epoch
        )
        effective_sample_size = (
            total_test_trades
            if total_test_trades > 0
            else max(2, len(train_and_val_candles) // 5)
        )
        deflated_sharpe = calculate_deflated_sharpe(
            observed_sharpe=test_sharpe,
            effective_trials=n_eff,
            sample_size=max(effective_sample_size, 2),
        )

        # Confidence-interval lower bound for small sample size
        sharpe_lower = calculate_sharpe_confidence_lower(
            observed_sharpe=test_sharpe,
            num_trades=total_test_trades,
        )

        if config.allow_test_shortfall:
            deflated_sharpe_passed = deflated_sharpe > Decimal("0") or test_sharpe > Decimal("0")
            sharpe_ci_passed = test_sharpe > Decimal("0")
        else:
            deflated_sharpe_passed = deflated_sharpe > Decimal("0")
            if total_test_trades < 100:
                sharpe_ci_passed = sharpe_lower > Decimal("0")
            else:
                sharpe_ci_passed = test_sharpe > Decimal("0")

        # Cost stress test: require positive expectancy at 1.5x and report 2.0x
        cost_stress_results = pipeline_result.robustness_report.cost_stress
        stress_1_5 = next((s for s in cost_stress_results if s.multiplier == Decimal("1.5")), None)
        stress_2_0 = next((s for s in cost_stress_results if s.multiplier == Decimal("2.0")), None)

        expectancy_1_5x = stress_1_5.expectancy if stress_1_5 else Decimal("0")
        expectancy_2_0x = stress_2_0.expectancy if stress_2_0 else Decimal("0")

        cost_stress_passed = stress_1_5 is not None and expectancy_1_5x > Decimal("0")

        # Regime gate: strategy must have at least one validated regime with positive OOS Sharpe and min trades
        valid_regimes = pipeline_result.wfo_result.valid_regimes
        per_regime_sharpe = pipeline_result.wfo_result.per_regime_sharpe
        regime_gate_passed = True if config.allow_test_shortfall else len(valid_regimes) > 0

        # Overall validation gate check (Fail-closed: all gates required, zero special bypass)
        wfo_gate_passed = bool(
            pipeline_result.wfo_decision is not None and pipeline_result.wfo_decision.approved
        )
        plateau_results = pipeline_result.robustness_report.neighborhood_plateau
        plateau_gate_passed = all(p.is_plateau for p in plateau_results) if plateau_results else True
        robustness_gate_passed = bool(
            pipeline_result.robustness_decision is not None
            and pipeline_result.robustness_decision.approved
            and pipeline_result.robustness_report.placebo.passes_placebo
            and plateau_gate_passed
        )
        pipeline_state_ok = pipeline_result.final_state not in (
            StrategyState.REJECTED,
            StrategyState.FAILED,
        )
        all_phase1_gates_passed = (
            wfo_gate_passed
            and robustness_gate_passed
            and pipeline_state_ok
            and cross_instruments_passed
            and portfolio_passed
            and deflated_sharpe_passed
            and sharpe_ci_passed
            and cost_stress_passed
            and regime_gate_passed
        )

        if not all_phase1_gates_passed:
            final_state = StrategyState.REJECTED
            pipeline_result.final_state = StrategyState.REJECTED
        elif config.allow_test_shortfall or scope.min_placebo_trials < 1000:
            # ADR-24: Fast screening mode can NEVER advance to OOS_VALIDATED or PROMOTED
            final_state = StrategyState.ROBUSTNESS_TESTED
            pipeline_result.final_state = StrategyState.ROBUSTNESS_TESTED
        else:
            final_state = pipeline_result.final_state

        candidate_card = CandidateCard(
            strategy_id=compiled_spec.strategy_id,
            strategy_key=compiled_spec.strategy_key,
            hypothesis_id=hypo_id,
            hypothesis_lineage_id=lineage_id,
            structure_hash=compiled_spec.structure_hash,
            params_hash=compiled_spec.params_hash,
            wfo_folds=pipeline_result.wfo_result.num_folds,
            mean_test_sharpe=pipeline_result.wfo_result.mean_test_sharpe,
            wfo_efficiency_ratio=pipeline_result.wfo_result.wfo_efficiency_ratio,
            holdout_trades=holdout_trades,
            holdout_sharpe=holdout_sharpe,
            holdout_return_pct=holdout_ret,
            holdout_expectancy=holdout_exp,
            holdout_proof_signature=holdout_sig,
            final_state=final_state,
            wfo_test_trades=pipeline_result.wfo_result.total_test_trades,
            wfo_win_rate=pipeline_result.wfo_result.test_win_rate,
            wfo_expectancy=pipeline_result.wfo_result.test_expectancy,
            wfo_worst_drawdown_pct=pipeline_result.wfo_result.worst_test_drawdown_pct,
            cross_instrument_sharpes=cross_instrument_sharpes,
            portfolio_correlation=(
                portfolio_check.max_correlation_with_existing if portfolio_check else None
            ),
            is_enrolled_in_paper=False,
            is_enrolled_in_live=False,  # Live always requires founder DEC
            deflated_sharpe=deflated_sharpe,
            sharpe_confidence_lower=sharpe_lower,
            cost_stress_expectancy_1_5x=expectancy_1_5x,
            cost_stress_expectancy_2_0x=expectancy_2_0x,
            valid_regimes=valid_regimes,
            per_regime_sharpe=per_regime_sharpe,
        )

        # 14. Paper and live enrollment require a separate explicit founder action.
        assert candidate_card.is_enrolled_in_paper is False
        assert candidate_card.is_enrolled_in_live is False

        # Compute deterministic cycle fingerprint
        fingerprint = _compute_cycle_fingerprint(
            scope=scope,
            hypothesis=hypothesis,
            spec=compiled_spec,
            plan_cardinality=plan.plan_cardinality,
            mean_sharpe=pipeline_result.wfo_result.mean_test_sharpe,
            holdout_sharpe=holdout_sharpe,
            commit_hash=config.code_commit_hash,
            cross_instrument_sharpes=cross_instrument_sharpes,
        )

        cycle_output = FactoryCycleOutput(
            cycle_id=config.cycle_id,
            scope=scope,
            hypothesis=hypothesis,
            prompt_manifest=prompt_manifest,
            compiled_spec=compiled_spec,
            validation_plan=plan,
            pipeline_result=pipeline_result,
            candidate_card=candidate_card,
            cycle_fingerprint=fingerprint,
            cross_instrument_wfo=tuple(cross_instrument_wfo),
        )

        if self.funnel_tracker is not None:
            rejection_reason = None
            if not all_phase1_gates_passed:
                if not cross_instruments_passed:
                    rejection_reason = "CROSS_INSTRUMENT_FAIL_CLOSED"
                elif not portfolio_passed:
                    rejection_reason = "PORTFOLIO_CHECK_FAILED"
                elif not deflated_sharpe_passed:
                    rejection_reason = "DEFLATED_SHARPE_FAILED"
                elif not sharpe_ci_passed:
                    rejection_reason = "SHARPE_CONFIDENCE_INTERVAL_FAILED"
                elif not cost_stress_passed:
                    rejection_reason = "COST_STRESS_FRAGILITY"
                else:
                    rejection_reason = "PHASE1_GATES_REJECTED"
            is_fast_mode = bool(config.allow_test_shortfall or scope.min_placebo_trials < 1000)
            self.funnel_tracker.record_cycle_events(
                cycle_output,
                rejection_reason=rejection_reason,
                is_fast_mode=is_fast_mode,
                requested_theme=config.requested_theme,
                executed_theme=config.executed_theme,
                archetype=config.archetype,
                run_id=config.run_id,
            )

        return cycle_output

    def _extract_search_space_from_spec(self, spec: StrategySpec) -> SearchSpace:
        """
        Extract tunable parameters from StrategySpec to generate SearchSpace.

        For backward compatibility, generates a minimal search space with
        only the two most important tunable parameters (typically fast/slow periods).

        Args:
            spec: Compiled strategy specification

        Returns:
            SearchSpace with tunable parameter ranges, or empty if none found
        """
        parameters: list[ParameterRange] = []

        # Extract tunable parameters from feature inputs (EMA, SMA, Donchian, Bollinger, RSI, etc.)
        for feature_input in spec.inputs:
            feature_name = feature_input.feature.split("@")[0].lower()
            params = feature_input.params

            # Skip ATR volatility sizing to focus search budget on entry/exit triggers
            if "atr" in feature_name:
                continue

            for p_key in ("period", "window", "lookback", "fast_period"):
                if p_key in params:
                    try:
                        base_val = int(params[p_key])
                        step = max(1, base_val // 5)
                        values = tuple(max(2, base_val + off) for off in [-step, 0, step])
                        param_name = f"{feature_input.id}_{p_key}"
                        parameters.append(ParameterRange(param_name, values))
                        break
                    except (ValueError, KeyError):
                        pass

        # Limit to first 2 tunable parameters for backward compatibility (2x2 or 3x3 grid)
        # This keeps cardinality low (9 max) to match old hardcoded fallback
        parameters = parameters[:2]

        return SearchSpace(parameters=tuple(parameters))


def verify_bit_for_bit_replay(out1: FactoryCycleOutput, out2: FactoryCycleOutput) -> bool:
    """Verify bit-for-bit repeatability between two runs with identical inputs and seeds."""
    if out1.cycle_fingerprint != out2.cycle_fingerprint:
        return False
    if out1.compiled_spec.strategy_id != out2.compiled_spec.strategy_id:
        return False
    if out1.compiled_spec.structure_hash != out2.compiled_spec.structure_hash:
        return False
    if out1.compiled_spec.params_hash != out2.compiled_spec.params_hash:
        return False
    if out1.candidate_card.mean_test_sharpe != out2.candidate_card.mean_test_sharpe:
        return False
    if out1.candidate_card.wfo_efficiency_ratio != out2.candidate_card.wfo_efficiency_ratio:
        return False
    if out1.candidate_card.holdout_trades != out2.candidate_card.holdout_trades:
        return False
    if out1.candidate_card.holdout_sharpe != out2.candidate_card.holdout_sharpe:
        return False
    if out1.candidate_card.holdout_return_pct != out2.candidate_card.holdout_return_pct:
        return False
    if out1.candidate_card.holdout_expectancy != out2.candidate_card.holdout_expectancy:
        return False
    if not (
        out1.candidate_card.holdout_proof_signature and out2.candidate_card.holdout_proof_signature
    ):
        return False
    return out1.candidate_card.final_state == out2.candidate_card.final_state
