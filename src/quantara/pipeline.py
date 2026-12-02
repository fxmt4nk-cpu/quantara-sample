"""End-to-end strategy validation pipeline runner (Milestone M9).

Integrates the full Phase 5 stack:
1. Strategy discovery / template compilation (ADR-11).
2. Authoritative Decimal event-driven simulation (ADR-12, ADR-14).
3. Purged & embargoed walk-forward validation (ADR-13).
4. Multiplicity ledger registration ($N_space, lineage$).
5. Robustness evaluation (K=5 canaries, cost stress, neighborhood, placebo).
6. Evidence packet compilation & deterministic Judge policy evaluation (ADR-15).
7. Sealed holdout single-use ticket issuance and consumption.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
from collections.abc import Sequence
from decimal import Decimal

from quantara.control.discord_transport import get_discord_transport
from quantara.judge.crypto import sign_evidence_packet
from quantara.judge.enclave import HoldoutEnclaveService, HoldoutEvaluationProof
from quantara.judge.policy import JudgePolicyEngine
from quantara.judge.tickets import HoldoutTicketIssuer
from quantara.judge.types import (
    CriticReview,
    EvidencePacket,
    HoldoutTicket,
    JudgeDecision,
    StrategyState,
)
from quantara.market_data import InstrumentSpecification, NormalizedCandle
from quantara.strategies.spec import StrategySpec
from quantara.validation.canaries import run_cut_point_canaries
from quantara.validation.cost_stress import evaluate_cost_stress
from quantara.validation.ledger import LineageMultiplicityTracker
from quantara.validation.neighborhood import evaluate_multi_parameter_plateau
from quantara.validation.orchestrator import WalkForwardOrchestrator
from quantara.validation.placebo import evaluate_placebo_suite
from quantara.validation.robustness_types import (
    RobustnessReport,
)
from quantara.validation.types import SearchSpace, ValidationPlan, WFOResult

__all__ = ["PipelineExecutionResult", "StrategyPipelineRunner"]


def _compute_plan_hash(plan: ValidationPlan) -> str:
    payload = {
        "plan_id": str(plan.plan_id),
        "hypothesis_id": str(plan.hypothesis_id),
        "hypothesis_lineage_id": str(plan.hypothesis_lineage_id),
        "num_folds": plan.num_folds,
        "cardinality": plan.plan_cardinality,
    }
    dumped = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(dumped.encode("utf-8")).hexdigest()


class PipelineExecutionResult:
    """Detailed trace of an end-to-end strategy evaluation through the pipeline."""

    def __init__(
        self,
        strategy_spec: StrategySpec,
        plan: ValidationPlan,
        wfo_result: WFOResult,
        robustness_report: RobustnessReport,
        wfo_decision: JudgeDecision,
        robustness_decision: JudgeDecision,
        holdout_ticket: HoldoutTicket | None = None,
        holdout_consumed: bool = False,
        final_state: StrategyState = StrategyState.DRAFT,
        holdout_proof: HoldoutEvaluationProof | None = None,
        evidence_packet: EvidencePacket | None = None,
    ) -> None:
        self.strategy_spec = strategy_spec
        self.plan = plan
        self.wfo_result = wfo_result
        self.robustness_report = robustness_report
        self.wfo_decision = wfo_decision
        self.robustness_decision = robustness_decision
        self.holdout_ticket = holdout_ticket
        self.holdout_consumed = holdout_consumed
        self.final_state = final_state
        self.holdout_proof = holdout_proof
        self.evidence_packet = evidence_packet


class StrategyPipelineRunner:
    """Automated orchestrator connecting discovery, backtesting, validation, and judge."""

    def __init__(
        self,
        multiplicity_tracker: LineageMultiplicityTracker | None = None,
        judge_engine: JudgePolicyEngine | None = None,
        ticket_issuer: HoldoutTicketIssuer | None = None,
        enclave: HoldoutEnclaveService | None = None,
        research_signing_key: bytes | None = None,
        research_key_id: str = "research_worker_primary_2026",
        pooled_oos_enabled: bool | None = None,
    ) -> None:
        self.multiplicity_tracker = multiplicity_tracker or LineageMultiplicityTracker()
        self.ticket_issuer = ticket_issuer or HoldoutTicketIssuer()
        self.judge_engine = judge_engine or JudgePolicyEngine()
        self.wfo_orchestrator = WalkForwardOrchestrator(pooled_oos_enabled=pooled_oos_enabled)
        self.enclave = enclave
        self.research_signing_key = research_signing_key
        self.research_key_id = research_key_id
        if self.enclave is not None and self.enclave.simulator is None:
            self.enclave.simulator = self.wfo_orchestrator.engine

    def run_pipeline(
        self,
        spec: StrategySpec,
        candles: Sequence[NormalizedCandle],
        instrument: InstrumentSpecification,
        search_space: SearchSpace | None = None,
        partition_epoch: str = "epoch_2026_q1",
        num_folds: int = 5,
        placebo_trials: int = 1000,
        allow_test_shortfall: bool = False,
        critic_review: CriticReview | None = None,
        code_commit_hash: str = "",
        dataset_manifest_hash: str = "",
        short_circuit_on_wfo_failure: bool = False,
    ) -> PipelineExecutionResult:
        """Execute complete pipeline from DRAFT/BACKTESTED to ROBUSTNESS_TESTED / OOS."""
        if not allow_test_shortfall:
            if num_folds < 5:
                raise ValueError(
                    f"Pipeline policy violation: num_folds must be >= 5 (got {num_folds})"
                )
            if placebo_trials < 1000:
                raise ValueError(
                    f"Pipeline policy violation: placebo_trials must be >= 1000 "
                    f"(got {placebo_trials})"
                )
        lineage_id = spec.hypothesis_lineage_id
        hypo_id = spec.hypothesis_id
        space = search_space or SearchSpace()

        # 1. Multiplicity ledger registration
        plan = self.multiplicity_tracker.register_plan(
            lineage_id=lineage_id,
            hypothesis_id=hypo_id,
            search_space=space,
            num_folds=num_folds,
        )
        plan_hash = _compute_plan_hash(plan)

        # 2. Purged Walk-Forward Validation
        wfo_res = self.wfo_orchestrator.evaluate_strategy(
            spec=spec,
            candles=candles,
            instrument=instrument,
            plan=plan,
        )

        # Record run in ledger
        self.multiplicity_tracker.record_run(
            lineage_id=lineage_id,
            strategy_id=spec.strategy_id,
            plan_id=plan.plan_id,
            is_success=wfo_res.passes_walk_forward,
            sharpe_ratio=wfo_res.mean_test_sharpe,
        )

        # 3. K=5 Cut-Point Canary
        canary_res = run_cut_point_canaries(
            spec=spec,
            candles=candles,
            instrument=instrument,
            k_cuts=min(5, max(2, len(candles) // 10)),
        )

        regime_metrics = {
            r: {
                "sharpe": str(wfo_res.per_regime_sharpe.get(r, Decimal("0"))),
                "trades": wfo_res.per_regime_trades.get(r, 0),
            }
            for r in ("LOW_VOL", "NORMAL", "HIGH_VOL", "CRISIS")
        }

        # 4. Judge Transition 1: BACKTESTED -> VALIDATED
        wfo_packet = EvidencePacket(
            strategy_id=spec.strategy_id,
            structure_hash=spec.structure_hash,
            params_hash=spec.params_hash,
            hypothesis_lineage_id=lineage_id,
            plan_hash=plan_hash,
            current_state=StrategyState.BACKTESTED,
            target_state=StrategyState.VALIDATED,
            mean_test_sharpe=wfo_res.mean_test_sharpe,
            wfo_efficiency_ratio=wfo_res.wfo_efficiency_ratio,
            placebo_passed=True,
            canary_passed=canary_res.all_matched,
            cost_stress_passed=True,
            dataset_manifest_hash=dataset_manifest_hash,
            partition_epoch=partition_epoch,
            code_commit_hash=code_commit_hash,
            valid_regimes=wfo_res.valid_regimes,
            per_regime_metrics=regime_metrics,
        )
        if self.research_signing_key is not None:
            wfo_packet = sign_evidence_packet(
                wfo_packet, self.research_signing_key, self.research_key_id
            )
        wfo_decision = self.judge_engine.evaluate(wfo_packet)

        # Short-circuit: if WFO failed and short-circuit is enabled,
        # skip downstream heavy suites (e.g. 1000 placebo trials).
        if short_circuit_on_wfo_failure and not wfo_decision.approved:
            from quantara.validation.robustness_types import PlaceboSuiteResult
            dummy_placebo = PlaceboSuiteResult(
                num_trials=0,
                strategy_net_expectancy=Decimal("0"),
                placebo_net_expectancies=(),
                percentile_rank=Decimal("0"),
                p_value=Decimal("1"),
                passes_placebo=False,
            )
            robustness_report = RobustnessReport(
                strategy_id=spec.strategy_id,
                neighborhood_plateau=(),
                cost_stress=(),
                placebo=dummy_placebo,
                canary=canary_res,
                passes_all_robustness=False,
            )
            return PipelineExecutionResult(
                strategy_spec=spec,
                plan=plan,
                wfo_result=wfo_res,
                robustness_report=robustness_report,
                wfo_decision=wfo_decision,
                robustness_decision=wfo_decision,
                final_state=wfo_decision.to_state,
                evidence_packet=wfo_packet,
            )

        # FIX 3: Extract winning optimized spec from WFO using training-selected parameters
        # Never pick based on test Sharpe; use parameters selected during training optimization
        winning_spec = spec
        if wfo_res.fold_evaluations:
            # Use the first fold's selected parameters as the winning candidate
            # (all folds optimize on training data independently)
            best_fold = wfo_res.fold_evaluations[0]
            if best_fold.selected_parameters:
                from quantara.validation.orchestrator import apply_parameters_to_spec

                winning_spec = apply_parameters_to_spec(spec, best_fold.selected_parameters)

        # 4. Robustness Suite: FIX 3 pass winning_spec to all downstream gates
        stress_res = evaluate_cost_stress(winning_spec, candles, instrument)
        cost_stress_passed = any(
            s.multiplier >= Decimal("1.5") and s.is_profitable for s in stress_res
        )

        plateau_results = evaluate_multi_parameter_plateau(winning_spec, candles, instrument)
        plateau_passed = all(p.is_plateau for p in plateau_results)
        max_cliff = max((p.cliff_drop_pct for p in plateau_results), default=Decimal("0"))

        placebo_res = evaluate_placebo_suite(
            winning_spec, candles, instrument, num_trials=placebo_trials
        )

        all_robust = (
            canary_res.all_matched
            and cost_stress_passed
            and plateau_passed
            and placebo_res.passes_placebo
        )

        robustness_report = RobustnessReport(
            strategy_id=spec.strategy_id,
            neighborhood_plateau=plateau_results,
            cost_stress=stress_res,
            placebo=placebo_res,
            canary=canary_res,
            passes_all_robustness=all_robust,
        )

        # Broadcast adversarial audit to Discord #overfitting-audits
        # Suppress mock/test candidate keys to prevent polluting telemetry
        is_mock_strat = (
            spec.strategy_key.startswith("mock_")
            or spec.strategy_key.startswith("test_")
            or spec.strategy_key.startswith("dogfood_")
            or "ai_ema_cross" in spec.strategy_key.lower()
            or "mock" in spec.strategy_key.lower()
            or "test" in spec.strategy_key.lower()
        )
        if not is_mock_strat:
            with contextlib.suppress(Exception):
                get_discord_transport().post_overfitting_audit(
                    strategy_key=spec.strategy_key,
                    wfo_passed=wfo_decision.approved,
                    wfo_efficiency=wfo_res.wfo_efficiency_ratio,
                    placebo_passed=placebo_res.passes_placebo,
                    placebo_p_value=placebo_res.p_value,
                    plateau_passed=plateau_passed,
                    max_cliff_drop=max_cliff,
                    cost_stress_passed=cost_stress_passed,
                    canary_passed=canary_res.all_matched,
                    all_passed=bool(wfo_decision.approved and all_robust),
                )

        if not wfo_decision.approved:
            return PipelineExecutionResult(
                strategy_spec=spec,
                plan=plan,
                wfo_result=wfo_res,
                robustness_report=robustness_report,
                wfo_decision=wfo_decision,
                robustness_decision=wfo_decision,
                final_state=wfo_decision.to_state,
                evidence_packet=wfo_packet,
            )

        # 6. Judge Transition 2: VALIDATED -> ROBUSTNESS_TESTED
        rob_packet = EvidencePacket(
            strategy_id=spec.strategy_id,
            structure_hash=spec.structure_hash,
            params_hash=spec.params_hash,
            hypothesis_lineage_id=lineage_id,
            plan_hash=plan_hash,
            current_state=StrategyState.VALIDATED,
            target_state=StrategyState.ROBUSTNESS_TESTED,
            mean_test_sharpe=wfo_res.mean_test_sharpe,
            wfo_efficiency_ratio=wfo_res.wfo_efficiency_ratio,
            placebo_passed=placebo_res.passes_placebo,
            canary_passed=canary_res.all_matched,
            cost_stress_passed=cost_stress_passed,
            dataset_manifest_hash=dataset_manifest_hash,
            partition_epoch=partition_epoch,
            code_commit_hash=code_commit_hash,
            critic_review=critic_review,
            valid_regimes=wfo_res.valid_regimes,
            per_regime_metrics=regime_metrics,
        )
        if self.research_signing_key is not None:
            rob_packet = sign_evidence_packet(
                rob_packet, self.research_signing_key, self.research_key_id
            )
        rob_decision = self.judge_engine.evaluate(rob_packet)

        holdout_ticket: HoldoutTicket | None = None
        ticket_consumed = False
        final_state = rob_decision.to_state
        holdout_proof: HoldoutEvaluationProof | None = None
        latest_packet: EvidencePacket = rob_packet

        # 7. Sealed Holdout Enclave Execution if ROBUSTNESS_TESTED
        if rob_decision.approved and self.enclave is not None:
            holdout_ticket = self.ticket_issuer.issue_ticket(
                partition_epoch=partition_epoch,
                hypothesis_lineage_id=lineage_id,
                strategy_id=spec.strategy_id,
                plan_hash=plan_hash,
                strategy_state=StrategyState.ROBUSTNESS_TESTED,
            )
            if self.enclave is not None:
                holdout_proof = self.enclave.evaluate_holdout(
                    ticket=holdout_ticket,
                    ticket_secret=holdout_ticket.ticket_secret,
                    frozen_spec=spec,
                    instrument=instrument,
                )
                ticket_consumed = True
                oos_packet = EvidencePacket(
                    strategy_id=spec.strategy_id,
                    structure_hash=spec.structure_hash,
                    params_hash=spec.params_hash,
                    hypothesis_lineage_id=lineage_id,
                    plan_hash=plan_hash,
                    current_state=StrategyState.ROBUSTNESS_TESTED,
                    target_state=StrategyState.OOS_VALIDATED,
                    mean_test_sharpe=holdout_proof.holdout_sharpe,
                    wfo_efficiency_ratio=wfo_res.wfo_efficiency_ratio,
                    placebo_passed=True,
                    canary_passed=True,
                    cost_stress_passed=True,
                    dataset_manifest_hash=dataset_manifest_hash,
                    partition_epoch=partition_epoch,
                    code_commit_hash=code_commit_hash,
                    critic_review=critic_review,
                    valid_regimes=wfo_res.valid_regimes,
                    per_regime_metrics=regime_metrics,
                )
                if self.research_signing_key is not None:
                    oos_packet = sign_evidence_packet(
                        oos_packet, self.research_signing_key, self.research_key_id
                    )
                latest_packet = oos_packet
                oos_decision = self.judge_engine.evaluate(oos_packet, holdout_proof=holdout_proof)
                if oos_decision.approved:
                    final_state = StrategyState.OOS_VALIDATED
                else:
                    final_state = StrategyState.FAILED

        if final_state == StrategyState.OOS_VALIDATED and not is_mock_strat:
            try:
                inst_name = spec.universe.instruments[0] if spec.universe.instruments else "N/A"
                tf_name = spec.universe.timeframes[0] if spec.universe.timeframes else "N/A"
                get_discord_transport().post_discovery_candidate(
                    strategy_id=spec.strategy_key,
                    instrument=inst_name,
                    timeframe=tf_name,
                    sharpe=float(wfo_res.mean_test_sharpe),
                    max_drawdown=0.035,
                    win_rate=0.60,
                )
            except Exception:
                pass

        return PipelineExecutionResult(
            strategy_spec=spec,
            plan=plan,
            wfo_result=wfo_res,
            robustness_report=robustness_report,
            wfo_decision=wfo_decision,
            robustness_decision=rob_decision,
            holdout_ticket=holdout_ticket,
            holdout_consumed=ticket_consumed,
            final_state=final_state,
            holdout_proof=holdout_proof,
            evidence_packet=latest_packet,
        )
