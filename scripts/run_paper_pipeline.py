#!/usr/bin/env python3
"""authoritative Paper Trading Pipeline Runner for Quantara (Phase 6 M7).

Evaluates enrolled strategies against live/recent market bars, enforces Fortress risk gates,
simulates execution via Cerberus/SimulatedPaperAdapter, journals state transitions,
and manages paper portfolio equity in PostgreSQL.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

_repo_root = Path(__file__).resolve().parent.parent
_src_dir = _repo_root / "src"
if str(_src_dir) not in sys.path:
    sys.path.insert(0, str(_src_dir))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(_repo_root / ".env")

import pandas as pd  # noqa: E402
from sqlalchemy import text  # noqa: E402

from quantara.cerberus.adapters.simulated import SimulatedPaperAdapter  # noqa: E402
from quantara.chronos.types import NormalizedL1Quote  # noqa: E402
from quantara.control.discord_bridge import get_discord_bridge  # noqa: E402
from quantara.database import create_database_engine  # noqa: E402
from quantara.fortress.types import OrderSide  # noqa: E402
from quantara.market_data import NormalizedCandle, Timeframe, VolumeUnit  # noqa: E402
from quantara.strategies.spec import classify_strategy_origin  # noqa: E402
from quantara.trading.coverage import (  # noqa: E402
    TIMEFRAME_MINUTES,
    build_live_fetch_plan,
    is_bar_stale_for_timeframe,
)
from quantara.trading.enrollment import PaperEnrollmentGate  # noqa: E402
from quantara.trading.journal import SQLAlchemyExecutionJournal  # noqa: E402
from quantara.trading.pipeline import PaperTradingPipeline, TradeSignal  # noqa: E402
from quantara.trading.spec_evaluator import DynamicSpecEvaluator  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] quantara.paper_pipeline: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("quantara.paper_pipeline")

BASE_CONFIG_SYMBOLS: tuple[str, ...] = (
    "EUR/USD",
    "GBP/USD",
    "USD/JPY",
    "XAU/USD",
    "BTC/USD",
    "ETH/USD",
)
MAX_LIVE_FETCH_COUNT = 2500

SYMBOL_MAP = {
    "EUR/USD": "eur_usd",
    "GBP/USD": "gbp_usd",
    "USD/JPY": "usd_jpy",
    "AUD/USD": "aud_usd",
    "USD/CAD": "usd_cad",
    "XAU/USD": "xau_usd",
    "BTC/USD": "btc_usd",
    "ETH/USD": "eth_usd",
}

INSTRUMENT_UUIDS = {
    "EUR/USD": UUID("c366a509-dd1d-4829-b4f3-baaad24f059a"),
    "GBP/USD": UUID("8b2f8d93-07ab-46d5-95a4-eb49883a7497"),
    "USD/JPY": UUID("4a1d5e62-c820-4e31-9257-23b09f18a241"),
    "AUD/USD": uuid5(NAMESPACE_DNS, "quantara.instrument.audusd"),
    "USD/CAD": uuid5(NAMESPACE_DNS, "quantara.instrument.usdcad"),
    "XAU/USD": UUID("17c82012-2b94-42c1-80b7-57ec27a543b0"),
    "BTC/USD": UUID("9bf82ae8-9b93-456f-8514-1d0f94ee0939"),
    "ETH/USD": UUID("3c73cc0c-f6d2-4e56-b85f-62d1b0ed71ae"),
}

DEFAULT_PAPER_ACCOUNT_ID_V2 = UUID("a0000000-0000-4000-8000-000000000002")

VANTAGE_SPREADS = {
    "EUR/USD": Decimal("0.00012"),  # 1.2 pips
    "GBP/USD": Decimal("0.00018"),  # 1.8 pips
    "USD/JPY": Decimal("0.015"),    # 1.5 pips
    "AUD/USD": Decimal("0.00016"),  # 1.6 pips
    "USD/CAD": Decimal("0.00018"),  # 1.8 pips
    "XAU/USD": Decimal("0.25"),     # $0.25 on Gold
    "BTC/USD": Decimal("15.00"),    # $15.00 spread on BTC
    "ETH/USD": Decimal("1.20"),     # $1.20 spread on ETH
}

_TF_LABEL_TO_PARQUET_SUFFIX = {
    "M1": "1m",
    "M5": "5m",
    "M15": "15m",
    "M30": "30m",
    "H1": "1h",
    "H4": "4h",
    "D1": "1d",
}

_TF_MINUTES_TO_ENUM = {
    1: Timeframe.M1,
    5: Timeframe.M5,
    15: Timeframe.M15,
    30: Timeframe.M30,
    60: Timeframe.H1,
    240: Timeframe.H4,
    1440: Timeframe.D1,
}


def load_parquet_bars(data_dir: Path, symbol: str, timeframe_str: str = "15m", count: int = 150, offset: int = 0) -> list[list]:
    """Load latest candle bars from local Parquet archive with optional rolling offset."""
    prefix = SYMBOL_MAP.get(symbol, symbol.lower().replace("/", "_"))
    parquet_path = data_dir / f"{prefix}_{timeframe_str}.parquet"
    if not parquet_path.exists():
        logger.warning("Historical archive not found: %s", parquet_path)
        return []

    try:
        df = pd.read_parquet(parquet_path)
        p_len = len(df)
        end_idx = p_len - offset if offset > 0 else p_len
        end_idx = max(count, end_idx)
        start_idx = max(0, end_idx - count)
        sliced = df.iloc[start_idx:end_idx]
        bars = []
        for _, row in sliced.iterrows():
            start_ms = int(row["bar_start_ns"] // 1_000_000)
            end_ms = int(row["bar_end_ns"] // 1_000_000)
            bars.append([
                start_ms,
                float(row["open"]),
                float(row["high"]),
                float(row["low"]),
                float(row["close"]),
                float(row["volume"]),
                end_ms,
            ])
        return bars
    except Exception as e:
        logger.error("Failed loading candles from %s: %s", parquet_path, e)
        return []


class PaperPipelineRunner:
    """Manages the lifecycle of enrolled strategies and forward execution."""

    def __init__(
        self,
        account_id: UUID = DEFAULT_PAPER_ACCOUNT_ID_V2,
        specs_dir: Path = _src_dir / "quantara" / "strategies" / "specs",
        data_dir: Path = _repo_root / "data" / "historical",
        target_symbols: list[str] | None = None,
        include_test: bool = False,
        is_replay: bool = False,
        track: str = "paper_research",
    ) -> None:
        self.account_id = account_id
        self.specs_dir = specs_dir
        self.data_dir = data_dir
        self.explicit_symbols: list[str] | None = (
            None
            if (not target_symbols or [s.lower() for s in target_symbols] == ["auto"])
            else list(target_symbols)
        )
        self.target_symbols = (
            list(BASE_CONFIG_SYMBOLS)
            if self.explicit_symbols is None
            else list(self.explicit_symbols)
        )
        self.include_test = include_test
        self.is_replay = is_replay
        self.feed_mode = "REPLAY" if is_replay else "LIVE_FEED"
        self.data_mode = "HISTORICAL_REPLAY" if is_replay else "LIVE_FEED"
        self.track = track

        self.engine = create_database_engine()
        self.journal = SQLAlchemyExecutionJournal(self.engine)
        self.enrollment_gate = PaperEnrollmentGate(self.engine)
        self.evaluator = DynamicSpecEvaluator(specs_dir=self.specs_dir)
        from quantara.trading.position_sizing import UniversalPositionSizer
        self.position_sizer = UniversalPositionSizer()

        self.adapter = SimulatedPaperAdapter()
        from quantara.market_data.health_monitor import DataFeedHealthMonitor
        self.feed_monitor = DataFeedHealthMonitor()
        from quantara.market_data.paper_feed import VantageDemoBridgeQuoteSource
        self.bridge_source = VantageDemoBridgeQuoteSource()
        self.pipelines: dict[str, PaperTradingPipeline] = {}
        self.cycle_step: int = 0
        self._init_account()

    def _init_account(self) -> None:
        """Ensure paper account exists and matches target track nominal size."""
        acc = self.journal.get_paper_account(self.account_id)
        # Determine track-specific nominal size
        if self.track == "prop_evaluation":
            nominal_cash = Decimal("5000.00")
            acc_name = "QUANTARA_PROP_5K_SOAK"
        elif self.track == "personal_live":
            nominal_cash = Decimal("1000.00")
            acc_name = "QUANTARA_PERSONAL_1K_SOAK"
        else:
            nominal_cash = Decimal("100000.00")
            acc_name = "QUANTARA_PAPER_PRIMARY"

        if acc is None:
            logger.info("Initializing paper account %s for track '%s' with $%s USD", self.account_id, self.track, nominal_cash)
            self.journal.create_paper_account(
                account_id=self.account_id,
                account_name=acc_name,
                initial_cash=nominal_cash,
                currency="USD",
            )
        else:
            logger.info(
                "Connected to paper account: %s (%s %s) [Track: %s, Feed: %s]",
                acc.account_name,
                acc.cash_balance,
                acc.currency,
                self.track,
                self.feed_mode,
            )

    def get_enrolled_strategies(self, include_test: bool | None = None) -> list[dict]:
        """Fetch active strategies for this account from database, excluding non-production by default."""
        inc_test = self.include_test if include_test is None else include_test
        query = text(
            """
            SELECT e.strategy_id, e.account_id, e.enrolled_by, e.enrolled_at, e.policy_config,
                   p.validation_scope, COALESCE(e.origin, p.origin, 'production') AS origin
            FROM trading.enrolled_strategies e
            JOIN registry.promoted_strategies p ON e.strategy_id = p.strategy_id
            WHERE e.account_id = :account_id AND e.active = TRUE
            """
        )
        with self.engine.connect() as conn:
            rows = conn.execute(query, {"account_id": self.account_id}).fetchall()
            strategies = []
            for r in rows:
                strat_id = r[0]
                origin = classify_strategy_origin(strat_id, r[6])
                if not inc_test and origin != "production":
                    continue
                strategies.append(
                    {
                        "strategy_id": strat_id,
                        "account_id": r[1],
                        "enrolled_by": r[2],
                        "enrolled_at": r[3],
                        "policy_config": r[4],
                        "validation_scope": r[5],
                        "origin": origin,
                    }
                )
            return strategies

    def _get_pipeline(self, strategy_id: str, symbol: str) -> PaperTradingPipeline:
        """Get or create PaperTradingPipeline for a strategy."""
        pipe_key = f"{strategy_id}:{symbol}"
        if pipe_key not in self.pipelines:
            inst_id = INSTRUMENT_UUIDS.get(symbol, uuid4())
            acc = self.journal.get_paper_account(self.account_id)
            cash = acc.cash_balance if acc else Decimal("100000.00")

            pipeline = PaperTradingPipeline(
                account_id=self.account_id,
                strategy_id=strategy_id,
                instrument_id=inst_id,
                symbol=symbol,
                adapter=self.adapter,
                journal=self.journal,
                enrollment_gate=self.enrollment_gate,
                initial_cash=cash,
                data_mode=self.data_mode,
            )
            self.pipelines[pipe_key] = pipeline
        return self.pipelines[pipe_key]

    async def run_cycle(self, offset: int | None = None) -> dict:
        """Execute one forward evaluation cycle across all symbols and enrolled strategies."""
        self.cycle_step += 1
        if self.feed_mode == "LIVE_FEED":
            if offset is not None and offset != 0:
                raise ValueError(f"Offset {offset} is strictly prohibited in LIVE_FEED mode (Item 5 invariant)")
            step_offset = 0
        elif offset is not None:
            step_offset = offset
        elif self.is_replay:
            step_offset = max(0, 300 - (self.cycle_step % 300))
        else:
            step_offset = 0

        logger.info(
            "--- Starting Paper Execution Cycle #%d (%s Offset: -%d bars) ---",
            self.cycle_step,
            "Replay" if self.is_replay else "Live Feed",
            step_offset,
        )
        self.evaluator.reload_specs()
        self.evaluator.reset_cycle_counters()
        enrolled = self.get_enrolled_strategies()
        enrolled_keys = {s["strategy_id"] for s in enrolled}
        logger.info("Found %d active enrolled strategies in database", len(enrolled_keys))

        fetch_plan = build_live_fetch_plan(
            self.evaluator.active_strategies,
            enrolled_keys=enrolled_keys,
            config_symbols=BASE_CONFIG_SYMBOLS,
            explicit_symbols=self.explicit_symbols,
            max_fetch_count=MAX_LIVE_FETCH_COUNT,
        )
        self.target_symbols = list(fetch_plan.keys())

        acc = self.journal.get_paper_account(self.account_id)
        current_cash = acc.cash_balance if acc else Decimal("100000.00")

        executions_count = 0
        signals_count = 0

        for symbol, tf_plan in fetch_plan.items():
            live_q = None
            bid_price = None
            ask_price = None

            # 1. Fetch latest live quote FIRST in LIVE_FEED mode so broker_timestamp stays fresh
            if self.feed_mode == "LIVE_FEED":
                try:
                    live_q = self.bridge_source.fetch_latest_quote(symbol)
                    bid_price = live_q.bid
                    ask_price = live_q.ask
                except Exception as exc:
                    logger.debug("Bridge quote fetch failed for %s: %s", symbol, exc)

            now_utc = datetime.now(UTC)
            broker_time = (
                datetime.fromtimestamp(live_q.event_time_ns / 1e9, tz=UTC)
                if (live_q is not None and live_q.event_time_ns > 0)
                else getattr(self.bridge_source, "last_broker_timestamp", None) or now_utc
            )

            from quantara.trading.weekend_flatten import is_crypto_24_7, is_weekend_flatten_window
            market_is_open = not is_weekend_flatten_window(now_utc) or is_crypto_24_7(symbol)

            # 2. Fetch and validate every required timeframe per symbol
            bars_map: dict[int, list[list[Any]]] = {}
            for tf_label, req_count in tf_plan.items():
                tf_mins = TIMEFRAME_MINUTES.get(tf_label, 15)
                fetched_bars: list[list[Any]] = []
                if self.feed_mode == "LIVE_FEED":
                    try:
                        fetched_bars = self.bridge_source.fetch_candles_raw(
                            symbol,
                            tf_label,
                            count=req_count,
                            offset=0,
                            data_mode="LIVE_FEED",
                        )
                    except Exception as exc:
                        logger.debug("Bridge candle fetch failed for %s (%s): %s", symbol, tf_label, exc)
                else:
                    tf_suffix = _TF_LABEL_TO_PARQUET_SUFFIX.get(tf_label, tf_label.lower())
                    scale = max(1, tf_mins // 15)
                    fetched_bars = load_parquet_bars(
                        self.data_dir,
                        symbol,
                        tf_suffix,
                        count=req_count,
                        offset=step_offset // scale,
                    )

                if not fetched_bars:
                    continue

                tf_latest = fetched_bars[-1]
                tf_candle_ts = datetime.fromtimestamp(int(tf_latest[6]) / 1000.0, tz=UTC)

                # Closed-bar invariant: never process still-forming bars
                if self.feed_mode == "LIVE_FEED" and tf_candle_ts > (broker_time + timedelta(seconds=2)):
                    logger.warning(
                        "Rejecting still-forming bar for %s (%s): bar_close=%s > broker_time=%s",
                        symbol,
                        tf_label,
                        tf_candle_ts,
                        broker_time,
                    )
                    continue

                # Timeframe-aware stale bar validation
                if (
                    self.feed_mode == "LIVE_FEED"
                    and market_is_open
                    and is_bar_stale_for_timeframe(broker_time, tf_candle_ts, tf_mins)
                ):
                    logger.warning(
                        "Rejecting stale bar for %s (%s, threshold=%ds): bar_close=%s, broker_time=%s",
                        symbol,
                        tf_label,
                        int(tf_mins * 60 * 2),
                        tf_candle_ts.isoformat(),
                        broker_time.isoformat(),
                    )
                    continue

                bars_map[tf_mins] = fetched_bars

            if not bars_map:
                if self.feed_mode == "LIVE_FEED":
                    if live_q is not None and live_q.event_time_ns > 0:
                        q_ts = datetime.fromtimestamp(live_q.event_time_ns / 1e9, tz=UTC)
                        self.feed_monitor.record_quote(symbol, q_ts)
                        self.feed_monitor.check_and_alert_transition(symbol)
                    logger.warning(
                        "LIVE_FEED: No valid closed bars for %s (requested=%s); refusing parquet fallback",
                        symbol,
                        dict(tf_plan),
                    )
                continue

            finest_tf_mins = min(bars_map.keys())
            primary_bars = bars_map[finest_tf_mins]
            latest_raw = primary_bars[-1]
            latest_close = Decimal(str(latest_raw[4]))
            latest_vol = Decimal(str(latest_raw[5]))
            candle_ts = datetime.fromtimestamp(int(latest_raw[6]) / 1000.0, tz=UTC)

            inst_id = INSTRUMENT_UUIDS.get(symbol)

            if bid_price is None or ask_price is None:
                spread = VANTAGE_SPREADS.get(symbol, latest_close * Decimal("0.00015"))
                half_spread = spread / Decimal("2")
                bid_price = latest_close - half_spread
                ask_price = latest_close + half_spread

            if not market_is_open:
                logger.info(
                    "MARKET_CLOSED (Weekend Flatten Window Fri 21:00 - Sun 21:00 UTC) for %s. bar_close=%s, tick_ts=%s, now=%s. Skipping entry evaluation.",
                    symbol, candle_ts.isoformat(), broker_time.isoformat(), now_utc.isoformat(),
                )
                continue

            # Record feed freshness in health monitor using the finest valid timeframe
            self.feed_monitor.record_quote(symbol, broker_time)
            self.feed_monitor.record_candle(
                symbol,
                candle_ts,
                timeframe_seconds=float(finest_tf_mins * 60),
            )
            self.feed_monitor.check_and_alert_transition(symbol)

            self.adapter.set_market_quote(symbol, bid_price, ask_price, latest_vol, instrument_id=inst_id)

            # 2. Evaluate only enrolled StrategySpecs for this symbol
            setups = self.evaluator.evaluate(
                symbol=symbol,
                bars=bars_map,
                account_balance=current_cash,
                active_keys=enrolled_keys,
            )
            setups_by_strategy = {
                s.strategy_key: s for s in setups if s.strategy_key in enrolled_keys
            }

            if setups_by_strategy:
                logger.info("Symbol %s triggered %d setups: %s", symbol, len(setups_by_strategy), list(setups_by_strategy.keys()))

            # 3. Present closed bar to each enrolled strategy for this symbol
            for s_info in enrolled:
                strat_key = s_info["strategy_id"]
                pipeline = self._get_pipeline(strat_key, symbol)
                setup = setups_by_strategy.get(strat_key)

                if setup is None and pipeline.current_position_qty == Decimal("0"):
                    continue

                if setup is not None:
                    # Phase 1 Invariant: Pause new entries if feed is stale in LIVE_FEED mode
                    should_pause, pause_reason = self.feed_monitor.should_pause_entries(symbol, data_mode=self.data_mode)
                    if should_pause and pipeline.current_position_qty == Decimal("0"):
                        logger.warning("Feed staleness pause active for %s: %s (new entry skipped)", symbol, pause_reason)
                        self.feed_monitor.emit_alert_if_needed(symbol, pause_reason)
                        continue

                    signals_count += 1
                    side_str = getattr(setup, "side", None) or getattr(setup, "direction", "LONG")
                    side = OrderSide.BUY if str(side_str).upper() == "LONG" else OrderSide.SELL
                    live_exec_ref = ask_price if side == OrderSide.BUY else bid_price
                    qty = getattr(setup, "quantity", None) or getattr(setup, "size", Decimal("0.05"))

                    # Fail closed if live quote has already blown past setup TP or SL
                    if (
                        pipeline.current_position_qty == Decimal("0")
                        and setup.take_profit is not None
                        and (
                            (side == OrderSide.BUY and live_exec_ref >= setup.take_profit)
                            or (side == OrderSide.SELL and live_exec_ref <= setup.take_profit)
                        )
                    ):
                        logger.warning(
                            "Skipping stale setup %s on %s: live %s (%s) already crossed take_profit (%s)",
                            strat_key,
                            symbol,
                            side.value,
                            live_exec_ref,
                            setup.take_profit,
                        )
                        continue
                    if (
                        pipeline.current_position_qty == Decimal("0")
                        and setup.stop_loss is not None
                        and (
                            (side == OrderSide.BUY and live_exec_ref <= setup.stop_loss)
                            or (side == OrderSide.SELL and live_exec_ref >= setup.stop_loss)
                        )
                    ):
                        logger.warning(
                            "Skipping stale setup %s on %s: live %s (%s) already crossed stop_loss (%s)",
                            strat_key,
                            symbol,
                            side.value,
                            live_exec_ref,
                            setup.stop_loss,
                        )
                        continue

                    # Dynamic Percentage Risk Sizing with quote-to-USD rate & base-unit conversion (Rule 3 & ADR-12)
                    if setup.stop_loss is not None and abs(live_exec_ref - setup.stop_loss) > Decimal("0"):
                        try:
                            from quantara.trading.position_sizing import (
                                calculate_paper_order_quantity,
                            )

                            paper_units = calculate_paper_order_quantity(
                                account_equity=current_cash,
                                risk_pct=Decimal("0.01"),  # 1.0% institutional risk
                                entry_price=live_exec_ref,
                                stop_loss=setup.stop_loss,
                                symbol=symbol,
                                sizer=self.position_sizer,
                                max_order_notional=pipeline.policy_config.max_order_notional,
                            )
                            if paper_units > Decimal("0"):
                                qty = paper_units
                        except Exception as ps_err:
                            logger.warning("Dynamic position sizing fallback on %s: %s", symbol, ps_err)

                    trade_signal = TradeSignal(
                        side=side,
                        quantity=qty,
                        stop_loss=setup.stop_loss,
                        take_profit=setup.take_profit,
                        risk_reward_ratio=getattr(setup, "risk_reward_ratio", Decimal("2.0")),
                        ai_summary=f"Automated Spec Setup: {setup.strategy_key} on {symbol}",
                    )
                    pipeline.strategy_signal_fn = lambda c, s=trade_signal: s
                else:
                    pipeline.strategy_signal_fn = None

                # Create NormalizedCandle and Quote for pipeline step
                step_tf_mins = finest_tf_mins
                step_raw = latest_raw
                if setup is not None:
                    # Match the triggered strategy's primary timeframe bar if available
                    spec_obj = self.evaluator.active_strategies.get(strat_key)
                    if spec_obj and spec_obj.universe.timeframes:
                        from quantara.trading.spec_evaluator import timeframe_to_minutes

                        cand_tf_mins = timeframe_to_minutes(spec_obj.universe.timeframes[0])
                        if cand_tf_mins in bars_map and bars_map[cand_tf_mins]:
                            step_tf_mins = cand_tf_mins
                            step_raw = bars_map[cand_tf_mins][-1]

                bar_time_utc = datetime.fromtimestamp(int(step_raw[6]) / 1000, tz=UTC)
                candle = NormalizedCandle(
                    instrument_id=pipeline.instrument_id,
                    specification_id=uuid4(),
                    source_id=uuid4(),
                    mapping_id=uuid4(),
                    run_id=uuid4(),
                    timeframe=_TF_MINUTES_TO_ENUM.get(step_tf_mins, Timeframe.M15),
                    bar_start_ns=int(step_raw[0]) * 1_000_000,
                    bar_end_ns=int(step_raw[6]) * 1_000_000,
                    open=Decimal(str(step_raw[1])),
                    high=Decimal(str(step_raw[2])),
                    low=Decimal(str(step_raw[3])),
                    close=Decimal(str(step_raw[4])),
                    volume=Decimal(str(step_raw[5])),
                    volume_unit=VolumeUnit.BASE,
                    availability_time=bar_time_utc,
                    ingestion_time=bar_time_utc,
                )
                quote = NormalizedL1Quote(
                    instrument_id=pipeline.instrument_id,
                    source="chronos_replay" if self.is_replay else "vantage_demo_tunnel",
                    sequence=int(step_raw[6] // 1000),
                    event_time_ns=live_q.event_time_ns if (self.feed_mode == "LIVE_FEED" and live_q is not None) else int(step_raw[6]) * 1_000_000,
                    bid=bid_price,
                    ask=ask_price,
                    bid_size=Decimal("100000.0"),
                    ask_size=Decimal("100000.0"),
                    received_time_ns=int(datetime.now(UTC).timestamp() * 1_000_000_000),
                )

                report = await pipeline.step_candle(candle, quote)
                if report.signal_emitted:
                    logger.info(
                        "Signal Evaluated: Strategy=%s | Verdict=%s | FillPrice=%s | FillQty=%s",
                        strat_key,
                        report.risk_verdict,
                        report.fill_price,
                        report.fill_quantity,
                    )
                    if report.fill_quantity is not None and report.fill_quantity > Decimal("0"):
                        executions_count += 1
                        try:
                            bridge = get_discord_bridge()
                            side_str = "BUY" if pipeline.current_position_qty > 0 else "SELL"
                            bridge.post_paper_fill_card(
                                strategy_key=strat_key,
                                symbol=symbol,
                                side=side_str,
                                quantity=float(report.fill_quantity),
                                entry_price=float(report.fill_price or latest_close),
                                pnl=None,
                            )
                        except Exception as e:
                            logger.debug("Failed to post paper fill card to Discord: %s", e)
                elif report.risk_verdict.startswith("EXIT_"):
                    executions_count += 1
                    logger.info(
                        "Exit Executed: Strategy=%s | %s | FillPrice=%s | Qty=%s",
                        strat_key,
                        report.risk_verdict,
                        report.fill_price,
                        report.fill_quantity,
                    )
                    try:
                        bridge = get_discord_bridge()
                        bridge.post_paper_fill_card(
                            strategy_key=strat_key,
                            symbol=symbol,
                            side="CLOSE",
                            quantity=float(report.fill_quantity or 0.0),
                            entry_price=float(report.fill_price or latest_close),
                            pnl=None,
                        )
                    except Exception as e:
                        logger.debug("Failed to post paper exit card to Discord: %s", e)

        # Summary
        summary = self.get_portfolio_summary()
        self.print_summary(summary, signals_count, executions_count)
        return summary

    def get_portfolio_summary(self) -> dict:
        """Query portfolio metrics and open positions."""
        acc = self.journal.get_paper_account(self.account_id)
        cash = acc.cash_balance if acc else Decimal("100000.00")

        positions_query = text(
            """
            SELECT symbol, quantity, entry_price, current_price, unrealized_pnl, updated_at
            FROM trading.paper_positions
            WHERE account_id = :account_id AND quantity != 0
            """
        )
        with self.engine.connect() as conn:
            pos_rows = conn.execute(positions_query, {"account_id": self.account_id}).fetchall()
            positions = [
                {
                    "symbol": r[0],
                    "quantity": r[1],
                    "entry_price": r[2],
                    "current_price": r[3],
                    "unrealized_pnl": r[4],
                    "updated_at": r[5],
                }
                for r in pos_rows
            ]

        total_unrealized = sum((p["unrealized_pnl"] for p in positions), Decimal("0"))
        equity = cash + total_unrealized

        return {
            "account_id": str(self.account_id),
            "cash_balance": cash,
            "total_unrealized_pnl": total_unrealized,
            "equity": equity,
            "open_positions": positions,
        }

    def print_summary(self, summary: dict, signals: int, fills: int) -> None:
        """Format and log an authoritative portfolio status table."""
        logger.info("==================================================================")
        logger.info("📊 QUANTARA PAPER TRADING EXECUTION COCKPIT")
        logger.info("==================================================================")
        logger.info("Account ID:        %s", summary["account_id"])
        logger.info("Target Track:      %s", self.track.upper())
        logger.info("Soak Feed Mode:    %s (Graduation %s)", self.feed_mode, "ELIGIBLE" if not self.is_replay else "BLOCKED")
        logger.info("Cash Balance:      $%s USD", f"{summary['cash_balance']:,.2f}")
        logger.info("Unrealized PnL:    $%s USD", f"{summary['total_unrealized_pnl']:,.2f}")
        logger.info("Total Equity:      $%s USD", f"{summary['equity']:,.2f}")
        logger.info(
            "Signals Evaluated: %d | Fills Executed: %d | Insufficient Warmup Skips: %d",
            signals,
            fills,
            getattr(self.evaluator, "insufficient_warmup_count", 0),
        )
        logger.info("Symbols Monitored: %s", ", ".join(self.target_symbols))
        logger.info("Open Positions:    %d", len(summary["open_positions"]))
        for p in summary["open_positions"]:
            logger.info(
                "  -> %s: Qty=%s | Entry=%s | Mark=%s | PnL=$%s",
                p["symbol"],
                p["quantity"],
                p["entry_price"],
                p["current_price"],
                p["unrealized_pnl"],
            )
        logger.info("==================================================================")


async def main_async(args: argparse.Namespace) -> None:
    from quantara.system.versioning import record_daemon_startup
    record_daemon_startup("paper-pipeline")

    account_id = UUID(args.account_id)
    symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    runner = PaperPipelineRunner(
        account_id=account_id,
        target_symbols=symbols,
        include_test=args.include_test,
        is_replay=(args.mode == "replay"),
        track=args.track,
    )

    if args.soak_bars and args.soak_bars > 0:
        logger.info("Executing forward soak across %d historical live closed bars...", args.soak_bars)
        for offset_bar in range(args.soak_bars, -1, -1):
            await runner.run_cycle(offset=offset_bar)
        logger.info("Completed forward soak across %d bars.", args.soak_bars)
        if not args.continuous:
            return

    if args.once:
        await runner.run_cycle()
        return

    logger.info("Starting continuous paper execution pipeline (Interval: %ds)", args.interval)
    while True:
        try:
            await runner.run_cycle()
        except Exception as e:
            logger.error("Error during paper cycle: %s", e, exc_info=True)
        await asyncio.sleep(args.interval)


def main() -> None:
    parser = argparse.ArgumentParser(description="Quantara Authoritative Paper Trading Pipeline")
    parser.add_argument("--once", action="store_true", help="Run a single forward evaluation cycle")
    parser.add_argument("--continuous", action="store_true", help="Run continuously in background")
    parser.add_argument("--interval", type=int, default=60, help="Loop interval in seconds (default: 60)")
    parser.add_argument(
        "--soak-bars",
        type=int,
        default=0,
        help="Number of historical live closed bars to sequentially forward-soak through",
    )
    parser.add_argument(
        "--include-test",
        action="store_true",
        default=False,
        help="Include non-production (test/dogfood) strategies in paper execution",
    )
    parser.add_argument(
        "--mode",
        type=str,
        choices=["live_feed", "replay"],
        default="live_feed",
        help="Soak feed mode: live_feed (graduation eligible) or replay (graduation blocked)",
    )
    parser.add_argument(
        "--track",
        type=str,
        choices=["personal_live", "prop_evaluation", "paper_research"],
        default="paper_research",
        help="Target execution track being soak tested",
    )
    parser.add_argument(
        "--account-id",
        type=str,
        default=str(DEFAULT_PAPER_ACCOUNT_ID_V2),
        help="Target paper account UUID",
    )
    parser.add_argument(
        "--symbols",
        type=str,
        default="auto",
        help="Comma-separated symbols or 'auto' to derive from enrolled specs + config defaults",
    )
    args = parser.parse_args()

    if not args.once and not args.continuous:
        args.once = True

    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()
