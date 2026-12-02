"""Quantara Live Trading Daemon & Atlas Telegram Operations Console (Phase 7)."""

from __future__ import annotations

import asyncio
import html
import logging
import signal
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import aiohttp

from quantara.ai.halx_client import HalxDecisionClient
from quantara.cerberus.gateway import CerberusGateway
from quantara.control import (
    AtlasAuditLogger,
    AtlasBot,
    AtlasOperationsStore,
    AtlasRBACManager,
    AtlasRole,
    AtlasRouter,
    AtlasUser,
    TradeRequestRecord,
)
from quantara.control.api import QuantaraControlAPI
from quantara.control.discord_transport import get_discord_transport
from quantara.control.gateway import TelegramControlGateway
from quantara.control.live_transport import LiveTelegramTransport
from quantara.control.views import AtlasViewFormatter
from quantara.control.web import broadcaster, create_app
from quantara.fortress.engine import FortressRiskEngine
from quantara.fortress.kill_switch import KillSwitchManager
from quantara.fortress.types import KillSwitchState
from quantara.portfolio.risk_parity import MultiAssetRiskParityEngine
from quantara.trading.candles import aggregate_candles
from quantara.trading.mtm import MarkToMarketEngine
from quantara.trading.news_guard import NewsCalendarFetcher, NewsCalendarGuard
from quantara.trading.persistence import PostgresStatePersistence
from quantara.trading.sentiment import FinancialSentimentEngine
from quantara.trading.setups import StrategyEvaluator, calculate_risk_position_size
from quantara.trading.spec_evaluator import DynamicSpecEvaluator
from quantara.trading.strategy_tracker import StrategyPerformanceTracker
from quantara.vault.config import LiveVaultConfig, create_fortress_config_from_vault

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("quantara.daemon")


def get_symbol_price_step(symbol: str, fallback_ref: Decimal | None = None) -> Decimal:
    """Return appropriate tick / pipette decimal quantization step for symbol."""
    sym = symbol.upper().replace("/", "").replace("_", "")
    if sym.endswith("USDT"):
        sym = sym[:-1]
    if sym in ("EURUSD", "GBPUSD", "AUDUSD", "NZDUSD", "USDCAD", "USDCHF"):
        return Decimal("0.00001")
    if "JPY" in sym:
        return Decimal("0.001")
    if fallback_ref is not None:
        exp = fallback_ref.as_tuple().exponent
        if isinstance(exp, int) and exp < -2:
            return Decimal("10") ** exp
    return Decimal("0.01")


class QuantaraDaemon:
    def __init__(self, broker: str = "mt5") -> None:
        import os

        selected_broker = os.environ.get("QUANTARA_BROKER", broker).lower()
        self.vault = LiveVaultConfig()  # type: ignore[call-arg]

        # Core Architecture
        self.kill_switch = KillSwitchManager()
        self.fortress_config = create_fortress_config_from_vault(
            self.vault, max_drawdown_pct=Decimal("0.10")
        )
        self.fortress = FortressRiskEngine(
            config=self.fortress_config,
            kill_switch=self.kill_switch,
        )
        self.cerberus = CerberusGateway()

        # Legacy Gateway & API Bridge
        founder_tg_id = self.vault.authorized_founder_tg_id.get_secret_value()
        self.gateway = TelegramControlGateway(authorized_founder_id=founder_tg_id)
        self.control_api = QuantaraControlAPI(
            gateway=self.gateway,
            fortress=self.fortress,
            cerberus=self.cerberus,
            kill_switch=self.kill_switch,
        )

        # Atlas Operations Console Infrastructure
        self.rbac = AtlasRBACManager()
        self.audit_logger = AtlasAuditLogger()
        self.store = AtlasOperationsStore()

        # Optional Broker Adapter (Vantage MT5)
        self.adapter: Any = None
        if selected_broker == "mt5":
            from pydantic import SecretStr

            from quantara.cerberus.adapters.mt5 import (
                HttpMT5Transport,
                MetaTrader5Adapter,
                MetaTrader5AdapterConfig,
            )

            bridge_url = self.vault.mt5_bridge_url or "http://127.0.0.1:8001"
            account_id = self.vault.mt5_login or 10000000
            password = self.vault.mt5_password or SecretStr("Rq8#p%h!")
            server = self.vault.mt5_server or "VantageMarkets-Demo"

            mt5_cfg = MetaTrader5AdapterConfig(
                bridge_url=bridge_url,
                account_id=account_id,
                password=password,
                server=server,
            )
            transport = HttpMT5Transport(base_url=bridge_url)
            self.adapter = MetaTrader5Adapter(config=mt5_cfg, transport=transport)
            logger.info(
                "Initialized MetaTrader5Adapter for Vantage MT5 (Login: %d, Server: %s)",
                account_id,
                server,
            )

        # Multi-symbol evaluators (Crypto & Forex), MTM engine, and PostgreSQL persistence
        self.symbols = ["BTCUSDT", "ETHUSDT", "EURUSD", "GBPUSD", "USDJPY", "XAUUSD"]
        self.timeframes = (5, 15, 60)
        self.evaluators = {
            (s, minutes): StrategyEvaluator(
                symbol=s, timeframe=f"M{minutes}" if minutes != 60 else "H1"
            )
            for s in self.symbols
            for minutes in self.timeframes
        }
        specs_dir = Path(__file__).resolve().parent.parent / "strategies" / "specs"
        self.spec_evaluator = DynamicSpecEvaluator(specs_dir=specs_dir)
        self.strategy_tracker = StrategyPerformanceTracker(
            specs_dir=specs_dir,
            allocated_capital=Decimal("1000.00"),
        )
        self.mtm_engine = MarkToMarketEngine(initial_equity=None)
        self.persistence = PostgresStatePersistence()
        self._broker_calibrated: bool = False

        # Restore positions, accounts, and closed trades from DB if available
        loaded_accounts = self.persistence.load_accounts()
        if loaded_accounts:
            self.store.accounts.update(loaded_accounts)
        loaded_positions = self.persistence.load_positions()
        if loaded_positions:
            self.store.positions.update(loaded_positions)
        loaded_closed = self.persistence.load_closed_trades()
        if loaded_closed:
            self.store.closed_trades.extend(loaded_closed)

        # Register Founder as Super Admin
        founder_user = AtlasUser(
            user_id=uuid4(),
            telegram_id=founder_tg_id,
            username="Founder",
            display_name="Jay (Founder)",
            role=AtlasRole.SUPER_ADMIN,
        )
        self.rbac.register_user(founder_user)

        env_name = "VANTAGE_MT5" if selected_broker == "mt5" else "PAPER"
        self.news_guard = NewsCalendarGuard()
        self.news_fetcher = NewsCalendarFetcher(guard=self.news_guard, refresh_hours=6)
        self.router = AtlasRouter(
            rbac=self.rbac,
            audit_logger=self.audit_logger,
            store=self.store,
            environment=env_name,
            persistence=self.persistence,
            adapter=self.adapter,
            broker_account=(f"{server}:{account_id}" if self.adapter else "PAPER"),
            news_guard=self.news_guard,
        )

        # Telegram Transport & Atlas Bot Runner
        self.admin_transport = LiveTelegramTransport(
            self.vault.telegram_admin_bot_token.get_secret_value()
        )
        self.bot = AtlasBot(transport=self.admin_transport, router=self.router)
        self.running = True

        # Phase 8: Risk Parity engine + realized vol tracking (20-bar rolling)
        self.risk_parity = MultiAssetRiskParityEngine()
        self._realized_vols: dict[str, Decimal] = {}  # symbol -> annualized vol estimate

        # Phase 8 M3: Macro & Crypto Financial Sentiment Engine
        self.sentiment_engine = FinancialSentimentEngine(refresh_minutes=20)
        self.alerts_channel_id = getattr(self.vault, "telegram_alerts_channel_id", None)

        # Phase 8 M5: HAL-X THX-02 Microsecond Decision Sentinel Gate
        self.sentinel = HalxDecisionClient()

        # Inject risk parity, sentiment & sentinel state into router
        self.router._risk_parity = self.risk_parity
        self.router._realized_vols = self._realized_vols
        self.router._sentiment_engine = self.sentiment_engine
        self.router._sentinel = self.sentinel

        # Web Trading Dashboard & Telemetry Hub
        self.web_app = create_app(
            store=self.store,
            adapter=self.adapter,
            kill_switch=self.kill_switch,
            fortress_config=self.fortress_config,
        )

    async def run_strategy_feed(self) -> None:
        """Evaluate real mathematical setups across symbols on closed candles."""
        founder_tg_id = self.vault.authorized_founder_tg_id.get_secret_value()
        symbols_str = ", ".join(self.symbols)

        logger.info("Strategy evaluation feed started for %s (M5/M15 closed bars).", symbols_str)
        await asyncio.sleep(5)

        # Baseline sync with live broker before entering market loop
        await self.router.sync_broker_state()

        async with aiohttp.ClientSession() as session:
            while self.running:
                try:
                    # Reconcile and protect existing exposure even when entries are paused.
                    synced = await self.router.sync_broker_state()
                    if self.adapter:
                        outcomes = await self.adapter.manage_stops()
                        for outcome in outcomes:
                            logger.info("Position protection: %s", outcome)
                    if (
                        (self.adapter is None or synced)
                        and not self.store.emergency_killed
                        and not self.store.paused_scopes
                    ):
                        account = self.store.accounts.get("ACC-VANTAGE")
                        if (
                            not self._broker_calibrated
                            and account
                            and account.equity > Decimal("0")
                            and (self.adapter is None or account.balance != Decimal("999.83"))
                        ):
                            self.mtm_engine.reset_peak_equity(account.equity)
                            self._broker_calibrated = True
                            logger.info(
                                "Calibrated live broker peak equity to $%s",
                                account.equity,
                            )

                        account_balance = (
                            account.balance
                            if account and account.balance > Decimal("0")
                            else Decimal("0.00")
                        )

                        # Hot-reload declarative strategy specs from disk
                        if getattr(self, "spec_evaluator", None) is not None:
                            self.spec_evaluator.reload_specs()

                        for symbol in self.symbols:
                            raw_candles: list[Any] = []
                            if self.adapter:
                                raw_candles = await self.adapter.fetch_candles(
                                    symbol.removesuffix("T") if symbol.endswith("USDT") else symbol,
                                    count=750,
                                )
                            elif symbol in ("BTCUSDT", "ETHUSDT"):
                                api_url = (
                                    f"https://data-api.binance.vision/api/v3/klines?"
                                    f"symbol={symbol}&interval=1m&limit=750"
                                )
                                try:
                                    async with session.get(
                                        api_url,
                                        timeout=aiohttp.ClientTimeout(total=8),
                                    ) as resp:
                                        if resp.status == 200:
                                            res = await resp.json()
                                            if isinstance(res, list):
                                                raw_candles = res
                                except Exception as err:
                                    logger.debug(
                                        "Binance klines fetch error for %s: %s", symbol, err
                                    )

                            if not raw_candles or len(raw_candles) < 30:
                                continue

                            # For closed-market feeds (Forex), take trailing contiguous segment
                            contiguous_candles = raw_candles
                            for i in range(len(raw_candles) - 1, 0, -1):
                                if int(raw_candles[i][0]) != int(raw_candles[i - 1][0]) + 60_000:
                                    contiguous_candles = raw_candles[i:]
                                    break

                            if len(contiguous_candles) < 30:
                                continue

                            now_ms = int(datetime.now(UTC).timestamp() * 1000)
                            try:
                                bars = {
                                    minutes: aggregate_candles(contiguous_candles, minutes, now_ms)
                                    for minutes in self.timeframes
                                }
                            except ValueError as err:
                                logger.warning("Skipping invalid candles for %s: %s", symbol, err)
                                continue
                            closed_m1 = aggregate_candles(contiguous_candles, 1, now_ms)
                            if not closed_m1 or now_ms - closed_m1[-1][6] > 120_000:
                                logger.warning("Skipping stale feed for %s", symbol)
                                continue
                            latest_close = Decimal(str(closed_m1[-1][4]))

                            # Live telemetry: broadcast active bar mutation (ADR-12, ADR-14)
                            last_bar = contiguous_candles[-1]
                            await broadcaster.broadcast(
                                {
                                    "type": "bar_update",
                                    "timestamp": datetime.now(UTC).isoformat(),
                                    "symbol": symbol,
                                    "candle": {
                                        "time": int(last_bar[0] / 1000),
                                        "open": str(last_bar[1]),
                                        "high": str(last_bar[2]),
                                        "low": str(last_bar[3]),
                                        "close": str(last_bar[4]),
                                        "volume": str(last_bar[5]),
                                        "is_closed": False,
                                    },
                                }
                            )

                            # Phase 8 M1: Update realized volatility for risk parity sizing.
                            # Use last 20 M1 closes → daily vol annualized (sqrt(1440) ≈ 37.9).
                            if len(closed_m1) >= 21:
                                closes = [Decimal(str(bar[4])) for bar in closed_m1[-21:]]
                                log_rets = [
                                    closes[i] / closes[i - 1] - Decimal("1")
                                    for i in range(1, len(closes))
                                    if closes[i - 1] > Decimal("0")
                                ]
                                if log_rets:
                                    n = len(log_rets)
                                    mean = sum(log_rets, Decimal("0")) / Decimal(str(n))
                                    variance = sum(
                                        ((r - mean) ** 2 for r in log_rets), Decimal("0")
                                    ) / Decimal(str(n))
                                    # Annualize: sqrt(1440 bars/day) * sqrt(variance) * 100 (%)
                                    std_per_bar = variance.sqrt()
                                    annualized_vol = (
                                        std_per_bar * Decimal("37.947") * Decimal("100")
                                    ).quantize(Decimal("0.01"))
                                    self._realized_vols[symbol] = annualized_vol

                            # 1. Mark-to-Market Valuation & Drawdown Watchdog
                            self.mtm_engine.update_mark_price(symbol, latest_close)
                            account = self.store.accounts.get("ACC-VANTAGE")
                            if account:
                                report = self.mtm_engine.mark_positions(
                                    self.store.positions,
                                    account,
                                    self.fortress_config.max_drawdown_pct,
                                )
                                self.persistence.update_positions_mtm(self.store.positions)

                                # Live telemetry: risk pulse snapshot (ADR-12)
                                risk_snap = self.store.get_risk_overview()
                                open_lots = sum(
                                    (pos.quantity for pos in self.store.positions.values()),
                                    Decimal("0.00"),
                                )
                                flt_pnl = sum(
                                    (pos.unrealized_pnl for pos in self.store.positions.values()),
                                    Decimal("0.00"),
                                )
                                await broadcaster.broadcast(
                                    {
                                        "type": "risk_pulse",
                                        "timestamp": datetime.now(UTC).isoformat(),
                                        "balance": str(account.balance),
                                        "equity": str(account.equity),
                                        "drawdown_pct": str(risk_snap.current_drawdown_pct),
                                        "open_lots_total": str(open_lots),
                                        "floating_pnl_total": str(flt_pnl),
                                    }
                                )
                                logger.info(
                                    "Watchdog: sym=%s eq=%s peak=%s dd=%.4f breached=%s",
                                    symbol,
                                    report.equity,
                                    report.peak_equity,
                                    float(report.drawdown_pct),
                                    report.is_drawdown_breached,
                                )

                                if report.is_drawdown_breached and not self.store.emergency_killed:
                                    self.store.emergency_killed = True
                                    self.kill_switch.trigger_escalation(
                                        target_state=KillSwitchState.EMERGENCY_STOP,
                                        triggered_by="FORTRESS_WATCHDOG",
                                        reason=(
                                            f"Drawdown breach "
                                            f"({report.drawdown_pct * 100:.2f}% >= 10.0%)"
                                        ),
                                    )
                                    self.audit_logger.log(
                                        telegram_user_id=founder_tg_id,
                                        role="SYSTEM",
                                        action="EMERGENCY_KILL",
                                        target="system",
                                        result="BREACH",
                                        error_details=(
                                            f"Drawdown {report.drawdown_pct * 100:.2f}% "
                                            f"breached 10.0%"
                                        ),
                                    )
                                    dd_str = f"{report.drawdown_pct * 100:.2f}%"
                                    breach_msg = (
                                        "🚨 <b>FORTRESS EMERGENCY STOP TRIGGERED</b>\n\n"
                                        "Reason: Max drawdown limit breached!\n"
                                        f"Current Drawdown: <b>{dd_str}</b> (Limit: 10.0%)\n"
                                        f"Peak Equity: ${report.peak_equity:,.2f}\n"
                                        f"Current Equity: ${report.equity:,.2f}\n\n"
                                        "All new orders are BLOCKED. Operator review required."
                                    )
                                    await self.admin_transport.send_message(
                                        chat_id=founder_tg_id,
                                        text=breach_msg,
                                    )
                                    get_discord_transport().post_risk_alert(
                                        title="FORTRESS EMERGENCY STOP TRIGGERED",
                                        message=(
                                            f"Drawdown breach ({dd_str} >= 10.0%). "
                                            "All new orders BLOCKED."
                                        ),
                                        level="CRITICAL",
                                        fields={
                                            "Current Equity": f"${report.equity:,.2f}",
                                            "Peak Equity": f"${report.peak_equity:,.2f}",
                                            "Drawdown": dd_str,
                                        },
                                    )
                                    logger.critical(
                                        "Fortress max drawdown breached! Kill switch activated."
                                    )
                                    break

                            # 2. Strategy Setup Evaluation
                            is_crypto = symbol in (
                                "BTCUSD",
                                "BTCUSDT",
                                "ETHUSD",
                                "ETHUSDT",
                                "SOLUSD",
                                "SOLUSDT",
                            )
                            eval_max_notional = Decimal("0.25") if is_crypto else Decimal("5.0")
                            setups = [
                                setup
                                for minutes, candles in bars.items()
                                if (symbol, minutes) in self.evaluators
                                for setup in self.evaluators[symbol, minutes].evaluate(
                                    candles,
                                    account_balance=account_balance,
                                    risk_pct=Decimal("1.0"),
                                    max_notional_pct=eval_max_notional,
                                )
                            ]

                            # Evaluate dynamic declarative StrategySpecs (Phase 6 Priority #1)
                            spec_evaluator = getattr(self, "spec_evaluator", None)
                            if spec_evaluator is not None:
                                spec_setups = spec_evaluator.evaluate(
                                    symbol=symbol,
                                    bars=bars,
                                    account_balance=account_balance,
                                    risk_pct=Decimal("1.0"),
                                    max_notional_pct=eval_max_notional,
                                )
                                if spec_setups:
                                    logger.info(
                                        "DynamicSpecEvaluator found %d setups for %s: %s",
                                        len(spec_setups),
                                        symbol,
                                        [s.strategy_name for s in spec_setups],
                                    )
                                    setups.extend(spec_setups)
                            if not setups:
                                logger.info(
                                    "%s bar @ $%s: No setup validated. Silence.",
                                    symbol,
                                    latest_close,
                                )

                            submitted_in_cycle: set[str] = set()
                            for setup in setups:
                                broker_sym = (
                                    setup.symbol.removesuffix("T")
                                    if setup.symbol.endswith("USDT")
                                    else setup.symbol
                                )
                                # 1. Prevent duplicate entries for same symbol in evaluation cycle
                                if broker_sym in submitted_in_cycle:
                                    logger.info(
                                        "Duplicate setup in cycle for %s (%s). Skipping.",
                                        setup.symbol,
                                        setup.strategy_name,
                                    )
                                    continue

                                # 2. Enforce strictly one active position per symbol
                                open_symbols = {
                                    p.symbol.upper().removesuffix("T")
                                    for p in self.store.positions.values()
                                }
                                if broker_sym in open_symbols or setup.symbol in open_symbols:
                                    logger.info(
                                        "Position already active for %s. Skipping duplicate entry.",
                                        setup.symbol,
                                    )
                                    continue

                                # Pre-trade High-Impact News Blackout Guard
                                is_blocked, event = self.news_guard.is_blackout(
                                    setup.symbol, datetime.now(UTC)
                                )
                                if is_blocked and event is not None:
                                    logger.warning(
                                        "Setup #%s for %s suppressed by News Guard: [%s] %s",
                                        setup.strategy_name,
                                        setup.symbol,
                                        event.currency,
                                        event.name,
                                    )
                                    continue

                                req_id = f"REQ-{uuid4().hex[:12]}"

                                # Phase 8 M1: Dynamic lot sizing via Risk Parity Engine.
                                # Base risk 2.0%; scale by parity weight + volatility scalar
                                # so high-vol symbols (BTC/ETH/SOL) get less notional risk
                                # and low-vol symbols (Forex) get proportionally more.
                                BASE_RISK_PCT = Decimal("2.0")
                                rp_risk_pct = BASE_RISK_PCT
                                if self._realized_vols:
                                    alloc = self.risk_parity.allocate_hierarchical_risk_parity(
                                        volatilities=self._realized_vols,
                                        account_balance=account_balance,
                                    )
                                    sym_weight = alloc.weights.get(setup.symbol, Decimal("0"))
                                    if sym_weight > Decimal("0"):
                                        # Scale base risk by (weight * vol_scale * n_symbols)
                                        n_syms = Decimal(str(len(self._realized_vols)))
                                        rp_scale = sym_weight * alloc.volatility_scale * n_syms
                                        rp_risk_pct = (BASE_RISK_PCT * rp_scale).quantize(
                                            Decimal("0.01")
                                        )
                                        # Clamp: [0.25%, 3.0%]
                                        rp_risk_pct = max(
                                            Decimal("0.25"), min(Decimal("3.0"), rp_risk_pct)
                                        )

                                    # Phase 8 M3: Sentiment sizing multiplier [0.50x - 1.25x]
                                    sent_mult = self.sentiment_engine.get_position_multiplier(
                                        setup.symbol, setup.side
                                    )
                                    if sent_mult != Decimal("1.0"):
                                        rp_risk_pct = (rp_risk_pct * sent_mult).quantize(
                                            Decimal("0.01")
                                        )
                                        rp_risk_pct = max(
                                            Decimal("0.25"), min(Decimal("3.0"), rp_risk_pct)
                                        )
                                        logger.info(
                                            "Sentiment adjusted risk for %s %s: "
                                            "mult=%.2fx → risk_pct=%.2f%%",
                                            setup.symbol,
                                            setup.side,
                                            float(sent_mult),
                                            float(rp_risk_pct),
                                        )

                                    # Phase 8 M4: Strategy Factor Multiplier [0.5x - 1.5x]
                                    if self.strategy_tracker:
                                        strat_key = getattr(
                                            setup,
                                            "strategy_key",
                                            getattr(setup, "strategy_name", ""),
                                        )
                                        strat_snap = self.strategy_tracker.get_snapshot(strat_key)
                                        if strat_snap:
                                            strat_mult = Decimal("1.0")
                                            if (
                                                strat_snap.completed_trades >= 1
                                                and strat_snap.total_realized_pnl > Decimal("0")
                                                and strat_snap.win_rate_pct >= 50.0
                                            ):
                                                strat_mult = (
                                                    Decimal("1.35")
                                                    if strat_snap.win_rate_pct >= 60.0
                                                    else Decimal("1.15")
                                                )
                                            elif (
                                                strat_snap.drift_status == "decaying"
                                                or strat_snap.max_drawdown_pct >= 2.0
                                            ):
                                                strat_mult = Decimal("0.50")

                                            if strat_mult != Decimal("1.0"):
                                                rp_risk_pct = (rp_risk_pct * strat_mult).quantize(
                                                    Decimal("0.01")
                                                )
                                                rp_risk_pct = max(
                                                    Decimal("0.25"),
                                                    min(Decimal("3.0"), rp_risk_pct),
                                                )
                                                logger.info(
                                                    "Strategy factor adjusted risk for %s (%s): "
                                                    "mult=%.2fx (win=%.1f%% pnl=$%s) → risk=%.2f%%",
                                                    strat_key,
                                                    setup.symbol,
                                                    float(strat_mult),
                                                    float(strat_snap.win_rate_pct),
                                                    strat_snap.total_realized_pnl,
                                                    float(rp_risk_pct),
                                                )

                                    logger.info(
                                        "Risk parity sizing %s: weight=%.4f vol_scale=%.2f "
                                        "realized_vol=%.2f%% → risk_pct=%.2f%%",
                                        setup.symbol,
                                        float(sym_weight),
                                        float(alloc.volatility_scale),
                                        float(self._realized_vols.get(setup.symbol, Decimal("0"))),
                                        float(rp_risk_pct),
                                    )
                                is_crypto = setup.symbol in (
                                    "BTCUSD",
                                    "BTCUSDT",
                                    "ETHUSD",
                                    "ETHUSDT",
                                    "SOLUSD",
                                    "SOLUSDT",
                                )
                                max_notional_pct = Decimal("0.25") if is_crypto else Decimal("5.0")
                                sizing = calculate_risk_position_size(
                                    symbol=broker_sym,
                                    account_balance=account_balance,
                                    entry_price=setup.entry_price,
                                    stop_loss=setup.stop_loss,
                                    risk_pct=rp_risk_pct,
                                    max_notional_pct=max_notional_pct,
                                )
                                if sizing.quantity <= 0:
                                    continue
                                logger.info(
                                    "Dynamic sizing %s: qty=%s risk=$%.2f (%.1f%%) notional=$%.2f",
                                    setup.symbol,
                                    sizing.quantity,
                                    float(sizing.risk_amount_usd),
                                    float(sizing.risk_pct),
                                    float(sizing.notional_usd),
                                )

                                # 3. Live Price / Stale Setup Guard & SL/TP Re-anchoring
                                current_market_price = setup.entry_price
                                if self.adapter and hasattr(self.adapter, "fetch_candles"):
                                    try:
                                        recent_bars = await self.adapter.fetch_candles(
                                            broker_sym, count=1
                                        )
                                        if recent_bars:
                                            current_market_price = Decimal(str(recent_bars[-1][4]))
                                    except Exception:
                                        pass

                                sl_dist = abs(setup.entry_price - setup.stop_loss)
                                tp_dist = abs(setup.take_profit - setup.entry_price)
                                price_step = get_symbol_price_step(broker_sym, setup.entry_price)

                                if setup.side in ("LONG", "BUY"):
                                    if current_market_price >= setup.take_profit:
                                        logger.warning(
                                            "Market price $%s at/above TP $%s for %s LONG. Skip.",
                                            current_market_price,
                                            setup.take_profit,
                                            broker_sym,
                                        )
                                        continue
                                    if current_market_price <= setup.stop_loss:
                                        logger.warning(
                                            "Market price $%s at/below SL $%s for %s LONG. Skip.",
                                            current_market_price,
                                            setup.stop_loss,
                                            broker_sym,
                                        )
                                        continue
                                    anchored_sl = (current_market_price - sl_dist).quantize(
                                        price_step
                                    )
                                    anchored_tp = (current_market_price + tp_dist).quantize(
                                        price_step
                                    )
                                else:
                                    if current_market_price <= setup.take_profit:
                                        logger.warning(
                                            "Market price $%s at/below TP $%s for %s SHORT. Skip.",
                                            current_market_price,
                                            setup.take_profit,
                                            broker_sym,
                                        )
                                        continue
                                    if current_market_price >= setup.stop_loss:
                                        logger.warning(
                                            "Market price $%s at/above SL $%s for %s SHORT. Skip.",
                                            current_market_price,
                                            setup.stop_loss,
                                            broker_sym,
                                        )
                                        continue
                                    anchored_sl = (current_market_price + sl_dist).quantize(
                                        price_step
                                    )
                                    anchored_tp = (current_market_price - tp_dist).quantize(
                                        price_step
                                    )

                                # 4. HAL-X THX-02 Microsecond Pre-Trade Sentinel Filter
                                upcoming_evs = self.news_guard.get_upcoming_events(hours=12)
                                macro_text = (
                                    f"{len(upcoming_evs)} high-impact event(s) in next 12h: "
                                    + ", ".join(
                                        f"[{e.currency}] {e.name} ({e.event_time.strftime('%H:%M')} UTC)"
                                        for e in upcoming_evs[:2]
                                    )
                                    if upcoming_evs
                                    else "Clear calendar. No high-impact events in next 12h."
                                )
                                baseline_spread = {
                                    "EURUSD": 0.8,
                                    "GBPUSD": 1.1,
                                    "USDJPY": 0.9,
                                    "XAUUSD": 1.5,
                                    "BTCUSD": 2.5,
                                    "BTCUSDT": 2.5,
                                    "ETHUSD": 1.5,
                                    "ETHUSDT": 1.5,
                                    "SOLUSD": 2.0,
                                    "SOLUSDT": 2.0,
                                }.get(broker_sym, 1.0)

                                sentinel_dec = await self.sentinel.evaluate_pre_trade_sentinel(
                                    symbol=broker_sym,
                                    side=str(setup.side),
                                    entry_price=float(current_market_price),
                                    stop_loss=float(anchored_sl),
                                    take_profit=float(anchored_tp),
                                    spread_pips=baseline_spread,
                                    normal_spread_pips=baseline_spread,
                                    macro_summary=macro_text,
                                    strategy_name=setup.strategy_name,
                                    recent_market_context=f"Trigger Reason: {setup.reason}. Realized Vol: {self._realized_vols.get(setup.symbol, Decimal('0'))}%",
                                )

                                if not sentinel_dec.passed or sentinel_dec.verdict == "veto_toxic_condition":
                                    logger.warning(
                                        "🛡️ HAL-X Sentinel VETO: %s %s blocked (Safety: %.1f%%, Risk: %s [%.2f/4.0], Latency: %.1fms). Thought: %s",
                                        broker_sym,
                                        setup.side,
                                        sentinel_dec.execution_safety * 100.0,
                                        sentinel_dec.adverse_risk_label.upper(),
                                        sentinel_dec.adverse_risk_score,
                                        sentinel_dec.latency_ms,
                                        sentinel_dec.thought,
                                    )
                                    veto_msg = (
                                        f"🛡️ <b>HAL-X PRE-TRADE SENTINEL VETO</b>\n\n"
                                        f"• <b>Symbol</b>: <code>{broker_sym}</code> (<b>{setup.side}</b>)\n"
                                        f"• <b>Strategy</b>: <code>{setup.strategy_name}</code>\n"
                                        f"• <b>Verdict</b>: 🛑 <b>BLOCKED (Toxic Conditions Gated)</b>\n"
                                        f"• <b>Safety Score</b>: <code>{sentinel_dec.execution_safety * 100.0:.1f}%</code>\n"
                                        f"• <b>Adverse Risk</b>: <b>{sentinel_dec.adverse_risk_label.upper()}</b> ({sentinel_dec.adverse_risk_score:.2f}/4.0)\n"
                                        f"• <b>Latency</b>: <code>{sentinel_dec.latency_ms:.1f}ms</code>\n"
                                        f"• <b>Reasoning</b>: <i>{html.escape(sentinel_dec.thought or 'Macro or liquidity risk exceeds institutional parameters.')}</i>"
                                    )
                                    targets = set()
                                    if self.alerts_channel_id:
                                        targets.add(self.alerts_channel_id)
                                    if founder_tg_id:
                                        targets.add(founder_tg_id)
                                    for t in targets:
                                        try:
                                            await self.admin_transport.send_message(chat_id=t, text=veto_msg)
                                        except Exception:
                                            pass
                                    continue

                                if sentinel_dec.verdict == "caution_reduce_size" and sentinel_dec.size_multiplier < 1.0:
                                    caut_mult = Decimal(str(sentinel_dec.size_multiplier))
                                    rp_risk_pct = (rp_risk_pct * caut_mult).quantize(Decimal("0.01"))
                                    sizing = calculate_risk_position_size(
                                        symbol=broker_sym,
                                        account_balance=account_balance,
                                        entry_price=current_market_price,
                                        stop_loss=anchored_sl,
                                        risk_pct=rp_risk_pct,
                                        max_notional_pct=max_notional_pct,
                                    )
                                    logger.info(
                                        "🛡️ HAL-X Sentinel Caution: Sizing scaled by %.1fx to qty=%s (Safety: %.1f%%)",
                                        float(caut_mult),
                                        sizing.quantity,
                                        sentinel_dec.execution_safety * 100.0,
                                    )

                                current_exposure = sum(
                                    (
                                        p.quantity * p.mark_price
                                        for p in self.store.positions.values()
                                    ),
                                    Decimal("0.00"),
                                )

                                sentinel_tag = f"[HAL-X: {sentinel_dec.verdict.upper()} {sentinel_dec.execution_safety*100:.0f}% {sentinel_dec.latency_ms:.0f}ms]"
                                decision_text = f"{setup.reason} | {sentinel_tag}"

                                req = TradeRequestRecord(
                                    request_id=req_id,
                                    requester_user_id=uuid4(),
                                    requester_name=setup.strategy_name,
                                    trader="Quantara Algo Engine",
                                    account="ACC-VANTAGE",
                                    environment=self.router.environment,
                                    venue="Vantage Markets",
                                    symbol=setup.symbol,
                                    side=setup.side,
                                    order_type="MARKET",
                                    quantity=sizing.quantity,
                                    requested_price=current_market_price,
                                    stop_loss=anchored_sl,
                                    take_profit=anchored_tp,
                                    estimated_notional=sizing.notional_usd,
                                    estimated_risk_pct=sizing.risk_pct,
                                    current_exposure=current_exposure + sizing.notional_usd,
                                    risk_check_result="PASSED",
                                    status="PENDING",
                                    admin_approval="PENDING",
                                    risk_manager_approval="APPROVED",
                                    requested_at=datetime.now(UTC),
                                    expires_at=datetime.now(UTC) + timedelta(minutes=10),
                                    decision_reason=decision_text,
                                )
                                self.store.add_trade_request(req)
                                submitted_in_cycle.add(broker_sym)

                                if self.store.auto_accept_mode:
                                    # Share the same fail-closed path as human approval.
                                    response = await self.router.handle_message(
                                        founder_tg_id, f"/approve {req_id}"
                                    )
                                    acc = self.store.accounts.get("ACC-VANTAGE")
                                    bal = acc.balance if acc else None

                                    # Drain execution events from router to avoid double-posting
                                    if hasattr(self.router, "pop_execution_events"):
                                        _ = self.router.pop_execution_events()

                                    targets = set()
                                    if self.alerts_channel_id:
                                        targets.add(self.alerts_channel_id)
                                    if founder_tg_id:
                                        targets.add(founder_tg_id)

                                    if req.status in ("FILLED", "OPEN"):
                                        auto_msg = AtlasViewFormatter.trade_executed_view(
                                            req, balance=bal, is_auto=True
                                        )
                                    else:
                                        auto_msg = (
                                            f"⚠️ <b>AUTO-PILOT ORDER NOT FILLED</b>\n\n"
                                            f"• <b>Strategy</b>: {setup.strategy_name}\n"
                                            f"• <b>Symbol</b>: {setup.symbol} ({setup.side})\n"
                                            f"• <b>Status</b>: {req.status}\n"
                                            f"• <b>Result</b>: {response.text}"
                                        )

                                    for target in targets:
                                        try:
                                            await self.admin_transport.send_message(
                                                chat_id=target,
                                                text=auto_msg,
                                            )
                                        except Exception as send_err:
                                            logger.error(
                                                "Failed to send trade execution alert to %s: %s",
                                                target,
                                                send_err,
                                            )
                                    logger.info(
                                        "Auto-accepted setup #%s (status=%s): %s",
                                        req_id,
                                        req.status,
                                        response.text,
                                    )
                                    side_val = (
                                        setup.side.value
                                        if hasattr(setup.side, "value")
                                        else str(setup.side)
                                    )
                                    get_discord_transport().post_trade_fill(
                                        symbol=setup.symbol,
                                        side=side_val,
                                        qty=setup.quantity,
                                        price=setup.entry_price,
                                        sl=setup.stop_loss,
                                        tp=setup.take_profit,
                                        strategy=setup.strategy_name,
                                        is_live=True,
                                        order_ticket=req_id,
                                    )
                                else:
                                    # Broadcast verified trade alert for manual HITL review
                                    text_out, markup = AtlasViewFormatter.order_detail_view(
                                        req, eligible_approver=True
                                    )
                                    reason_escaped = html.escape(setup.reason)
                                    alert_msg = (
                                        f"🎯 <b>VALIDATED SETUP DETECTED</b>\n"
                                        f"<i>Setup Rationale: {reason_escaped}</i>\n\n"
                                        f"{text_out}"
                                    )
                                    await self.admin_transport.send_message(
                                        chat_id=founder_tg_id,
                                        text=alert_msg,
                                        reply_markup=markup,
                                    )
                                    logger.info(
                                        "Emitted validated setup #%s (%s %s @ $%s)",
                                        req_id,
                                        setup.strategy_name,
                                        setup.side,
                                        setup.entry_price,
                                    )

                    # Poll on completed candle boundaries (every 25 seconds)
                    await asyncio.sleep(25)
                except asyncio.CancelledError:
                    break
                except Exception as err:
                    logger.error("Error in strategy evaluation feed: %s", err)
                    await asyncio.sleep(15)

    async def run_position_monitor(self) -> None:
        """Periodic background monitor for open MT5 positions, exit alerts, and protection."""
        founder_tg_id = self.vault.authorized_founder_tg_id.get_secret_value()
        alerts_target = getattr(self, "alerts_channel_id", None) or founder_tg_id
        while self.running:
            try:
                # 1. Sync live broker state
                await self.router.sync_broker_state()

                # 2. Check for closed position exit events
                exits = self.router.pop_exit_events()
                acc = self.store.accounts.get("ACC-VANTAGE")
                bal = acc.balance if acc else None
                for ev in exits:
                    # Live telemetry: broadcast closed position to blotter
                    await broadcaster.broadcast(
                        {
                            "type": "position_update",
                            "timestamp": datetime.now(UTC).isoformat(),
                            "event": "CLOSED",
                            "position": {
                                "ticket": ev.ticket,
                                "symbol": ev.symbol,
                                "side": ev.side,
                                "unrealized_pnl": "0.00",
                                "realized_pnl": str(ev.net_pnl),
                            },
                        }
                    )
                    card_text = AtlasViewFormatter.position_closed_view(ev, balance=bal)
                    await self.admin_transport.send_message(
                        chat_id=alerts_target,
                        text=card_text,
                    )
                    # Record trade in strategy performance & soak tracker (ADR-27)
                    tracker = getattr(self, "strategy_tracker", None)
                    if tracker is not None:
                        matched_strat = self._lookup_strategy_for_exit(ev)
                        tracker.record_closed_trade(
                            strategy_key=matched_strat,
                            symbol=ev.symbol,
                            realized_pnl=ev.net_pnl,
                            entry_price=ev.entry_price,
                            exit_price=ev.exit_price,
                            volume=ev.quantity,
                            closed_at=ev.closed_at,
                        )
                    else:
                        matched_strat = "manual"
                    get_discord_transport().post_trade_fill(
                        symbol=ev.symbol,
                        side=f"EXIT {ev.side}",
                        qty=ev.quantity,
                        price=ev.exit_price,
                        pnl=ev.net_pnl,
                        strategy=matched_strat,
                        is_live=True,
                        order_ticket=ev.ticket,
                    )
                    logger.info(
                        "Notified position exit #%s (%s %s) Net PnL: %s to %s",
                        ev.ticket,
                        ev.symbol,
                        ev.side,
                        ev.net_pnl,
                        alerts_target,
                    )

                # 2b. Check for manual/operator trade execution events
                executions = (
                    self.router.pop_execution_events()
                    if hasattr(self.router, "pop_execution_events")
                    else []
                )
                for exec_req in executions:
                    # Live telemetry: broadcast new position to blotter
                    open_px = getattr(
                        exec_req,
                        "requested_price",
                        getattr(exec_req, "price", Decimal("0.00")),
                    )
                    await broadcaster.broadcast(
                        {
                            "type": "position_update",
                            "timestamp": datetime.now(UTC).isoformat(),
                            "event": "OPENED",
                            "position": {
                                "ticket": exec_req.execution_id or exec_req.request_id,
                                "symbol": exec_req.symbol,
                                "side": exec_req.side,
                                "lots": str(exec_req.quantity),
                                "open_price": str(open_px),
                            },
                        }
                    )
                    card_text = AtlasViewFormatter.trade_executed_view(
                        exec_req, balance=bal, is_auto=False
                    )
                    targets = set()
                    if self.alerts_channel_id:
                        targets.add(self.alerts_channel_id)
                    if founder_tg_id:
                        targets.add(founder_tg_id)
                    for target in targets:
                        try:
                            await self.admin_transport.send_message(
                                chat_id=target,
                                text=card_text,
                            )
                        except Exception as send_err:
                            logger.error(
                                "Failed to send execution alert to %s: %s",
                                target,
                                send_err,
                            )
                    logger.info(
                        "Notified trade execution #%s (%s %s) to %s",
                        exec_req.execution_id or exec_req.request_id,
                        exec_req.symbol,
                        exec_req.side,
                        targets,
                    )

                # 3. Breakeven & trailing stop evaluation (Task 2)
                if self.adapter and hasattr(self.adapter, "manage_stops"):
                    stop_updates = await self.adapter.manage_stops()
                    for update in stop_updates:
                        if "result" in update and "stop_loss" in update:
                            ticket = update["ticket"]
                            new_sl = update["stop_loss"]
                            # Live telemetry: broadcast stop modification to blotter
                            await broadcaster.broadcast(
                                {
                                    "type": "position_update",
                                    "timestamp": datetime.now(UTC).isoformat(),
                                    "event": "MODIFIED",
                                    "position": {
                                        "ticket": ticket,
                                        "sl": str(new_sl),
                                        "be_ratchet_active": True,
                                    },
                                }
                            )
                            prot_msg = (
                                f"🛡️ <b>PROTECTION UPDATED (MT5 #{ticket})</b>\n\n"
                                f"• Stop Loss adjusted to: <b>${new_sl:,.5f}</b>\n"
                                f"• Capital secured against downside drift."
                            )
                            await self.admin_transport.send_message(
                                chat_id=alerts_target,
                                text=prot_msg,
                            )
                            logger.info(
                                "Updated MT5 stop for #%s to %s (sent to %s)",
                                ticket,
                                new_sl,
                                alerts_target,
                            )

                # 4. Periodically export soak telemetry for @quantara2_bot
                tracker = getattr(self, "strategy_tracker", None)
                if tracker is not None:
                    tracker.export_soak_metrics()
            except asyncio.CancelledError:
                break
            except Exception as err:
                logger.warning("Error in position & protection monitor: %s", err)

            await asyncio.sleep(5)

    def _lookup_strategy_for_exit(self, ev: Any) -> str:
        """Resolve strategy identity from trade request registry or enrolled universe."""
        ticket_str = str(getattr(ev, "ticket", ""))
        for req in self.store.trade_requests.values():
            if req.execution_id and ticket_str in req.execution_id:
                return req.requester_name

        norm_sym = ev.symbol.upper().replace("/", "").replace("-", "")
        if norm_sym.endswith("USDT"):
            norm_sym = norm_sym[:-1]

        tracker = getattr(self, "strategy_tracker", None)
        if tracker and tracker.metrics:
            for k, snap in tracker.metrics.items():
                if snap.status == "ACTIVE" and norm_sym.lower() in k.lower():
                    return str(k)

        return f"discretionary_{norm_sym.lower()}"

    async def run_web_server(self) -> None:
        """Run the FastAPI web dashboard server with WebSocket telemetry."""
        import os

        import uvicorn

        port = int(os.environ.get("QUANTARA_WEB_PORT", "8000"))
        host = os.environ.get("QUANTARA_WEB_HOST", "0.0.0.0")
        config = uvicorn.Config(
            self.web_app,
            host=host,
            port=port,
            log_level="warning",
            loop="none",
        )
        server = uvicorn.Server(config)
        logger.info("Serving Quantara Web Dashboard on http://%s:%d", host, port)
        try:
            await server.serve()
        except asyncio.CancelledError:
            server.should_exit = True
            await server.shutdown()

    async def run(self) -> None:
        """Run the main daemon loop with AtlasBot and background strategy evaluator."""
        logger.info("Starting Quantara Live Daemon with Atlas & Strategy Evaluator...")

        loop = asyncio.get_running_loop()

        def handle_sigterm(sig: Any, frame: Any) -> None:
            logger.info("Received termination signal. Shutting down...")
            self.bot.stop()
            self.running = False

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, lambda: handle_sigterm(None, None))
            except NotImplementedError:
                signal.signal(sig, handle_sigterm)

        tasks = [
            self.bot.start(),
            self.run_strategy_feed(),
            self.run_position_monitor(),
            self.news_fetcher.run(),
            self.sentiment_engine.run(),
        ]
        import os

        if os.environ.get("QUANTARA_ENABLE_WEB_DASHBOARD", "false").lower() in (
            "true",
            "1",
            "yes",
        ):
            tasks.append(self.run_web_server())

        try:
            await asyncio.gather(*tasks)
        finally:
            self.sentiment_engine.stop()
            self.news_fetcher.stop()
            await self.admin_transport.close()
            if self.adapter and hasattr(self.adapter.transport, "close"):
                await self.adapter.transport.close()
            logger.info("Quantara Live Daemon shutdown complete.")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Quantara Live Trading Daemon")
    parser.add_argument(
        "--broker",
        choices=["simulated", "mt5"],
        default="mt5",
        help="Broker adapter (simulated or mt5)",
    )
    args = parser.parse_args()
    daemon = QuantaraDaemon(broker=args.broker)
    asyncio.run(daemon.run())
