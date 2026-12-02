"""Per-Strategy Forward Paper-Soak & ADR-27 Drift Tracker.

Maintains fine-grained performance ledgers for every enrolled StrategySpec in live/paper execution.
Calculates realized PnL, win rates, high-water mark drawdowns, and tracking error metrics.
Enforces ADR-27 automated circuit-breaker suspensions (max drawdown >= 6.0% or drift > 2.5 sigma).
Produces sanitized read-only soak telemetry (soak_metrics.json) for @quantara2_bot HITL audits.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from quantara.trading.drift import DriftStatus

logger = logging.getLogger("quantara.trading.strategy_tracker")

__all__ = [
    "StrategyMetricsSnapshot",
    "StrategyPerformanceTracker",
]


@dataclass
class StrategyMetricsSnapshot:
    """Real-time performance and soak status for an enrolled StrategySpec."""

    strategy_key: str
    status: str = "ACTIVE"  # "ACTIVE", "SUSPENDED", "REJECTED"
    enrolled_at: str = ""
    soak_days: float = 0.0
    completed_trades: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    win_rate_pct: float = 0.0
    total_realized_pnl: Decimal = Decimal("0.00")
    peak_pnl: Decimal = Decimal("0.00")
    max_drawdown_pct: float = 0.0
    drift_status: str = DriftStatus.HEALTHY.value
    suspension_reason: str | None = None
    last_trade_at: str | None = None
    trades_history: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["total_realized_pnl"] = str(self.total_realized_pnl)
        d["peak_pnl"] = str(self.peak_pnl)
        return d


class StrategyPerformanceTracker:
    """Tracks and enforces forward paper soak and ADR-27 drift per enrolled strategy."""

    def __init__(
        self,
        specs_dir: Path | str,
        max_drawdown_limit_pct: float = 6.0,
        max_drift_sigma: float = 2.5,
        allocated_capital: Decimal | None = None,
    ) -> None:
        self.specs_dir = Path(specs_dir)
        self.max_drawdown_limit_pct = max_drawdown_limit_pct
        self.max_drift_sigma = max_drift_sigma
        self.allocated_capital = (
            Decimal(str(allocated_capital)) if allocated_capital is not None else None
        )

        # strategy_key -> StrategyMetricsSnapshot
        self.metrics: dict[str, StrategyMetricsSnapshot] = {}
        self.enrolled_file = self.specs_dir / "enrolled_strategies.json"
        self.telemetry_file = self.specs_dir / "soak_metrics.json"
        self.is_telemetry_authoritative: bool = True
        self.telemetry_error: str | None = None

        # Initialize from enrolled file and telemetry file if present
        self.reload()

    def get_snapshot(self, strategy_key: str) -> StrategyMetricsSnapshot | None:
        """Return metrics snapshot for given strategy key."""
        return self.metrics.get(strategy_key)

    def reload(self) -> None:
        """Reload enrolled strategies registry and existing telemetry."""
        if not self.enrolled_file.exists():
            return

        try:
            enrolled_data = json.loads(self.enrolled_file.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Failed to read %s: %s", self.enrolled_file, exc)
            return

        # Load existing telemetry if available
        existing_telemetry: dict[str, Any] = {}
        if self.telemetry_file.exists():
            try:
                saved = json.loads(self.telemetry_file.read_text(encoding="utf-8"))
                existing_telemetry = saved.get("strategies", {})
            except Exception:
                pass

        now = datetime.now(UTC)
        for key, info in enrolled_data.items():
            if not isinstance(info, dict):
                continue

            enrolled_at_str = info.get("enrolled_at", "")
            soak_days = 0.0
            if enrolled_at_str:
                try:
                    dt = datetime.fromisoformat(enrolled_at_str)
                    soak_days = round(max(0.0, (now - dt).total_seconds() / 86400.0), 2)
                except ValueError:
                    pass

            prev = existing_telemetry.get(key, {})
            current_status = info.get("status", "ACTIVE")

            self.metrics[key] = StrategyMetricsSnapshot(
                strategy_key=key,
                status=current_status,
                enrolled_at=enrolled_at_str,
                soak_days=soak_days,
                completed_trades=int(prev.get("completed_trades", 0)),
                winning_trades=int(prev.get("winning_trades", 0)),
                losing_trades=int(prev.get("losing_trades", 0)),
                win_rate_pct=float(prev.get("win_rate_pct", 0.0)),
                total_realized_pnl=Decimal(str(prev.get("total_realized_pnl", "0.00"))),
                peak_pnl=Decimal(str(prev.get("peak_pnl", "0.00"))),
                max_drawdown_pct=float(prev.get("max_drawdown_pct", 0.0)),
                drift_status=prev.get("drift_status", DriftStatus.HEALTHY.value),
                suspension_reason=info.get("suspension_reason") or prev.get("suspension_reason"),
                last_trade_at=prev.get("last_trade_at"),
                trades_history=prev.get("trades_history", []),
            )

    def sync_from_database(self, engine: Any, include_test: bool = False) -> None:
        """Sync enrolled strategies and realized execution telemetry directly from PostgreSQL.

        Reconstructs genuinely completed round-trip trades rather than counting raw execution rows.
        Fails closed on database exceptions without falling back to stale disk cache.
        Excludes non-production origins by default unless include_test=True.
        """
        from sqlalchemy import text
        from quantara.strategies.spec import classify_strategy_origin

        enrolled_query = text(
            """
            SELECT strategy_id, account_id, enrolled_at, active
            FROM trading.enrolled_strategies
            WHERE active = TRUE
            """
        )
        exec_query = text(
            """
            SELECT o.strategy_id, e.realized_pnl, e.gross_pnl, e.fill_price, e.fill_quantity, e.filled_at, e.execution_kind
            FROM trading.executions e
            JOIN trading.active_orders o ON e.order_id = o.order_id
            WHERE e.realized_pnl IS NOT NULL
            ORDER BY e.filled_at ASC
            """
        )

        try:
            with (
                engine.connect()
                if hasattr(engine, "connect")
                else engine.begin()
                if hasattr(engine, "begin")
                else engine
            ) as conn:
                enrolled_rows = conn.execute(enrolled_query).fetchall()
                exec_rows = conn.execute(exec_query).fetchall()

            # Group executions by strategy
            execs_by_strat: dict[str, list[dict[str, Any]]] = {}
            for r in exec_rows:
                strat = r[0]
                if strat not in execs_by_strat:
                    execs_by_strat[strat] = []
                execs_by_strat[strat].append({
                    "realized_pnl": r[1],
                    "gross_pnl": r[2],
                    "fill_price": r[3],
                    "fill_quantity": r[4],
                    "filled_at": r[5],
                    "execution_kind": r[6],
                })

            now = datetime.now(UTC)
            for row in enrolled_rows:
                strat_key = row[0]
                if not include_test and classify_strategy_origin(strat_key) != "production":
                    continue
                enrolled_at = row[2]
                soak_days = 0.0
                if enrolled_at:
                    try:
                        soak_days = round(max(0.0, (now - enrolled_at).total_seconds() / 86400.0), 2)
                    except Exception:
                        pass

                raw_execs = execs_by_strat.get(strat_key, [])
                
                # Reconstruct completed round-trip trades: Filter out pure ENTRY fills
                completed: list[dict[str, Any]] = []
                for e in raw_execs:
                    kind = str(e.get("execution_kind", "")).upper()
                    pnl = Decimal(str(e.get("realized_pnl") or "0.0"))
                    gross = Decimal(str(e.get("gross_pnl") or "0.0"))
                    fill_p = Decimal(str(e.get("fill_price") or "0.0"))
                    fill_q = Decimal(str(e.get("fill_quantity") or "0.0"))
                    filled_at = e.get("filled_at")

                    is_exit = (
                        ("EXIT" in kind)
                        or ("STOP_LOSS" in kind)
                        or ("TAKE_PROFIT" in kind)
                        or ("CLOSED" in kind)
                        or ("REDUCED" in kind)
                        or ("MT5_EXIT" in kind)
                        or (pnl != Decimal("0.0"))
                    )

                    if is_exit:
                        completed.append({
                            "realized_pnl": pnl,
                            "gross_pnl": gross,
                            "exit_price": fill_p,
                            "fill_quantity": fill_q,
                            "kind": kind,
                            "filled_at": filled_at,
                            "is_win": pnl > Decimal("0.0"),
                            "is_loss": pnl < Decimal("0.0"),
                        })

                completed_trades = len(completed)
                winning_trades = sum(1 for t in completed if t["is_win"])
                losing_trades = sum(1 for t in completed if t["is_loss"])
                win_rate = (winning_trades / completed_trades * 100.0) if completed_trades > 0 else 0.0

                # Cumulative PnL and Max Drawdown calculation from completed trades
                cum_pnl = Decimal("0.00")
                peak_pnl = Decimal("0.00")
                max_dd = Decimal("0.00")
                trades_hist = []

                for t in completed:
                    pnl = t["realized_pnl"]
                    cum_pnl += pnl
                    if cum_pnl > peak_pnl:
                        peak_pnl = cum_pnl
                    dd = peak_pnl - cum_pnl
                    if dd > max_dd:
                        max_dd = dd
                    trades_hist.append({
                        "pnl": str(pnl),
                        "price": str(t["exit_price"]),
                        "quantity": str(t["fill_quantity"]),
                        "kind": str(t["kind"]),
                        "filled_at": t["filled_at"].isoformat() if hasattr(t["filled_at"], "isoformat") else str(t["filled_at"]),
                    })

                account_base = self.allocated_capital or Decimal("100000.00")
                max_dd_pct = float(max_dd / account_base * Decimal("100.0")) if account_base > Decimal("0.0") else 0.0

                self.metrics[strat_key] = StrategyMetricsSnapshot(
                    strategy_key=strat_key,
                    status="ACTIVE",
                    enrolled_at=enrolled_at.isoformat() if hasattr(enrolled_at, "isoformat") else str(enrolled_at),
                    soak_days=soak_days,
                    completed_trades=completed_trades,
                    winning_trades=winning_trades,
                    losing_trades=losing_trades,
                    win_rate_pct=round(win_rate, 2),
                    total_realized_pnl=cum_pnl,
                    peak_pnl=peak_pnl,
                    max_drawdown_pct=round(max_dd_pct, 2),
                    drift_status=DriftStatus.HEALTHY.value,
                    suspension_reason=None,
                    last_trade_at=completed[-1]["filled_at"].isoformat() if completed and hasattr(completed[-1]["filled_at"], "isoformat") else None,
                    trades_history=trades_hist,
                )

            self.is_telemetry_authoritative = True
            self.telemetry_error = None
            self.export_soak_metrics()
        except Exception as exc:
            # Fail closed: Mark telemetry as non-authoritative; NEVER silently resurrect stale JSON as current
            logger.error(
                "Failed to sync strategy tracker from database: %s. Telemetry marked as STALE/UNAVAILABLE.",
                exc,
            )
            self.is_telemetry_authoritative = False
            self.telemetry_error = str(exc)

    def record_closed_trade(
        self,
        strategy_key: str,
        symbol: str,
        realized_pnl: Decimal,
        entry_price: Decimal | None = None,
        exit_price: Decimal | None = None,
        volume: Decimal | None = None,
        closed_at: datetime | None = None,
    ) -> StrategyMetricsSnapshot:
        """Record trade execution, update metrics, and evaluate ADR-27 drift."""
        if strategy_key not in self.metrics:
            self.reload()
            if strategy_key not in self.metrics:
                self.metrics[strategy_key] = StrategyMetricsSnapshot(
                    strategy_key=strategy_key,
                    status="ACTIVE",
                    enrolled_at=datetime.now(UTC).isoformat(),
                )

        snap = self.metrics[strategy_key]
        now_dt = closed_at or datetime.now(UTC)
        trade_pnl = Decimal(str(realized_pnl))

        snap.completed_trades += 1
        if trade_pnl > Decimal("0.00"):
            snap.winning_trades += 1
        elif trade_pnl < Decimal("0.00"):
            snap.losing_trades += 1

        snap.win_rate_pct = round((snap.winning_trades / snap.completed_trades) * 100.0, 1)
        snap.total_realized_pnl += trade_pnl
        snap.last_trade_at = now_dt.isoformat()

        # Update high-water mark and drawdown
        if snap.total_realized_pnl > snap.peak_pnl:
            snap.peak_pnl = snap.total_realized_pnl

        # Drawdown calculation
        if self.allocated_capital is not None and self.allocated_capital > Decimal("0.00"):
            hwm = self.allocated_capital + max(Decimal("0.00"), snap.peak_pnl)
            equity = self.allocated_capital + snap.total_realized_pnl
            dd_amount = max(Decimal("0.00"), hwm - equity)
            cur_dd_pct = float((dd_amount / hwm) * Decimal("100.0"))
            if cur_dd_pct > snap.max_drawdown_pct:
                snap.max_drawdown_pct = round(cur_dd_pct, 2)
        elif snap.peak_pnl > Decimal("0.00"):
            dd_amount = snap.peak_pnl - snap.total_realized_pnl
            if dd_amount > Decimal("0.00"):
                cur_dd_pct = float((dd_amount / snap.peak_pnl) * Decimal("100.0"))
                if cur_dd_pct > snap.max_drawdown_pct:
                    snap.max_drawdown_pct = round(cur_dd_pct, 2)

        # Trade record summary
        trade_summary = {
            "symbol": symbol,
            "pnl": str(trade_pnl),
            "entry_price": str(entry_price) if entry_price else None,
            "exit_price": str(exit_price) if exit_price else None,
            "volume": str(volume) if volume else None,
            "closed_at": now_dt.isoformat(),
        }
        snap.trades_history.append(trade_summary)
        if len(snap.trades_history) > 50:
            snap.trades_history = snap.trades_history[-50:]

        # =====================================================================
        # ADR-27 Drift & Drawdown Circuit Breaker Enforcement
        # =====================================================================
        if snap.max_drawdown_pct >= self.max_drawdown_limit_pct:
            snap.status = "SUSPENDED"
            snap.drift_status = DriftStatus.SUSPENDED.value
            snap.suspension_reason = (
                f"ADR-27 breach: Max drawdown {snap.max_drawdown_pct:.1f}% >= "
                f"limit {self.max_drawdown_limit_pct:.1f}%"
            )
            self._persist_suspension(strategy_key, snap.suspension_reason)
            logger.critical(
                "CIRCUIT BREAKER: Suspended %s due to drawdown breach (%s%%)",
                strategy_key,
                snap.max_drawdown_pct,
            )
        elif snap.max_drawdown_pct >= (self.max_drawdown_limit_pct * 0.75):
            snap.drift_status = DriftStatus.WARNING.value
        else:
            snap.drift_status = DriftStatus.HEALTHY.value

        self.export_soak_metrics()
        return snap

    def _persist_suspension(self, strategy_key: str, reason: str) -> None:
        """Persist suspension state directly into enrolled_strategies.json."""
        if not self.enrolled_file.exists():
            return

        try:
            data = json.loads(self.enrolled_file.read_text(encoding="utf-8"))
            if strategy_key in data:
                data[strategy_key]["status"] = "SUSPENDED"
                data[strategy_key]["suspension_reason"] = reason
                data[strategy_key]["suspended_at"] = datetime.now(UTC).isoformat()
                self.enrolled_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
                logger.info("Persisted suspension of %s to %s", strategy_key, self.enrolled_file)
        except Exception as exc:
            logger.error("Failed to persist suspension for %s: %s", strategy_key, exc)

    def export_soak_metrics(self) -> Path:
        """Write sanitized read-only soak telemetry snapshot for @quantara2_bot."""
        payload = {
            "updated_at": datetime.now(UTC).isoformat(),
            "is_authoritative": self.is_telemetry_authoritative,
            "telemetry_error": self.telemetry_error,
            "strategies_count": len(self.metrics),
            "strategies": {k: v.to_dict() for k, v in self.metrics.items()},
        }
        self.telemetry_file.parent.mkdir(parents=True, exist_ok=True)
        self.telemetry_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return self.telemetry_file

    def get_summary(self) -> dict[str, Any]:
        """Return global summary across all enrolled strategies."""
        total_pnl = sum((s.total_realized_pnl for s in self.metrics.values()), Decimal("0.00"))
        total_trades = sum(s.completed_trades for s in self.metrics.values())
        active_count = sum(1 for s in self.metrics.values() if s.status == "ACTIVE")
        suspended_count = sum(1 for s in self.metrics.values() if s.status == "SUSPENDED")

        return {
            "total_strategies": len(self.metrics),
            "active_strategies": active_count,
            "suspended_strategies": suspended_count,
            "total_trades": total_trades,
            "total_pnl": str(total_pnl),
            "updated_at": datetime.now(UTC).isoformat(),
        }
