#!/usr/bin/env python3
"""5-Gate Alpha Factory WFO Evaluator for Promoted Candidates (ADR-10, ADR-13, ADR-15).

Executes adversarial 5-fold Walk-Forward Optimization across 20,000 institutional candles
on promoted crawler discoveries, verifies parameter stability and holdout performance,
and broadcasts institutional verdict cards to Discord (#discovery-feed & #judge-verdicts).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

_repo_root = Path(__file__).resolve().parent.parent
_src_dir = _repo_root / "src"
if str(_src_dir) not in sys.path:
    sys.path.insert(0, str(_src_dir))

from dotenv import load_dotenv

load_dotenv(_repo_root / ".env.research", override=True)
load_dotenv(_repo_root / ".env", override=True)

from quantara.control.discord_transport import DiscordTransport
from quantara.factory.data_feed import get_instrument_specification, load_market_candles
from quantara.judge.enclave import HoldoutEnclaveService
from quantara.judge.policy import JudgePolicyEngine
from quantara.judge.tickets import HoldoutTicketIssuer
from quantara.judge.types import StrategyState
from quantara.pipeline import StrategyPipelineRunner
from quantara.strategies.spec import StrategySpec, parse_strategy_spec
from quantara.validation.ledger import LineageMultiplicityTracker
from quantara.validation.types import ParameterRange, SearchSpace

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] quantara.wfo_runner: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("quantara.wfo_runner")


def run_wfo_for_spec(spec_path: Path, candle_count: int = 20000, fast_mode: bool = False) -> None:
    """Run full 5-Gate WFO and holdout evaluation on a given StrategySpec file."""
    if not spec_path.exists():
        logger.error("Spec file not found: %s", spec_path)
        return

    raw_text = spec_path.read_text(encoding="utf-8")
    spec = parse_strategy_spec(raw_text)
    sym = spec.universe.instruments[0]

    logger.info("==================================================================")
    logger.info("🧪 5-GATE WFO EVALUATION: %s on %s", spec.strategy_key, sym)
    logger.info("==================================================================")

    # 1. Load Market Candles & Instrument Specs
    inst = get_instrument_specification(sym)
    train_candles, holdout_candles = load_market_candles(
        symbol=sym, count=candle_count, holdout_ratio=0.3
    )
    logger.info(
        "Prepared candles for %s: %d Train/WFO bars, %d Sealed Holdout bars",
        sym,
        len(train_candles),
        len(holdout_candles),
    )

    # 2. Build SearchSpace based on spec parameters
    param_ranges = []
    if "fast_period" in spec.parameters and "slow_period" in spec.parameters:
        fp = int(spec.parameters["fast_period"])
        sp = int(spec.parameters["slow_period"])
        param_ranges.append(
            ParameterRange("fast_period", (max(3, fp - 2), fp, fp + 2))
        )
        param_ranges.append(
            ParameterRange("slow_period", (max(fp + 5, sp - 5), sp, sp + 5))
        )
    if "atr_period" in spec.parameters:
        param_ranges.append(ParameterRange("stop_atr_k", ("1.5", "2.0", "2.5")))

    if not param_ranges:
        param_ranges.append(ParameterRange("stop_atr_k", ("1.5", "2.0", "2.5")))

    search_space = SearchSpace(parameters=tuple(param_ranges))

    # 3. Initialize Pipeline Components
    multiplicity_tracker = LineageMultiplicityTracker()
    ticket_issuer = HoldoutTicketIssuer()
    holdout_store_data = {"2026-11-HOLD": holdout_candles}
    enclave = HoldoutEnclaveService(
        ticket_issuer=ticket_issuer,
        holdout_store=holdout_store_data,
        signing_key=b"judge-secret-kms-enclave-key-test-32b!",
        key_id="judge_kms_v1",
    )
    judge_engine = JudgePolicyEngine(
        signing_secret=b"research-secret-signing-key-test-32b!",
        enclave_signing_key=b"judge-secret-kms-enclave-key-test-32b!",
        require_signatures=True,
    )

    pipeline_runner = StrategyPipelineRunner(
        multiplicity_tracker=multiplicity_tracker,
        judge_engine=judge_engine,
        ticket_issuer=ticket_issuer,
        enclave=enclave,
        research_signing_key=b"research-secret-signing-key-test-32b!",
        research_key_id="research_worker_primary_2026",
    )

    # 4. Execute 5-Gate Pipeline
    logger.info("Executing 5-Fold Walk-Forward Optimization across %d folds...", 5)
    res = pipeline_runner.run_pipeline(
        spec=spec,
        candles=train_candles,
        instrument=inst,
        search_space=search_space,
        partition_epoch="2026-11-HOLD",
        num_folds=5,
        placebo_trials=100 if fast_mode else 1000,
        allow_test_shortfall=fast_mode,
        code_commit_hash="alpha_factory_wfo_runner",
        dataset_manifest_hash=f"manifest_{sym.replace('/', '_').lower()}_{len(train_candles)}b",
    )

    wfo = res.wfo_result
    fold_sharpes = [f"{float(f.test_sharpe):.2f}" for f in wfo.fold_evaluations]
    holdout_sharpe = float(res.holdout_proof.holdout_metrics.sharpe_ratio) if res.holdout_proof else 0.0
    holdout_trades = res.holdout_proof.holdout_metrics.total_trades if res.holdout_proof else 0
    holdout_pnl = float(res.holdout_proof.holdout_metrics.net_pnl) if res.holdout_proof else 0.0

    logger.info("==================================================================")
    logger.info("📊 WFO VERDICT: State=%s", res.final_state.value)
    logger.info("  -> Mean Test Sharpe: %.2f | Fold Sharpes: %s", float(wfo.mean_test_sharpe), fold_sharpes)
    logger.info("  -> WFO Efficiency Ratio: %.2f | Total Test Trades: %d", float(wfo.wfo_efficiency_ratio), wfo.total_test_trades)
    logger.info("  -> Sealed Holdout (6,000 bars): Sharpe=%.2f, Trades=%d, Net PnL=$%.2f", holdout_sharpe, holdout_trades, holdout_pnl)
    logger.info("==================================================================")

    # 5. Outbound Discord Verdict Card
    try:
        discord = DiscordTransport()
        is_pass = res.final_state == StrategyState.OOS_VALIDATED
        color = 0x00FF88 if is_pass else 0xFF4444
        badge = "🟢 PASSED (OOS_VALIDATED)" if is_pass else f"🔴 {res.final_state.value}"

        embed = {
            "title": f"🏛️ 5-Gate Institutional Verdict: {spec.strategy_key}",
            "description": f"Completed 5-fold Walk-Forward Optimization and Sealed Holdout audit on **{sym}** across 20,000 institutional bars.",
            "color": color,
            "fields": [
                {"name": "Final Gate State", "value": f"**{badge}**", "inline": True},
                {"name": "Market / Asset", "value": f"`{sym}`", "inline": True},
                {"name": "WFO Folds", "value": "5 Folds (Purged & Embargoed)", "inline": True},
                {"name": "Mean Test Sharpe", "value": f"`{float(wfo.mean_test_sharpe):.2f}`", "inline": True},
                {"name": "Fold Test Sharpes", "value": f"`{fold_sharpes}`", "inline": True},
                {"name": "WFO Efficiency Ratio", "value": f"`{float(wfo.wfo_efficiency_ratio):.2f}`", "inline": True},
                {"name": "Total WFO Trades", "value": str(wfo.total_test_trades), "inline": True},
                {"name": "Holdout Sharpe (6,000 bars)", "value": f"`{holdout_sharpe:.2f}`", "inline": True},
                {"name": "Holdout Net PnL", "value": f"`${holdout_pnl:,.2f}`", "inline": True},
            ],
            "footer": {"text": "Quantara 5-Gate Institutional Validation Engine • ADR-10/13/15"},
        }
        discord.post_embed("judge-verdicts", embed)
        discord.post_embed("discovery-feed", embed)
        logger.info("Dispatched institutional verdict card to Discord (#judge-verdicts, #discovery-feed)")
    except Exception as d_err:
        logger.warning("Discord dispatch error: %s", d_err)


def main() -> None:
    parser = argparse.ArgumentParser(description="5-Gate WFO Evaluator for Promoted Candidates")
    parser.add_argument("--spec", type=str, default="", help="Path to strategy spec file")
    parser.add_argument("--fast", action="store_true", help="Fast mode for rapid sanity checks")
    parser.add_argument("--all-promoted", action="store_true", help="Evaluate all promoted specs")
    args = parser.parse_args()

    specs_dir = _repo_root / "src/quantara/strategies/specs"

    if args.all_promoted:
        targets = [
            specs_dir / "scraped_macd_ema_btcusd.json",
            specs_dir / "scraped_notanothersmaoffsetstrategylite_usdjpy.json",
        ]
        for t in targets:
            run_wfo_for_spec(t, fast_mode=args.fast)
    elif args.spec:
        run_wfo_for_spec(Path(args.spec), fast_mode=args.fast)
    else:
        # Default: evaluate both newly promoted candidates
        run_wfo_for_spec(specs_dir / "scraped_macd_ema_btcusd.json", fast_mode=args.fast)
        run_wfo_for_spec(specs_dir / "scraped_notanothersmaoffsetstrategylite_usdjpy.json", fast_mode=args.fast)


if __name__ == "__main__":
    main()
