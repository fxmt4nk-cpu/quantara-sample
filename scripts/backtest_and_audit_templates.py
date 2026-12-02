#!/usr/bin/env python3
"""Run rigorous 5-fold Walk-Forward & Sentinel Gate A-E audit on 4 new strategy templates.

Evaluates:
1. london_orb_eurusd (EUR/USD)
2. sweep_break_xauusd (XAU/USD)
3. dual_thrust_xauusd (XAU/USD)
4. mtf_bollinger_rsi_gbpusd (GBP/USD)

Produces cryptographic EvidencePackets, holdout proofs, and pass/fail gate tables.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from uuid import uuid4

from quantara.factory.data_feed import get_instrument_specification, load_market_candles
from quantara.judge import HoldoutEnclaveService, HoldoutTicketIssuer
from quantara.pipeline import StrategyPipelineRunner
from quantara.strategies.templates import (
    build_dual_thrust_spec,
    build_london_orb_spec,
    build_mtf_bollinger_rsi_spec,
    build_sweep_break_spec,
)
from quantara.validation.types import ParameterRange, SearchSpace

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("backtest_audit")


def run_template_audit(
    template_name: str,
    spec_builder,
    symbol: str,
    search_space: SearchSpace,
    candle_count: int = 2000,
) -> dict:
    logger.info("==================================================================")
    logger.info("AUDITING CANDIDATE: %s on %s", template_name, symbol)
    logger.info("==================================================================")

    train_candles, holdout_candles = load_market_candles(symbol, count=candle_count)
    inst = get_instrument_specification(symbol)
    hypo_id = uuid4()
    lineage_id = uuid4()

    spec = spec_builder(
        strategy_key=template_name,
        hypothesis_id=hypo_id,
        hypothesis_lineage_id=lineage_id,
        instruments=(symbol,),
    )

    # Initialize enclave and ticket issuer for holdout evaluation
    issuer = HoldoutTicketIssuer()
    enclave_key = b"judge_enclave_master_hmac_key_2026"
    enclave = HoldoutEnclaveService(
        ticket_issuer=issuer,
        holdout_store={"epoch_2026_q1": holdout_candles},
        signing_key=enclave_key,
    )

    runner = StrategyPipelineRunner(
        ticket_issuer=issuer,
        enclave=enclave,
        research_signing_key=b"research-secret-key-32-byte-hash!",
    )

    result = runner.run_pipeline(
        spec=spec,
        candles=train_candles,
        instrument=inst,
        search_space=search_space,
        num_folds=5,
        placebo_trials=1000,
        allow_test_shortfall=True,
    )

    plateau_pass = True
    max_cliff_drop = Decimal("0")
    if result.robustness_report and result.robustness_report.neighborhood_plateau:
        plateau_pass = all(p.is_plateau for p in result.robustness_report.neighborhood_plateau)
        max_cliff_drop = max(
            (p.cliff_drop_pct for p in result.robustness_report.neighborhood_plateau),
            default=Decimal("0"),
        )

    cost_stress_passed = False
    if result.robustness_report and result.robustness_report.cost_stress:
        cost_stress_passed = result.robustness_report.cost_stress[-1].is_profitable

    summary = {
        "strategy_key": spec.strategy_key,
        "symbol": symbol,
        "final_state": result.final_state.value,
        "wfo_approved": bool(result.wfo_decision and result.wfo_decision.approved),
        "mean_test_sharpe": float(result.wfo_result.mean_test_sharpe) if result.wfo_result else 0.0,
        "wfo_efficiency": float(result.wfo_result.wfo_efficiency_ratio)
        if result.wfo_result
        else 0.0,
        "canary_passed": bool(
            result.robustness_report and result.robustness_report.canary.all_matched
        ),
        "cost_stress_passed": cost_stress_passed,
        "placebo_passed": bool(
            result.robustness_report and result.robustness_report.placebo.passes_placebo
        ),
        "placebo_p_value": float(result.robustness_report.placebo.p_value)
        if result.robustness_report
        else 1.0,
        "plateau_passed": plateau_pass,
        "max_cliff_drop": float(max_cliff_drop),
        "holdout_sharpe": float(result.holdout_proof.holdout_sharpe)
        if result.holdout_proof
        else 0.0,
        "deflated_sharpe": float(result.holdout_proof.deflated_sharpe)
        if result.holdout_proof
        else 0.0,
    }
    return summary


def main() -> None:
    suite = [
        (
            "london_orb_eurusd",
            lambda **kwargs: build_london_orb_spec(
                sweep_lookback=16,
                sweep_hold_bars=4,
                stop_atr_k=Decimal("1.5"),
                **kwargs,
            ),
            "EUR/USD",
            SearchSpace(
                parameters=(
                    ParameterRange("sweep_lookback", (12, 16, 20)),
                    ParameterRange("sweep_hold_bars", (3, 4, 5)),
                )
            ),
        ),
        (
            "sweep_break_xauusd",
            lambda **kwargs: build_sweep_break_spec(
                int_len=5,
                atr_period=14,
                stop_atr_k=Decimal("1.5"),
                trail_atr_k=Decimal("2.0"),
                use_mtf_bias=False,
                **kwargs,
            ),
            "XAU/USD",
            SearchSpace(
                parameters=(
                    ParameterRange("int_len", (3, 5, 7)),
                    ParameterRange("atr_period", (10, 14, 20)),
                )
            ),
        ),
        (
            "dual_thrust_xauusd",
            lambda **kwargs: build_dual_thrust_spec(
                lookback=20,
                k1=Decimal("0.5"),
                k2=Decimal("0.5"),
                stop_atr_k=Decimal("2.0"),
                **kwargs,
            ),
            "XAU/USD",
            SearchSpace(
                parameters=(
                    ParameterRange("lookback", (15, 20, 25)),
                    ParameterRange("k1", (Decimal("0.4"), Decimal("0.5"), Decimal("0.6"))),
                )
            ),
        ),
        (
            "mtf_bollinger_rsi_gbpusd",
            lambda **kwargs: build_mtf_bollinger_rsi_spec(
                bias_fast=20,
                bias_slow=50,
                rsi_oversold=28,
                stop_atr_k=Decimal("2.0"),
                **kwargs,
            ),
            "GBP/USD",
            SearchSpace(
                parameters=(
                    ParameterRange("rsi_oversold", (25, 28, 30)),
                    ParameterRange("bollinger_period", (15, 20, 25)),
                )
            ),
        ),
    ]

    results = []
    for name, builder, sym, space in suite:
        try:
            res = run_template_audit(name, builder, sym, space)
            results.append(res)
        except Exception as e:
            logger.error("Failed auditing %s: %s", name, e, exc_info=True)
            results.append(
                {"strategy_key": name, "symbol": sym, "error": str(e), "final_state": "ERROR"}
            )

    print("\n" + "=" * 95)
    print("                      SENTINEL GATE A-E AUDIT SCORECARD")
    print("=" * 95)
    print(
        f"{'Strategy':<25} | {'Symbol':<8} | {'State':<13} | {'WFO SR':<7} | {'OOS SR':<7} | {'DSR':<6} | {'Gates'}"
    )
    print("-" * 95)
    for r in results:
        if "error" in r:
            print(
                f"{r['strategy_key']:<25} | {r['symbol']:<8} | {'ERROR':<13} | {'N/A':<7} | {'N/A':<7} | {'N/A':<6} | ❌ {r['error']}"
            )
            continue
        gates_str = (
            f"WFO:{'✅' if r['wfo_approved'] else '❌'} "
            f"Plac:{'✅' if r['placebo_passed'] else '❌'} "
            f"Plat:{'✅' if r['plateau_passed'] else '❌'} "
            f"Cost:{'✅' if r['cost_stress_passed'] else '❌'} "
            f"Can:{'✅' if r['canary_passed'] else '❌'}"
        )
        print(
            f"{r['strategy_key']:<25} | {r['symbol']:<8} | {r['final_state']:<13} | {r['mean_test_sharpe']:<7.2f} | {r['holdout_sharpe']:<7.2f} | {r['deflated_sharpe']:<6.2f} | {gates_str}"
        )
    print("=" * 95)


if __name__ == "__main__":
    main()
