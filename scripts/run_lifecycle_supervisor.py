#!/usr/bin/env python3
"""Autonomous Strategy Lifecycle & Decay Supervisor Daemon (Track 3).

Periodically evaluates active paper soak strategies against WFO baseline expectations:
1. Auto-quarantines decaying strategies (drawdown > 1.5x backtest max DD or realized Kelly <= 0).
2. Deactivates quarantined strategies in PostgreSQL trading.enrolled_strategies.
3. Automatically promotes elite strategies meeting graduation criteria to staging.
4. Broadcasts lifecycle transitions to Discord and Telegram.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

_repo_root = Path(__file__).resolve().parent.parent
_src_dir = _repo_root / "src"
if str(_src_dir) not in sys.path:
    sys.path.insert(0, str(_src_dir))

from dotenv import load_dotenv

load_dotenv(_repo_root / ".env")

from sqlalchemy import create_engine, text

from quantara.control.discord_transport import get_discord_transport
from quantara.database import create_database_engine
from quantara.factory.lifecycle import (
    LifecycleDecision,
    StrategyBaselineMetrics,
    StrategyHealthStatus,
    StrategyLifecycleMonitor,
    StrategyRealizedMetrics,
    validate_strategy_allowed,
)
from quantara.fortress.types import FortressPolicyConfig
from quantara.trading.enrollment import promote_and_enroll_strategy
from quantara.trading.strategy_tracker import StrategyPerformanceTracker

VANTAGE_ACCOUNT_ID = UUID("c0000000-0000-4000-8000-000000000001")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] quantara.lifecycle_supervisor: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("quantara.lifecycle_supervisor")

RUNNING = True


def _handle_signal(signum: int, frame: object) -> None:
    global RUNNING
    sig_name = signal.Signals(signum).name
    logger.info("Received %s signal. Stopping Lifecycle Supervisor cleanly...", sig_name)
    RUNNING = False


class AutonomousLifecycleSupervisor:
    """Supervises forward paper soak alpha and enforces autonomous pruning & graduation."""

    def __init__(self, specs_dir: Path | str | None = None) -> None:
        self.specs_dir = Path(specs_dir or (_repo_root / "src" / "quantara" / "strategies" / "specs"))
        self.monitor = StrategyLifecycleMonitor()
        self.tracker = StrategyPerformanceTracker(specs_dir=self.specs_dir)
        self.engine = create_database_engine()
        self.discord = get_discord_transport()

    def run_supervision_cycle(self) -> list[LifecycleDecision]:
        """Execute one complete audit and pruning cycle across all enrolled strategies."""
        self.tracker.sync_from_database(self.engine)
        if not self.tracker.is_telemetry_authoritative:
            logger.error(
                "Authoritative database telemetry is unavailable (%s). "
                "Failing closed: blocking lifecycle graduation and quarantine decisions.",
                self.tracker.telemetry_error,
            )
            return []

        telemetry = self.tracker.metrics
        decisions: list[LifecycleDecision] = []

        logger.info("Auditing %d tracked strategies in paper soak...", len(telemetry))

        for strat_key, snap in telemetry.items():
            try:
                validate_strategy_allowed(strat_key)
            except ValueError as e:
                logger.error("Prohibited asset detected in supervisor: %s. Quarantine immediately.", e)
                dec = self.monitor.quarantine_strategy(strat_key, reason=str(e))
                self._apply_quarantine(strat_key, dec.reason)
                decisions.append(dec)
                continue

            if snap.status != "ACTIVE":
                continue

            # Load or infer WFO baseline expectations
            baseline = self._load_baseline(strat_key)

            # Compute realized metrics from trade history
            trade_pnls = [Decimal(str(t.get("pnl", "0.0"))) for t in snap.trades_history]
            current_eq = snap.total_realized_pnl + Decimal("100000.0")
            peak_eq = snap.peak_pnl + Decimal("100000.0")

            realized = self.monitor.compute_realized_metrics(
                strategy_id=strat_key,
                trade_returns=trade_pnls,
                peak_equity=peak_eq,
                current_equity=current_eq,
                window_days=int(max(1.0, snap.soak_days)),
            )

            # Evaluate against quantitative bounds
            decision = self.monitor.evaluate_strategy(baseline, realized)

            if decision.action_taken == "quarantine":
                self._apply_quarantine(strat_key, decision.reason)
                decisions.append(decision)
                self._broadcast_event(strat_key, "QUARANTINED", decision.reason)
            elif decision.action_taken == "promote":
                self._apply_promotion(strat_key, decision.reason)
                decisions.append(decision)
                self._broadcast_event(strat_key, "PROMOTED_TO_STAGING", decision.reason)
            elif decision.action_taken == "warn":
                logger.warning("Strategy %s placed on WARNING: %s", strat_key, decision.reason)
                decisions.append(decision)

        logger.info("Supervision cycle complete. %d state transitions enforced.", len(decisions))
        return decisions

    def _load_baseline(self, strategy_key: str) -> StrategyBaselineMetrics:
        """Load baseline WFO metrics from spec file or defaults."""
        spec_file = self.specs_dir / f"{strategy_key}.json"
        if spec_file.exists():
            try:
                data = json.loads(spec_file.read_text(encoding="utf-8"))
                validation_meta = data.get("validation_metadata", {})
                wfo_sharpe = Decimal(str(validation_meta.get("wfo_sharpe", "1.50")))
                wfo_dd = Decimal(str(validation_meta.get("wfo_max_drawdown_pct", "0.05")))
                return StrategyBaselineMetrics(
                    strategy_id=strategy_key,
                    expected_win_rate=Decimal("0.55"),
                    expected_sharpe=max(Decimal("0.50"), wfo_sharpe),
                    max_backtest_drawdown_pct=wfo_dd,
                    expected_kelly_fraction=Decimal("0.10"),
                )
            except Exception as e:
                logger.debug("Failed reading baseline from %s: %s", spec_file, e)

        return StrategyBaselineMetrics(
            strategy_id=strategy_key,
            expected_win_rate=Decimal("0.55"),
            expected_sharpe=Decimal("1.50"),
            max_backtest_drawdown_pct=Decimal("0.05"),
            expected_kelly_fraction=Decimal("0.10"),
        )

    def _apply_quarantine(self, strategy_key: str, reason: str) -> None:
        """Deactivate in PostgreSQL trading.enrolled_strategies and update enrolled_strategies.json."""
        logger.critical("🚨 QUARANTINING STRATEGY: %s (Reason: %s)", strategy_key, reason)

        # 1. Update PostgreSQL
        with self.engine.begin() as conn:
            conn.execute(
                text("UPDATE trading.enrolled_strategies SET active = FALSE WHERE strategy_id = :sid"),
                {"sid": strategy_key},
            )

        # 2. Update local enrolled file
        enrolled_file = self.specs_dir / "enrolled_strategies.json"
        if enrolled_file.exists():
            try:
                data = json.loads(enrolled_file.read_text(encoding="utf-8"))
                if strategy_key in data:
                    data[strategy_key]["status"] = "QUARANTINED"
                    data[strategy_key]["quarantine_reason"] = reason
                    data[strategy_key]["quarantined_at"] = datetime.now(UTC).isoformat()
                    enrolled_file.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
            except Exception as e:
                logger.error("Failed to update enrolled file: %s", e)

    def _apply_promotion(self, strategy_key: str, reason: str) -> None:
        """Update strategy status and automatically enroll into Vantage live MT5 account."""
        logger.info("🏆 GRADUATING STRATEGY TO VANTAGE STAGING: %s (Reason: %s)", strategy_key, reason)

        # 1. Update local enrolled file
        enrolled_file = self.specs_dir / "enrolled_strategies.json"
        if enrolled_file.exists():
            try:
                data = json.loads(enrolled_file.read_text(encoding="utf-8"))
                if strategy_key in data:
                    data[strategy_key]["status"] = "PROMOTED_TO_STAGING"
                    data[strategy_key]["graduated_at"] = datetime.now(UTC).isoformat()
                    data[strategy_key]["graduation_reason"] = reason
                    enrolled_file.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
            except Exception as e:
                logger.error("Failed to update enrolled file for promotion: %s", e)

        # 2. Automatically enroll strategy into Vantage MT5 live account (ADR-18 Fortress gated)
        spec_file = self.specs_dir / f"{strategy_key}.json"
        if spec_file.exists():
            try:
                vantage_policy = FortressPolicyConfig(
                    max_drawdown_pct=Decimal("0.05"),
                    max_daily_loss_pct=Decimal("0.02"),
                    max_gross_exposure=Decimal("500.00"),
                    max_order_notional=Decimal("200.00"),
                    min_order_notional=Decimal("10.00"),
                )
                promote_and_enroll_strategy(
                    strategy_id=strategy_key,
                    spec_json_str=spec_file.read_text(encoding="utf-8"),
                    promoted_by="Autonomous_Lifecycle_Graduation",
                    account_id=VANTAGE_ACCOUNT_ID,
                    policy_config=vantage_policy,
                    engine=self.engine,
                )
                logger.info(
                    "✅ Automatically enrolled %s into Vantage account (%s) with Fortress micro-lot bounds",
                    strategy_key,
                    VANTAGE_ACCOUNT_ID,
                )
            except Exception as e:
                logger.error("Failed to auto-enroll %s into Vantage account: %s", strategy_key, e)

    def _broadcast_event(self, strategy_key: str, event_type: str, reason: str) -> None:
        """Broadcast lifecycle notification to Discord."""
        try:
            content = f"🛡️ **[LIFECYCLE SUPERVISOR]** Strategy `{strategy_key}` transitioned to **{event_type}**.\n*Reason:* {reason}"
            self.discord.send_message(channel_type="judge-verdicts", content=content)
        except Exception as e:
            logger.debug("Discord broadcast error: %s", e)


async def main_loop(interval: float) -> None:
    supervisor = AutonomousLifecycleSupervisor()
    logger.info("Starting Autonomous Strategy Lifecycle Supervisor (Interval: %.1fs)...", interval)

    while RUNNING:
        try:
            supervisor.run_supervision_cycle()
        except Exception as e:
            logger.error("Error during supervision cycle: %s", e, exc_info=True)

        for _ in range(int(interval)):
            if not RUNNING:
                break
            await asyncio.sleep(1.0)


def main() -> None:
    from quantara.system.versioning import record_daemon_startup
    record_daemon_startup("lifecycle-supervisor")

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    parser = argparse.ArgumentParser(description="Autonomous Strategy Lifecycle Supervisor")
    parser.add_argument("--once", action="store_true", help="Run a single cycle and exit")
    parser.add_argument("--interval", type=float, default=300.0, help="Interval in seconds between cycles")
    args = parser.parse_args()

    if args.once:
        supervisor = AutonomousLifecycleSupervisor()
        decisions = supervisor.run_supervision_cycle()
        print(f"\n[OK] Completed supervision cycle with {len(decisions)} state transitions.")
    else:
        asyncio.run(main_loop(args.interval))


if __name__ == "__main__":
    main()
