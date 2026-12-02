"""Quantara Alpha Factory Stage-2 Full Validation & Durable Queue (Phase 2).

Re-validates candidates that pass fast screening (WFO + canary + placebo)
under the full, rigorous 5-gate pipeline with:
- Full placebo verification (1,000 trials)
- Strict walk-forward optimization (allow_test_shortfall=False)
- Sealed holdout isolation (ADR-15) with cryptographic proof
- Cross-instrument validation on independent pairs from the same asset class
- Bar-aligned portfolio correlation tracking (zero trade padding)
- Cost stress testing (1.5x, 2.0x) and Deflated Sharpe ratio (DSR)
- Promotion state: CANDIDATE_PENDING_FOUNDER_AUTHORIZATION (Zero auto-enrollment)
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import math
import os
import urllib.request
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from quantara.backtesting.engine import AuthoritativeSimulator
from quantara.discovery.types import HypothesisRegistration, LLMModelConfig
from quantara.factory.cycle import AlphaFactoryCycleRunner
from quantara.factory.data_feed import (
    DataStalenessError,
    InsufficientHistoryError,
    check_stage2_data_depth,
    get_instrument_specification,
    load_market_candles,
)
from quantara.factory.funnel import (
    FactoryFunnelTracker,
    FunnelEvent,
    FunnelStage,
    FunnelStatus,
    infer_archetype,
)
from quantara.factory.integrity import validate_integrity_config
from quantara.factory.knowledge_base import StrategyKnowledgeBase
from quantara.factory.portfolio_optimizer import PortfolioCorrelationTracker
from quantara.factory.prometheus import MarketPremiseTheme
from quantara.factory.tool_bridge import (
    VALID_THEMES,
    compute_dataset_manifest_hash,
    get_git_commit_hash,
    load_or_create_scope,
)
from quantara.factory.types import FactoryCycleConfig
from quantara.judge import StrategyState
from quantara.market_data import InstrumentSpecification, NormalizedCandle
from quantara.strategies.identity import compute_params_hash, compute_structure_hash
from quantara.strategies.spec import StrategySpec, parse_strategy_spec

logger = logging.getLogger("quantara.factory.stage2_validator")

DEFAULT_STAGE2_QUEUE_PATH = Path("data/stage2_queue.json")
DEFAULT_STAGE2_LOCK_PATH = Path("data/.stage2_worker.lock")
DEFAULT_SPECS_DIR = Path("src/quantara/strategies/specs")
DEFAULT_PAPER_ACCOUNT_ID = UUID("a0000000-0000-4000-8000-000000000002")
DEFAULT_STALE_RUNNING_MINUTES = 45

_FLEET_RETURNS_CACHE: dict[tuple[str, str, str, str, str, int, int], dict[int, Decimal]] = {}

# Minimum total candles (70% train + 30% sealed holdout) required so the 70% training slice
# satisfies TIMEFRAME_MIN_SPAN_DAYS (180d M1/M5, 365d M15/M30, 730d H1/H4/D1) on both 5d FX and 24/7 Crypto.
STAGE2_MIN_CANDLE_COUNT: dict[str, int] = {
    "M1": 260000,
    "1M": 260000,
    "M5": 80000,
    "5M": 80000,
    "M15": 55000,
    "15M": 55000,
    "M30": 28000,
    "30M": 28000,
    "H1": 26000,
    "1H": 26000,
    "H4": 7000,
    "4H": 7000,
    "D1": 1100,
    "1D": 1100,
}


class CrossInstrumentDataMissingError(RuntimeError):
    """Raised when fewer than min_cross_instruments exist in the authorized scope."""


def _json_safe(value: Any) -> Any:
    """Recursively normalize Decimal, UUID, and datetime/date objects for JSON serialization."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    return value


@dataclass
class Stage2Job:
    """Durable Stage-2 full validation job representation."""

    job_id: str
    idempotency_key: str  # f"stage2_{structure_hash}_{params_hash}"
    strategy_spec_dict: dict[str, Any]
    symbol: str
    timeframe: str
    seed: int
    theme_str: str
    parameters: dict[str, Any]
    candle_count: int = 14000
    status: str = "PENDING"  # "PENDING" | "RUNNING" | "AWAITING_DATA" | "COMPLETED" | "FAILED" | "REJECTED"
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    started_at: str | None = None
    completed_at: str | None = None
    retries: int = 0
    verdict: str | None = None
    outcome_class: str | None = None
    rejection_reason: str | None = None
    metrics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Stage2Job:
        valid_names = {f.name for f in fields(cls)}
        filtered = {k: v for k, v in data.items() if k in valid_names}
        return cls(**filtered)


class Stage2Queue:
    """Durable file-backed queue with atomic replacement for Stage-2 validation jobs."""

    def __init__(self, persistence_path: Path = DEFAULT_STAGE2_QUEUE_PATH) -> None:
        self.persistence_path = persistence_path
        self._jobs: dict[str, Stage2Job] = {}  # idempotency_key -> Stage2Job
        self._load()

    def _load(self) -> None:
        if not self.persistence_path.exists():
            return
        try:
            with open(self.persistence_path, encoding="utf-8") as f:
                data = json.load(f)
            for item in data.get("jobs", []):
                job = Stage2Job.from_dict(item)
                self._jobs[job.idempotency_key] = job
        except Exception as e:
            logger.warning("Failed loading Stage-2 queue from %s: %s", self.persistence_path, e)

    def _save(self) -> None:
        tmp_path = self.persistence_path.with_suffix(".tmp")
        try:
            payload = _json_safe(
                {
                    "updated_at": datetime.now(UTC).isoformat(),
                    "jobs": [j.to_dict() for j in self._jobs.values()],
                }
            )
            serialized = json.dumps(payload, indent=2, allow_nan=False)
            self.persistence_path.parent.mkdir(parents=True, exist_ok=True)
            with open(tmp_path, "w", encoding="utf-8") as f:
                f.write(serialized)
                f.flush()
                os.fsync(f.fileno())
            tmp_path.replace(self.persistence_path)
        except Exception as e:
            tmp_path.unlink(missing_ok=True)
            logger.error("Failed saving Stage-2 queue to %s: %s", self.persistence_path, e)
            raise

    def enqueue(
        self,
        spec: StrategySpec,
        symbol: str,
        timeframe: str,
        seed: int,
        theme_str: str,
        parameters: dict[str, Any],
        candle_count: int = 14000,
        initial_status: str = "PENDING",
        rejection_reason: str | None = None,
    ) -> tuple[Stage2Job, bool]:
        """Enqueue a Stage-2 validation job. Deduplicates by structure_hash + params_hash."""
        struct_h = spec.structure_hash or compute_structure_hash(spec.to_dict())
        param_h = spec.params_hash or compute_params_hash(parameters)
        idempotency_key = f"stage2_{struct_h}_{param_h}"

        self.recover_stale_running_jobs()

        if idempotency_key in self._jobs:
            existing = self._jobs[idempotency_key]
            if existing.status in {"PENDING", "RUNNING", "COMPLETED"}:
                logger.info(
                    "Deduplicated Stage-2 job: Strategy '%s' already queued/processed (status=%s)",
                    spec.strategy_key,
                    existing.status,
                )
                return existing, False
            if existing.status == "AWAITING_DATA" and initial_status == "AWAITING_DATA":
                return existing, False

        job = Stage2Job(
            job_id=str(uuid4()),
            idempotency_key=idempotency_key,
            strategy_spec_dict=spec.to_dict(),
            symbol=symbol,
            timeframe=timeframe,
            seed=seed,
            theme_str=theme_str,
            parameters=parameters,
            candle_count=candle_count,
            status=initial_status,
            rejection_reason=rejection_reason,
        )
        prev_job = self._jobs.get(idempotency_key)
        self._jobs[idempotency_key] = job
        try:
            self._save()
        except Exception:
            if prev_job is None:
                self._jobs.pop(idempotency_key, None)
            else:
                self._jobs[idempotency_key] = prev_job
            raise
        logger.info("Enqueued Stage-2 job %s for strategy '%s' (status=%s)", job.job_id, spec.strategy_key, initial_status)
        return job, True

    def recover_stale_running_jobs(
        self,
        stale_after_minutes: int = DEFAULT_STALE_RUNNING_MINUTES,
        funnel_tracker: FactoryFunnelTracker | None = None,
    ) -> list[Stage2Job]:
        """Requeue or fail RUNNING jobs stuck past stale_after_minutes after crash/restart."""
        now = datetime.now(UTC)
        cutoff = now - timedelta(minutes=max(1, stale_after_minutes))
        recovered: list[Stage2Job] = []

        for job in self._jobs.values():
            if job.status != "RUNNING":
                continue
            ts_raw = job.started_at or job.created_at
            is_stale = False
            try:
                started_dt = datetime.fromisoformat(ts_raw)
                if started_dt.tzinfo is None:
                    started_dt = started_dt.replace(tzinfo=UTC)
                is_stale = started_dt <= cutoff
            except Exception:
                is_stale = True

            if not is_stale:
                continue

            if job.retries < 1:
                job.retries += 1
                job.status = "PENDING"
                job.started_at = None
                job.rejection_reason = "STALE_RUNNING_REQUEUED"
                logger.warning(
                    "Recovered stale RUNNING Stage-2 job %s (%s %s) -> PENDING (retry=%d)",
                    job.job_id,
                    job.symbol,
                    job.timeframe,
                    job.retries,
                )
            else:
                job.status = "FAILED"
                job.completed_at = now.isoformat()
                job.verdict = "FAILED_STALE_RUNNING"
                job.outcome_class = "FAILED_STALE_RUNNING"
                job.rejection_reason = "STALE_RUNNING_RECOVERED"
                logger.error(
                    "Marked repeatedly stale RUNNING Stage-2 job %s (%s %s) as FAILED (STALE_RUNNING_RECOVERED)",
                    job.job_id,
                    job.symbol,
                    job.timeframe,
                )
                if funnel_tracker is not None:
                    try:
                        strat_key = str(job.strategy_spec_dict.get("strategy_key") or f"stage2_{job.job_id[:8]}")
                        hypo_id = str(job.strategy_spec_dict.get("hypothesis_id") or job.job_id)
                        funnel_tracker.record_event(
                            FunnelEvent(
                                cycle_id=job.job_id,
                                hypothesis_id=hypo_id,
                                strategy_id=strat_key,
                                theme=job.theme_str,
                                archetype="SYSTEMATIC",
                                instrument=job.symbol,
                                timeframe=job.timeframe,
                                stage=FunnelStage.OOS_VALIDATED,
                                status=FunnelStatus.ERROR,
                                rejection_reason="STALE_RUNNING_RECOVERED",
                            )
                        )
                    except Exception as f_exc:
                        logger.debug("Failed emitting STALE_RUNNING_RECOVERED funnel event: %s", f_exc)
            recovered.append(job)

        if recovered:
            self._save()
        return recovered

    def get_pending_jobs(
        self,
        *,
        recover_stale: bool = True,
        stale_after_minutes: int = DEFAULT_STALE_RUNNING_MINUTES,
    ) -> list[Stage2Job]:
        """Return all jobs in PENDING status ordered by created_at (recovering stale RUNNING first)."""
        if recover_stale:
            self.recover_stale_running_jobs(stale_after_minutes=stale_after_minutes)
        pending = [j for j in self._jobs.values() if j.status == "PENDING"]
        pending.sort(key=lambda j: j.created_at)
        return pending

    def get_stats(self) -> dict[str, Any]:
        """Return read-only Stage-2 queue counts and latest jobs without mutating disk."""
        counts: dict[str, int] = {
            "pending": 0,
            "running": 0,
            "awaiting_data": 0,
            "completed": 0,
            "rejected": 0,
            "failed": 0,
        }
        for job in self._jobs.values():
            key = job.status.lower()
            counts[key] = counts.get(key, 0) + 1
        recent = sorted(self._jobs.values(), key=lambda j: j.created_at, reverse=True)[:5]
        return {
            **counts,
            "total_jobs": len(self._jobs),
            "queue_path": str(self.persistence_path),
            "recent_jobs": [
                {
                    "job_id": j.job_id,
                    "strategy_key": j.strategy_spec_dict.get("strategy_key"),
                    "symbol": j.symbol,
                    "timeframe": j.timeframe,
                    "status": j.status,
                    "verdict": j.verdict,
                    "rejection_reason": j.rejection_reason,
                    "retries": j.retries,
                }
                for j in recent
            ],
        }

    def get_awaiting_data_jobs(self) -> list[Stage2Job]:
        """Return all jobs currently waiting for sufficient Stage-2 data depth."""
        return [j for j in self._jobs.values() if j.status == "AWAITING_DATA"]

    def requeue_awaiting_data_jobs(self, data_dir: Path | str | None = None) -> list[Stage2Job]:
        """Promote AWAITING_DATA jobs back to PENDING once required data depth arrives."""
        requeued: list[Stage2Job] = []
        for job in self._jobs.values():
            if job.status != "AWAITING_DATA":
                continue
            min_bars = STAGE2_MIN_CANDLE_COUNT.get(job.timeframe.upper(), job.candle_count)
            ok, _, _ = check_stage2_data_depth(
                job.symbol,
                job.timeframe,
                min_candle_count=min_bars,
                data_dir=data_dir,
            )
            if ok:
                job.status = "PENDING"
                job.rejection_reason = None
                requeued.append(job)
        if requeued:
            self._save()
        return requeued

    def get_job(self, identifier: str) -> Stage2Job | None:
        """Lookup job by idempotency_key or job_id."""
        if identifier in self._jobs:
            return self._jobs[identifier]
        for job in self._jobs.values():
            if job.job_id == identifier:
                return job
        return None

    def mark_running(self, job_id: str) -> None:
        job = self.get_job(job_id)
        if job:
            job.status = "RUNNING"
            job.started_at = datetime.now(UTC).isoformat()
            self._save()

    def mark_awaiting_data(self, job_id: str, reason: str) -> None:
        job = self.get_job(job_id)
        if job:
            job.status = "AWAITING_DATA"
            job.verdict = "AWAITING_DATA"
            job.outcome_class = "SKIPPED_DATA"
            job.rejection_reason = reason
            self._save()

    def mark_completed(
        self,
        job_id: str,
        verdict: str,
        outcome_class: str,
        metrics: dict[str, Any],
        rejection_reason: str | None = None,
    ) -> None:
        job = self.get_job(job_id)
        if job:
            job.status = "COMPLETED" if verdict == "CANDIDATE_PENDING_FOUNDER_AUTHORIZATION" else "REJECTED"
            job.completed_at = datetime.now(UTC).isoformat()
            job.verdict = verdict
            job.outcome_class = outcome_class
            job.metrics = metrics
            job.rejection_reason = rejection_reason
            self._save()

    def mark_failed(self, job_id: str, error_message: str) -> None:
        job = self.get_job(job_id)
        if job:
            job.status = "FAILED"
            job.completed_at = datetime.now(UTC).isoformat()
            job.rejection_reason = error_message
            self._save()


# ---------------------------------------------------------------------------
# Cross-Instrument Validation Data Loader
# ---------------------------------------------------------------------------

ASSET_CLASS_MAP: dict[str, str] = {
    "EUR/USD": "forex",
    "GBP/USD": "forex",
    "USD/JPY": "forex",
    "AUD/USD": "forex",
    "USD/CAD": "forex",
    "BTC/USD": "crypto",
    "ETH/USD": "crypto",
    "XAU/USD": "commodity",
}

SAME_CLASS_CANDIDATES: dict[str, list[str]] = {
    "forex": ["EUR/USD", "GBP/USD", "USD/JPY", "AUD/USD", "USD/CAD"],
    "crypto": ["BTC/USD", "ETH/USD"],
    "commodity": ["XAU/USD", "EUR/USD", "USD/JPY"],  # Gold validated against correlated macro drivers
}


def load_cross_instrument_validation_data(
    primary_symbol: str,
    timeframe: str = "M15",
    min_cross_instruments: int = 2,
    candle_count: int = 14000,
) -> dict[str, tuple[InstrumentSpecification, Sequence[NormalizedCandle]]]:
    """Load independent candle datasets for cross-instrument robustness testing.

    Fails closed with CrossInstrumentDataMissingError if fewer than the required
    cross-instruments can be loaded. Never evaluates against primary_symbol.
    """
    clean_sym = primary_symbol.upper().strip()
    asset_class = ASSET_CLASS_MAP.get(clean_sym, "forex")
    candidates = SAME_CLASS_CANDIDATES.get(asset_class, ["EUR/USD", "GBP/USD", "USD/JPY"])

    # Exclude primary symbol unconditionally
    peers = [c for c in candidates if c.upper() != clean_sym]

    # Crypto universe only has 2 pairs; effective minimum is 1
    effective_min = 1 if asset_class in ("crypto", "commodity") else min_cross_instruments

    validation_data: dict[str, tuple[InstrumentSpecification, Sequence[NormalizedCandle]]] = {}
    for peer in peers:
        if len(validation_data) >= effective_min:
            break
        try:
            peer_inst = get_instrument_specification(peer)
            candles, _ = load_market_candles(
                symbol=peer,
                count=candle_count,
                holdout_ratio=0.0,
                timeframe=timeframe,
                enforce_min_span=False,
            )
            if len(candles) >= 500:
                validation_data[peer] = (peer_inst, candles)
                logger.info(
                    "Loaded cross-instrument validation dataset for %s (%d candles)",
                    peer,
                    len(candles),
                )
        except Exception as e:
            logger.warning("Could not load cross-instrument data for %s: %s", peer, e)

    if len(validation_data) < effective_min:
        raise CrossInstrumentDataMissingError(
            f"CROSS_INSTRUMENT_DATA_MISSING: Primary instrument '{primary_symbol}' requires at least "
            f"{effective_min} independent peers from '{asset_class}'. Found only {len(validation_data)}."
        )

    return validation_data


# ---------------------------------------------------------------------------
# Notification & Alert Dispatch
# ---------------------------------------------------------------------------

def send_stage2_promotion_alert(
    strategy_key: str,
    symbol: str,
    timeframe: str,
    theme: str,
    metrics: dict[str, Any],
) -> None:
    """Send formatted Stage-2 candidate promotion notification to Founder & Alerts channel."""
    strat_token = os.getenv("TELEGRAM_STRATEGY_BOT_TOKEN")
    founder_id = os.getenv("TELEGRAM_FOUNDER_CHAT_ID")
    alerts_channel = os.getenv("TELEGRAM_ALERTS_CHANNEL_ID")

    sharpe_lower = metrics.get("sharpe_confidence_lower", 0.0)
    mean_sharpe = metrics.get("mean_test_sharpe", 0.0)
    holdout_sharpe = metrics.get("holdout_sharpe", 0.0)
    holdout_trades = metrics.get("holdout_trades", 0)
    total_trades = metrics.get("total_trades", 0)
    sqn = metrics.get("sqn", 0.0)
    kelly = metrics.get("kelly", 0.0)
    max_dd = metrics.get("worst_drawdown_pct", 0.0)

    text = (
        f"🏆 <b>ALPHA FACTORY STAGE-2 VALIDATION PASSED</b>\n\n"
        f"<b>Strategy:</b> <code>{strategy_key}</code>\n"
        f"<b>Instrument:</b> {symbol} | <b>TF:</b> {timeframe} | <b>Theme:</b> {theme}\n"
        f"<b>Status:</b> <code>CANDIDATE_PENDING_FOUNDER_AUTHORIZATION</code>\n\n"
        f"<b>Institutional Metrics (ADR-13 / Option B Gates):</b>\n"
        f"• Out-of-Sample Sharpe: <b>{mean_sharpe:.2f}</b> (95% CI Lower: <b>{sharpe_lower:.2f}</b>)\n"
        f"• Holdout Sharpe: <b>{holdout_sharpe:.2f}</b> (Trades: {holdout_trades})\n"
        f"• Van Tharp SQN: <b>{sqn:.2f}</b> (Threshold: ≥2.00)\n"
        f"• Realized Kelly Fraction: <b>{kelly:.2f}</b> (Threshold: ≥0.05)\n"
        f"• Realized Max Drawdown: <b>{max_dd:.1f}%</b> (Threshold: ≤4.0%)\n"
        f"• Total Validated Trades: <b>{total_trades}</b>\n\n"
        f"🔒 <i>Zero Automated Paper Enrollment Invariant Enforced.</i>\n"
        f"Founder command to enroll into $100k forward soak:\n"
        f"<code>/enroll {strategy_key}</code>"
    )

    for target in filter(None, [founder_id, alerts_channel]):
        if strat_token:
            try:
                url = f"https://api.telegram.org/bot{strat_token}/sendMessage"
                payload = {"chat_id": target, "text": text, "parse_mode": "HTML"}
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=5):
                    pass
            except Exception as e:
                logger.debug("Failed sending Stage-2 Telegram alert to %s: %s", target, e)


# ---------------------------------------------------------------------------
# Stage-2 Worker Lock, Fleet Portfolio Population & Offline Hypothesis (C1/C3/C5)
# ---------------------------------------------------------------------------

FLEET_SIM_BAR_BUDGET: dict[str, int] = {
    "M1": 35000,
    "1M": 35000,
    "M5": 35000,
    "5M": 35000,
    "M15": 35000,
    "15M": 35000,
    "M30": 28000,
    "30M": 28000,
    "H1": 26000,
    "1H": 26000,
    "H4": 7000,
    "4H": 7000,
    "D1": 1100,
    "1D": 1100,
}


@contextlib.contextmanager
def stage2_worker_lock(lock_path: Path = DEFAULT_STAGE2_LOCK_PATH) -> Iterator[None]:
    """Acquire non-blocking exclusive flock to ensure at most one Stage-2 worker executes."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            lock_file.seek(0)
            lock_file.truncate()
            lock_file.write(f"{os.getpid()}\n")
            lock_file.flush()
            yield
        finally:
            with contextlib.suppress(OSError):
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def build_offline_stage2_hypothesis(
    *,
    job: Stage2Job,
    theme: MarketPremiseTheme,
    instrument: str,
    timeframe: str,
) -> HypothesisRegistration:
    """Build deterministic HypothesisRegistration completely offline without LLM/HTTP calls."""
    raw_hypo_id = job.strategy_spec_dict.get("hypothesis_id")
    raw_lineage_id = job.strategy_spec_dict.get("hypothesis_lineage_id") or raw_hypo_id
    try:
        hypo_id = UUID(str(raw_hypo_id)) if raw_hypo_id else uuid4()
    except (ValueError, TypeError):
        hypo_id = uuid4()
    try:
        lineage_id = UUID(str(raw_lineage_id)) if raw_lineage_id else hypo_id
    except (ValueError, TypeError):
        lineage_id = hypo_id

    strategy_key = str(job.strategy_spec_dict.get("strategy_key") or f"stage2_{job.job_id[:8]}")
    asset_cls = ASSET_CLASS_MAP.get(instrument, "forex").upper()
    return HypothesisRegistration(
        hypothesis_id=hypo_id,
        hypothesis_lineage_id=lineage_id,
        title=f"{theme.name} [{instrument}]",
        description=f"Stage-2 offline validation setup for {strategy_key} on {instrument} ({timeframe}).",
        target_asset_classes=(asset_cls, "SYSTEMATIC"),
        rationale=(
            f"Deterministic Stage-2 out-of-sample, cross-instrument, holdout, and portfolio "
            f"validation for {strategy_key} under theme {theme.name}."
        ),
        author="STAGE2-OFFLINE-VALIDATOR",
    )


_PAIR_BY_COMPACT: dict[str, str] = {
    "EURUSD": "EUR/USD",
    "GBPUSD": "GBP/USD",
    "USDJPY": "USD/JPY",
    "AUDUSD": "AUD/USD",
    "USDCAD": "USD/CAD",
    "XAUUSD": "XAU/USD",
    "BTCUSD": "BTC/USD",
    "BTCUSDT": "BTC/USD",
    "ETHUSD": "ETH/USD",
    "ETHUSDT": "ETH/USD",
}

_TIMEFRAME_ALIASES: dict[str, str] = {
    "M1": "M1",
    "1M": "M1",
    "M5": "M5",
    "5M": "M5",
    "M15": "M15",
    "15M": "M15",
    "M30": "M30",
    "30M": "M30",
    "H1": "H1",
    "1H": "H1",
    "H4": "H4",
    "4H": "H4",
    "D1": "D1",
    "1D": "D1",
}


def _canonical_pair(raw: str) -> str | None:
    compact = raw.strip().upper().replace("/", "").replace("_", "").replace("-", "")
    return _PAIR_BY_COMPACT.get(compact)


def _canonical_timeframe(raw: str) -> str:
    return _TIMEFRAME_ALIASES.get(raw.strip().upper(), "M15")


def _find_spec_file_local(specs_dir: Path, strategy_id: str) -> Path | None:
    direct = specs_dir / f"{strategy_id}.json"
    if direct.exists():
        return direct
    enrolled = specs_dir / "enrolled" / f"{strategy_id}.json"
    if enrolled.exists():
        return enrolled
    return None


def _resolve_spec_symbol(spec: StrategySpec) -> str | None:
    raw_primary = getattr(spec.universe, "primary_symbol", None)
    if raw_primary:
        resolved = _canonical_pair(str(raw_primary))
        if resolved:
            return resolved
    for item in getattr(spec.universe, "instruments", ()) or ():
        resolved = _canonical_pair(str(item))
        if resolved:
            return resolved
    return None


def _load_enrolled_spec_records(
    specs_dir: Path = DEFAULT_SPECS_DIR,
    account_id: UUID = DEFAULT_PAPER_ACCOUNT_ID,
) -> list[tuple[str, StrategySpec]]:
    """Load active enrolled StrategySpecs from DB (with enrolled/ dir fallback)."""
    strategy_ids: list[str] = []
    try:
        from sqlalchemy import text

        from quantara.database import create_database_engine

        engine = create_database_engine()
        with engine.connect() as conn:
            rows = conn.execute(
                text(
                    """
                    SELECT strategy_id
                    FROM trading.enrolled_strategies
                    WHERE account_id = :account_id AND active = TRUE
                    ORDER BY strategy_id ASC
                    """
                ),
                {"account_id": account_id},
            ).fetchall()
            strategy_ids = [str(r[0]) for r in rows]
    except Exception as db_exc:
        logger.debug("DB enrolled_strategies unavailable (%s); falling back to specs/enrolled dir", db_exc)
        enrolled_dir = specs_dir / "enrolled"
        if enrolled_dir.exists():
            strategy_ids = sorted(p.stem for p in enrolled_dir.glob("*.json"))

    records: list[tuple[str, StrategySpec]] = []
    for sid in strategy_ids:
        spec_path = _find_spec_file_local(specs_dir, sid)
        if spec_path is None:
            continue
        try:
            spec = parse_strategy_spec(json.loads(spec_path.read_text(encoding="utf-8")))
            records.append((sid, spec))
        except Exception as exc:
            logger.debug("Skipping unreadable enrolled spec '%s': %s", sid, exc)
    return records


def populate_fleet_portfolio_tracker(
    tracker: PortfolioCorrelationTracker,
    *,
    specs_dir: Path = DEFAULT_SPECS_DIR,
    queue: Stage2Queue | None = None,
    max_train_ts_ns: int | None = None,
    exclude_strategy_key: str | None = None,
) -> dict[str, Any]:
    """Populate PortfolioCorrelationTracker with bar-aligned returns of enrolled & Stage-2 completed strategies."""
    records = _load_enrolled_spec_records(specs_dir=specs_dir)

    # Include any completed (OOS_VALIDATED) Stage-2 candidates pending founder authorization
    if queue is not None:
        for job in queue._jobs.values():
            if job.status == "COMPLETED" and job.strategy_spec_dict:
                try:
                    cand_spec = parse_strategy_spec(job.strategy_spec_dict)
                    records.append((cand_spec.strategy_key, cand_spec))
                except Exception:
                    continue

    sim = AuthoritativeSimulator()
    candle_cache: dict[tuple[str, str], tuple[tuple[NormalizedCandle, ...], InstrumentSpecification]] = {}
    loaded = 0
    skipped: list[tuple[str, str]] = []
    seen_keys: set[str] = set()

    for sid, spec in records:
        if exclude_strategy_key and spec.strategy_key == exclude_strategy_key:
            continue
        if spec.strategy_key in seen_keys:
            continue
        sym = _resolve_spec_symbol(spec)
        if not sym:
            skipped.append((sid, "unresolved_instrument"))
            continue
        raw_tfs = getattr(spec.universe, "timeframes", ()) or ()
        tf_val = raw_tfs[0].value if raw_tfs and hasattr(raw_tfs[0], "value") else (str(raw_tfs[0]) if raw_tfs else "M15")
        tf = _canonical_timeframe(tf_val)
        bar_budget = FLEET_SIM_BAR_BUDGET.get(tf, 26000)

        try:
            cache_pair = (sym, tf)
            if cache_pair not in candle_cache:
                candles, _ = load_market_candles(
                    symbol=sym,
                    count=bar_budget,
                    holdout_ratio=0.0,
                    timeframe=tf,
                    enforce_min_span=False,
                )
                inst = get_instrument_specification(sym)
                candle_cache[cache_pair] = (candles, inst)
            candles, inst = candle_cache[cache_pair]
            if not candles or not isinstance(candles[0], NormalizedCandle):
                skipped.append((sid, "non_candle_data"))
                continue

            last_ts_ns = candles[-1].bar_end_ns
            struct_h = spec.structure_hash or compute_structure_hash(spec.to_dict())
            param_h = spec.params_hash or compute_params_hash(dict(spec.parameters or {}))
            mem_key = (spec.strategy_key, struct_h, param_h, sym, tf, len(candles), last_ts_ns)

            if mem_key in _FLEET_RETURNS_CACHE:
                rets = _FLEET_RETURNS_CACHE[mem_key]
            else:
                sim_res = sim.run(spec, candles, inst)
                rets = {}
                prev = sim.initial_cash
                for ts_ns, eq in sim_res.equity_curve:
                    if prev > Decimal("0"):
                        rets[ts_ns] = (eq - prev) / prev
                    prev = eq
                _FLEET_RETURNS_CACHE[mem_key] = rets

            filtered_rets = (
                {ts: r for ts, r in rets.items() if ts <= max_train_ts_ns}
                if max_train_ts_ns is not None
                else rets
            )
            if not filtered_rets:
                skipped.append((sid, "empty_returns"))
                continue

            session_tag = (
                str(spec.parameters.get("session"))
                if isinstance(spec.parameters, dict) and spec.parameters.get("session")
                else None
            )
            arch_tag = (
                str(spec.parameters.get("archetype"))
                if isinstance(spec.parameters, dict) and spec.parameters.get("archetype")
                else None
            )
            tracker.add_strategy(
                spec.strategy_key,
                filtered_rets,
                instrument=sym,
                session=session_tag,
                archetype=arch_tag,
            )
            seen_keys.add(spec.strategy_key)
            loaded += 1
        except Exception as exc:
            skipped.append((sid, str(exc)[:80]))

    snapshot = tracker.get_portfolio_snapshot()
    summary = {
        "enrolled_loaded": loaded,
        "skipped_count": len(skipped),
        "max_pairwise_correlation": float(snapshot.max_correlation),
        "mean_correlation": float(snapshot.mean_correlation),
        "portfolio_sharpe": float(snapshot.portfolio_sharpe),
    }
    logger.info(
        "Stage-2 fleet portfolio populated: loaded=%d skipped=%d max_corr=%.4f mean_corr=%.4f",
        loaded,
        len(skipped),
        summary["max_pairwise_correlation"],
        summary["mean_correlation"],
    )
    return summary


# ---------------------------------------------------------------------------
# Stage-2 Full Validation Execution
# ---------------------------------------------------------------------------

def run_stage2_validation_cycle(
    job: Stage2Job,
    fast_placebo_for_tests: bool = False,
) -> dict[str, Any]:
    """Execute end-to-end Stage-2 full validation with fast_mode=False semantics."""
    queue = Stage2Queue()
    lock_path = getattr(queue, "persistence_path", DEFAULT_STAGE2_QUEUE_PATH).with_suffix(".lock")
    try:
        lock_ctx = stage2_worker_lock(lock_path)
        lock_ctx.__enter__()
    except BlockingIOError:
        logger.warning(
            "Stage-2 lock '%s' held by another worker; skipping job %s cleanly.",
            lock_path,
            job.job_id,
        )
        return {"status": "locked", "verdict": "LOCKED_BY_OTHER_WORKER", "is_promoted": False}

    try:
        return _run_stage2_locked(queue=queue, job=job, fast_placebo_for_tests=fast_placebo_for_tests)
    finally:
        lock_ctx.__exit__(None, None, None)


def _run_stage2_locked(
    *,
    queue: Stage2Queue,
    job: Stage2Job,
    fast_placebo_for_tests: bool,
) -> dict[str, Any]:
    queue.mark_running(job.job_id)

    symbol = job.symbol
    timeframe = job.timeframe
    theme_str = job.theme_str
    theme_upper = theme_str.upper().strip()
    theme = VALID_THEMES.get(theme_upper, MarketPremiseTheme.TREND_PULLBACK)

    funnel_tracker = FactoryFunnelTracker()
    kb = StrategyKnowledgeBase()

    # 1. Stage-2 data-depth pre-check (Phase B4): mark AWAITING_DATA + SKIPPED_DATA instead of failing
    min_required_bars = STAGE2_MIN_CANDLE_COUNT.get(timeframe.upper(), job.candle_count)
    needed_count = max(job.candle_count, min_required_bars)
    depth_ok, depth_reason, depth_details = check_stage2_data_depth(
        symbol=symbol,
        timeframe=timeframe,
        min_candle_count=min_required_bars,
    )
    if not depth_ok:
        queue.mark_awaiting_data(job.job_id, f"SKIPPED_DATA: {depth_reason}")
        strat_key = str(job.strategy_spec_dict.get("strategy_key") or f"stage2_{job.job_id[:8]}")
        hypo_id = str(job.strategy_spec_dict.get("hypothesis_id") or job.job_id)
        try:
            funnel_tracker.record_event(
                FunnelEvent(
                    cycle_id=job.job_id,
                    hypothesis_id=hypo_id,
                    strategy_id=strat_key,
                    theme=theme.name,
                    archetype="SYSTEMATIC",
                    instrument=symbol,
                    timeframe=timeframe,
                    stage=FunnelStage.OOS_VALIDATED,
                    status=FunnelStatus.SKIPPED,
                    rejection_reason="SKIPPED_DATA",
                    metrics={"detail": depth_reason, **depth_details},
                )
            )
        except Exception as f_exc:
            logger.debug("Failed recording SKIPPED_DATA funnel event: %s", f_exc)
        return {
            "status": "awaiting_data",
            "verdict": "AWAITING_DATA",
            "outcome_class": "SKIPPED_DATA",
            "rejection_reason": "SKIPPED_DATA",
            "reason": depth_reason,
            "is_promoted": False,
        }

    # 2. Load primary candles with genuine sealed holdout (ADR-15)
    try:
        train_candles, holdout_candles = load_market_candles(
            symbol=symbol,
            count=needed_count,
            holdout_ratio=0.3,
            timeframe=timeframe,
            enforce_min_span=True,
        )
    except (InsufficientHistoryError, DataStalenessError) as d_err:
        err_msg = f"DATA_ERROR: {d_err}"
        queue.mark_failed(job.job_id, err_msg)
        return {"status": "failed", "verdict": "FAILED_DATA_ERROR", "error": err_msg}

    # 3. Load cross-instrument validation datasets
    try:
        cross_data = load_cross_instrument_validation_data(
            primary_symbol=symbol,
            timeframe=timeframe,
            min_cross_instruments=2,
            candle_count=needed_count,
        )
    except CrossInstrumentDataMissingError as c_err:
        queue.mark_completed(
            job.job_id,
            verdict="REJECTED_CROSS_INSTRUMENT_DATA_MISSING",
            outcome_class="CROSS_INSTRUMENT_DATA_MISSING",
            metrics={},
            rejection_reason=str(c_err),
        )
        return {
            "status": "rejected",
            "verdict": "REJECTED_CROSS_INSTRUMENT_DATA_MISSING",
            "outcome_class": "CROSS_INSTRUMENT_DATA_MISSING",
            "error": str(c_err),
        }

    # 3. Setup portfolio correlation tracker (zero-trade padding enabled) populated with fleet
    portfolio_tracker = PortfolioCorrelationTracker(
        correlation_threshold=Decimal("0.60"),
        min_trade_overlap=10,
        zero_pad_trades=True,
    )
    max_train_ts_ns = (
        train_candles[-1].bar_end_ns
        if train_candles and isinstance(train_candles[-1], NormalizedCandle)
        else None
    )
    fleet_summary = populate_fleet_portfolio_tracker(
        portfolio_tracker,
        queue=queue,
        max_train_ts_ns=max_train_ts_ns,
        exclude_strategy_key=str(job.strategy_spec_dict.get("strategy_key") or ""),
    )

    # 4. Scope and security manifests (Full validation mode, zero LLM/network calls in Stage 2)
    inst = get_instrument_specification(symbol)
    scope = load_or_create_scope(symbol=symbol, inst=inst, fast_mode=False)
    scope = replace(scope, min_placebo_trials=100 if fast_placebo_for_tests else 1000)

    hypothesis = build_offline_stage2_hypothesis(
        job=job,
        theme=theme,
        instrument=symbol,
        timeframe=timeframe,
    )

    integrity_check = validate_integrity_config()
    research_key = integrity_check.research_key or b""
    judge_key = integrity_check.judge_key or b""

    commit_hash = get_git_commit_hash()
    dataset_hash = compute_dataset_manifest_hash(symbol, train_candles)

    # Reconstruct exact strategy specification
    spec = parse_strategy_spec(job.strategy_spec_dict)

    pooled_oos_flag = os.getenv("QUANTARA_POOLED_OOS_ENABLED", "0") == "1"
    cross_pooled_flag = os.getenv("QUANTARA_CROSS_INSTRUMENT_POOLED_ENABLED", "0") == "1"
    cfg = FactoryCycleConfig(
        cycle_id=uuid4(),
        seed=job.seed,
        partition_epoch=f"{datetime.now(UTC).strftime('%Y-%m')}-HOLD",
        code_commit_hash=commit_hash,
        dataset_manifest_hash=dataset_hash,
        research_signing_key=research_key,
        judge_enclave_key=judge_key,
        allow_test_shortfall=False,  # Strict full-validation requirement
        min_cross_instruments=len(cross_data),
        requested_theme=theme_str,
        executed_theme=theme.name,
        archetype=infer_archetype(theme.name, spec),
        run_id=f"stage2_{job.job_id[:8]}",
        pooled_oos_enabled=pooled_oos_flag,
        cross_instrument_pooled_enabled=cross_pooled_flag,
    )

    runner = AlphaFactoryCycleRunner(
        llm_client=None,
        portfolio_tracker=portfolio_tracker,
        funnel_tracker=funnel_tracker,
    )

    output = runner.run_cycle(
        scope=scope,
        hypothesis=hypothesis,
        config=cfg,
        train_and_val_candles=train_candles,
        sealed_holdout_candles=holdout_candles,
        instrument=inst,
        compiled_spec=spec,
        instrument_validation_data=cross_data,
        llm_config=LLMModelConfig(
            model_name="combo/alpha",
            temperature=0.1,
            model_version="hermes_brain_v1",
        ),
    )

    card = output.candidate_card
    pipe_res = output.pipeline_result
    wfo_res = pipe_res.wfo_result

    total_trades = sum(f.test_trades for f in wfo_res.fold_evaluations)
    fold_sharpes = [float(f.test_sharpe) for f in wfo_res.fold_evaluations]
    mean_sharpe = float(card.mean_test_sharpe)
    holdout_sharpe = float(card.holdout_sharpe)
    holdout_trades = card.holdout_trades

    # Calculate Van Tharp SQN & Kelly from test period returns
    sqn = 0.0
    kelly = 0.0
    ret_values = [float(r) for r in dict(wfo_res.test_period_returns).values()]
    if len(ret_values) >= 10:
        mu = sum(ret_values) / len(ret_values)
        var = sum((x - mu) ** 2 for x in ret_values) / (len(ret_values) - 1)
        sigma = math.sqrt(var) if var > 0 else 0.001
        sqn = round(math.sqrt(len(ret_values)) * (mu / sigma), 2)

        wins = [x for x in ret_values if x > 0]
        losses = [abs(x) for x in ret_values if x < 0]
        win_rate = len(wins) / len(ret_values)
        avg_win = sum(wins) / len(wins) if wins else 0.001
        avg_loss = sum(losses) / len(losses) if losses else 0.001
        r_ratio = avg_win / avg_loss if avg_loss > 0 else 1.0
        kelly = round(win_rate - ((1.0 - win_rate) / r_ratio), 2)

    metrics = {
        "mean_test_sharpe": mean_sharpe,
        "holdout_sharpe": holdout_sharpe,
        "holdout_trades": holdout_trades,
        "total_trades": total_trades,
        "fold_sharpes": fold_sharpes,
        "generalization_ratio": float(wfo_res.wfo_efficiency_ratio),
        "sharpe_confidence_lower": float(card.sharpe_confidence_lower or 0.0),
        "deflated_sharpe": float(card.deflated_sharpe or 0.0),
        "sqn": sqn,
        "kelly": kelly,
        "worst_drawdown_pct": float(card.wfo_worst_drawdown_pct),
        "portfolio_correlation": float(card.portfolio_correlation or 0.0),
        "fleet_enrolled_loaded": fleet_summary["enrolled_loaded"],
        "fleet_max_pairwise_corr": fleet_summary["max_pairwise_correlation"],
        "fleet_mean_corr": fleet_summary["mean_correlation"],
    }

    # Evaluate promotion verdict
    is_promoted = card.final_state in (StrategyState.OOS_VALIDATED, StrategyState.PROMOTED)
    if is_promoted:
        verdict = "CANDIDATE_PENDING_FOUNDER_AUTHORIZATION"
        outcome_class = "OOS_VALIDATED"
        rejection_reason = None
        send_stage2_promotion_alert(
            strategy_key=spec.strategy_key,
            symbol=symbol,
            timeframe=timeframe,
            theme=theme_str,
            metrics=metrics,
        )
    else:
        outcome_class = "STAGE2_REJECTED"
        reasons = []
        if pipe_res.wfo_decision and pipe_res.wfo_decision.reason_code:
            reasons.append(pipe_res.wfo_decision.reason_code)
        if pipe_res.robustness_decision and pipe_res.robustness_decision.reason_code:
            reasons.append(pipe_res.robustness_decision.reason_code)
        # Filter out *_PASSED codes if any Stage-2 specific gate failed
        failure_reasons = [
            r for r in reasons if not r.upper().endswith("_PASSED") and not r.upper().endswith("_APPROVED")
        ]
        if not failure_reasons:
            from quantara.validation.statistics import evaluate_cross_instrument_gate

            cross_ok, _ = evaluate_cross_instrument_gate(
                output.cross_instrument_wfo,
                min_cross_instruments=cfg.min_cross_instruments,
                pooled_enabled=cfg.cross_instrument_pooled_enabled,
            )
            if not cross_ok:
                failure_reasons.append("CROSS_INSTRUMENT_FAIL_CLOSED")
            if card.portfolio_correlation is not None and card.portfolio_correlation >= Decimal("0.60"):
                failure_reasons.append("PORTFOLIO_CORRELATION_TOO_HIGH")
            if card.holdout_trades <= 0 or card.holdout_sharpe <= Decimal("0"):
                failure_reasons.append("HOLDOUT_VALIDATION_FAILED")
            if card.deflated_sharpe is not None and card.deflated_sharpe <= Decimal("0"):
                failure_reasons.append("DEFLATED_SHARPE_FAILED")
            if card.cost_stress_expectancy_1_5x is not None and card.cost_stress_expectancy_1_5x <= Decimal("0"):
                failure_reasons.append("COST_STRESS_FAILED")
        rejection_reason = "; ".join(failure_reasons or reasons) or "STAGE2_VALIDATION_SHORTFALL"
        verdict = f"REJECTED_{rejection_reason}"[:64]

    # Record in durable queue
    queue.mark_completed(
        job.job_id,
        verdict=verdict,
        outcome_class=outcome_class,
        metrics=metrics,
        rejection_reason=rejection_reason,
    )

    # Persist trial in StrategyKnowledgeBase (as genuine validated research evidence)
    kb.record_trial(
        strategy_id=spec.strategy_key,
        symbol=symbol,
        timeframe=timeframe,
        regime_type=theme.name,
        requested_theme=theme_str,
        executed_theme=theme.name,
        outcome_class=outcome_class,
        conditions={"symbol": symbol, "timeframe": timeframe, "parameters": dict(spec.parameters)},
        parameters=dict(spec.parameters),
        validation_metrics=metrics,
        gate_verdict=verdict,
        reason_codes=[rejection_reason] if rejection_reason else [],
        hypothesis_id=job.strategy_spec_dict.get("hypothesis_id") or uuid4(),
        is_trusted=True,
        kb_version="v2",
    )

    return {
        "status": "success" if is_promoted else "rejected",
        "job_id": job.job_id,
        "strategy_key": spec.strategy_key,
        "verdict": verdict,
        "outcome_class": outcome_class,
        "is_promoted": is_promoted,
        "metrics": metrics,
        "rejection_reason": rejection_reason,
    }
