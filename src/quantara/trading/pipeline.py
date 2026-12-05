"""End-to-end paper trading pipeline orchestrator (Phase 6 M7 / ADR-16..26)."""

from __future__ import annotations

import contextlib
import hashlib
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from quantara.cerberus.adapters.protocol import (
    BrokerAdapter,
    BrokerOrderState,
)
from quantara.cerberus.gateway import CerberusGateway
from quantara.cerberus.types import CerberusOrderRecord, OrderExecutionState
from quantara.chronos.features import RealtimeFeatureEngine
from quantara.chronos.types import MarketState, NormalizedL1Quote
from quantara.fortress.engine import FortressRiskEngine
from quantara.fortress.types import (
    AccountRiskSnapshot,
    ApprovedOrderIntent,
    FortressPolicyConfig,
    OrderIntent,
    OrderSide,
    OrderType,
    RiskDecisionVerdict,
    TimeInForce,
)
from quantara.market_data import NormalizedCandle, Timeframe, _as_decimal
from quantara.market_data.currency import compute_instrument_execution_cost
from quantara.strategies.spec import StrategySpec
from quantara.trading.accountability import (
    TradeDecisionRecord,
    build_trade_decision_payload,
    normalize_exit_reason_code,
)
from quantara.trading.currency import CurrencyConverter, get_instrument_spec
from quantara.trading.drift import (
    BacktestExpectation,
    DriftEvaluationReport,
    ExecutionDriftEngine,
    ObservedPaperMetrics,
)
from quantara.trading.enrollment import PaperEnrollmentGate
from quantara.trading.journal import SQLAlchemyExecutionJournal
from quantara.trading.telemetry import PaperTelemetryMonitor, PipelineTelemetrySnapshot
from quantara.trading.types import CausalExecutionRecord, PipelineStepReport

if TYPE_CHECKING:
    from quantara.control.gateway import TelegramControlGateway


logger = logging.getLogger(__name__)


@dataclass
class TradeSignal:
    side: OrderSide
    quantity: Decimal
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None
    risk_reward_ratio: Decimal | None = None
    ai_summary: str | None = None


StrategySignalFn = Callable[[list[NormalizedCandle]], TradeSignal | None]

__all__ = ["PipelineStepReport", "PaperTradingPipeline", "StrategySignalFn"]


class PaperTradingPipeline:
    """Unified live forward paper execution pipeline.

    Wires together CHRONOS market data, RealtimeFeatureEngine, Strategy evaluation,
    FORTRESS pre-trade risk firewall, CERBERUS execution gateway, Broker adapter,
    active reconciliation, and causal journaling.
    """

    def __init__(
        self,
        account_id: UUID,
        strategy_id: str,
        instrument_id: UUID,
        symbol: str,
        adapter: BrokerAdapter,
        journal: SQLAlchemyExecutionJournal | None = None,
        enrollment_gate: PaperEnrollmentGate | None = None,
        policy_config: FortressPolicyConfig | None = None,
        strategy_spec: StrategySpec | None = None,
        strategy_signal_fn: StrategySignalFn | None = None,
        initial_cash: Decimal = Decimal("100000.00"),
        timeframe: Timeframe = Timeframe.M1,
        drift_engine: ExecutionDriftEngine | None = None,
        backtest_expectations: BacktestExpectation | None = None,
        telegram_gateway: TelegramControlGateway | None = None,
        news_guard: Any | None = None,
        data_mode: str = "LIVE_FEED",
        order_ttl_seconds: int = 300,
    ) -> None:
        self.account_id = account_id
        self.strategy_id = strategy_id
        self.instrument_id = instrument_id
        self.symbol = symbol
        self.adapter = adapter
        self.journal = journal
        self.enrollment_gate = enrollment_gate
        self.policy_config = policy_config or FortressPolicyConfig()
        self.strategy_spec = strategy_spec
        self.strategy_signal_fn = strategy_signal_fn
        self.timeframe = timeframe
        self.drift_engine = drift_engine or ExecutionDriftEngine()
        self.backtest_expectations = backtest_expectations
        self.telegram_gateway = telegram_gateway
        self.news_guard = news_guard
        self.order_ttl_seconds = order_ttl_seconds
        if data_mode not in ("LIVE_FEED", "HISTORICAL_REPLAY", "UNKNOWN"):
            raise ValueError(f"Invalid data_mode: {data_mode}")
        self.data_mode = data_mode

        self.initial_cash = _as_decimal(initial_cash, field_name="initial_cash")
        self.current_cash = self.initial_cash
        self.current_position_qty = Decimal("0")
        self.current_entry_price = Decimal("0")
        self.current_entry_fee = Decimal("0")
        self.current_stop_loss: Decimal | None = None
        self.current_take_profit: Decimal | None = None

        # Process restart recovery: restore active account cash and open position from PostgreSQL if available
        if self.journal is not None:
            try:
                acct = self.journal.get_paper_account(self.account_id)
                if acct is not None:
                    self.current_cash = acct.cash_balance
                pos = self.journal.get_paper_position(self.account_id, self.symbol)
                if pos and pos.get("quantity") != Decimal("0"):
                    self.current_position_qty = pos["quantity"]
                    self.current_entry_price = pos["entry_price"]
            except Exception:
                pass

        # Core engines
        self.feature_engine = RealtimeFeatureEngine()
        self.risk_engine = FortressRiskEngine(self.policy_config)
        self.gateway = CerberusGateway()
        self.telemetry = PaperTelemetryMonitor()

        # Step tracking
        self.step_history: list[PipelineStepReport] = []
        self._candles: list[NormalizedCandle] = []
        self._quotes: list[NormalizedL1Quote] = []

    def _get_quotes_map(self, current_price: Decimal | None = None) -> dict[str, Decimal]:
        """Aggregate available mid quotes from adapter and current step."""
        q_map: dict[str, Decimal] = {}
        if self.adapter and hasattr(self.adapter, "_quotes"):
            for sym, q in self.adapter._quotes.items():
                q_map[sym] = q.mid_price
        if current_price is not None:
            q_map[self.symbol] = current_price
        return q_map

    def _assign_brackets(
        self,
        side: OrderSide,
        fill_price: Decimal,
        stop_loss: Decimal | None,
        take_profit: Decimal | None,
    ) -> None:
        """Assign SL/TP brackets, clearing invalid directional targets instead of firing backwards exits."""
        self.current_entry_price = fill_price
        if stop_loss is not None and (
            (side == OrderSide.BUY and stop_loss >= fill_price)
            or (side == OrderSide.SELL and stop_loss <= fill_price)
        ):
            logger.warning(
                "Clearing invalid %s stop_loss (%s) on %s @ fill %s",
                side.value,
                stop_loss,
                self.symbol,
                fill_price,
            )
            self.current_stop_loss = None
        else:
            self.current_stop_loss = stop_loss

        if take_profit is not None and (
            (side == OrderSide.BUY and take_profit <= fill_price)
            or (side == OrderSide.SELL and take_profit >= fill_price)
        ):
            logger.warning(
                "Clearing invalid %s take_profit (%s) on %s @ fill %s",
                side.value,
                take_profit,
                self.symbol,
                fill_price,
            )
            self.current_take_profit = None
        else:
            self.current_take_profit = take_profit

    def _consume_entry_fee(self, close_qty: Decimal, total_abs_qty: Decimal) -> Decimal:
        """Allocate and consume proportional entry fee when closing or reducing a position."""
        if total_abs_qty <= Decimal("0") or self.current_entry_fee <= Decimal("0"):
            return Decimal("0")
        ratio = min(Decimal("1"), close_qty / total_abs_qty)
        allocated = self.current_entry_fee * ratio
        self.current_entry_fee = max(Decimal("0"), self.current_entry_fee - allocated)
        return allocated

    def get_account_risk_snapshot(self, current_price: Decimal) -> AccountRiskSnapshot:
        """Construct real-time financial snapshot for FORTRESS evaluation with accurate FX conversion."""
        if self.journal is not None:
            try:
                acct = self.journal.get_paper_account(self.account_id)
                if acct is not None:
                    self.current_cash = acct.cash_balance
            except Exception:
                pass

        spec = get_instrument_spec(self.symbol)
        quotes_map = self._get_quotes_map(current_price)

        if self.current_position_qty != Decimal("0") and self.current_entry_price > Decimal("0"):
            if self.current_position_qty > Decimal("0"):
                unrealized_quote = (current_price - self.current_entry_price) * self.current_position_qty * spec.contract_size
            else:
                unrealized_quote = (self.current_entry_price - current_price) * abs(self.current_position_qty) * spec.contract_size
            unrealized = CurrencyConverter.convert(
                amount=unrealized_quote,
                from_currency=spec.quote_currency,
                to_currency="USD",
                market_quotes=quotes_map,
            )
        else:
            unrealized = Decimal("0.0")

        notional_quote = abs(self.current_position_qty) * current_price * spec.contract_size
        notional_usd = CurrencyConverter.convert(
            amount=notional_quote,
            from_currency=spec.quote_currency,
            to_currency="USD",
            market_quotes=quotes_map,
        ) if notional_quote > Decimal("0") else Decimal("0.0")

        margin_used = notional_usd * spec.margin_rate
        equity = max(self.current_cash + unrealized, Decimal("0.01"))
        available_margin = max(equity - margin_used, Decimal("0.0"))

        return AccountRiskSnapshot(
            equity=equity,
            balance=self.current_cash,
            available_margin=available_margin,
            peak_equity=max(equity, self.initial_cash),
            daily_starting_equity=self.initial_cash,
            gross_exposure=notional_usd,
            net_exposure=self.current_position_qty * current_price,
        )

    async def step_candle(
        self,
        candle: NormalizedCandle,
        quote: NormalizedL1Quote,
    ) -> PipelineStepReport:
        """Execute one complete forward step on closed candle."""
        self._candles.append(candle)
        self._quotes.append(quote)

        broker_tick_time = (
            datetime.fromtimestamp(quote.event_time_ns / 1e9, tz=UTC)
            if getattr(quote, "event_time_ns", 0) > 0
            else datetime.now(UTC)
        )

        # Order TTL Auto-Cancel Pass: Expire stale unfilled/pending paper orders
        if self.journal is not None:
            with contextlib.suppress(Exception):
                self.journal.cancel_stale_orders(
                    account_id=self.account_id,
                    strategy_id=self.strategy_id,
                    max_age_seconds=self.order_ttl_seconds,
                    now=candle.availability_time,
                )

        # 0. Suspension Verification (ADR-27)
        if self.enrollment_gate is not None and not self.enrollment_gate.is_enrolled(
            self.strategy_id, self.account_id
        ):
            market_state = MarketState.create(
                instrument_id=self.instrument_id,
                source="chronos",
                event_timestamp_ns=candle.bar_start_ns,
                received_timestamp_ns=candle.bar_start_ns,
                sequence_number=candle.bar_start_ns,
                best_bid=quote.bid,
                best_ask=quote.ask,
                best_bid_size=quote.bid_size,
                best_ask_size=quote.ask_size,
                last_trade_price=_as_decimal(candle.close, field_name="close"),
                last_trade_size=_as_decimal(candle.volume, field_name="volume")
                if candle.volume is not None
                else None,
            )
            report = PipelineStepReport(
                timestamp=candle.availability_time,
                market_state_id=market_state.market_state_id,
                feature_context_version="fc_v1",
                signal_emitted=False,
                risk_verdict="SUSPENDED",
                order_id=None,
                client_order_id=None,
                broker_state=None,
                fill_price=None,
                fill_quantity=None,
                reconciled=await self.run_reconciliation(),
                notes="Strategy is suspended from execution under ADR-27",
            )
            self.step_history.append(report)
            self.telemetry.record_step(report)
            return report

        # 1. Update features if StrategySpec provided
        if self.strategy_spec is not None:
            self.feature_engine.build_feature_context(self.strategy_spec, self._candles)

        # 2. Materialize synthetic MarketState
        mid_price = (quote.bid + quote.ask) / Decimal("2")
        market_state = MarketState.create(
            instrument_id=self.instrument_id,
            source="chronos",
            event_timestamp_ns=candle.bar_start_ns,
            received_timestamp_ns=candle.bar_start_ns,
            sequence_number=candle.bar_start_ns,
            best_bid=quote.bid,
            best_ask=quote.ask,
            best_bid_size=quote.bid_size,
            best_ask_size=quote.ask_size,
            last_trade_price=_as_decimal(candle.close, field_name="close"),
            last_trade_size=_as_decimal(candle.volume, field_name="volume")
            if candle.volume is not None
            else None,
        )

        signal_emitted = False
        risk_verdict = "NONE"
        order_record: CerberusOrderRecord | None = None
        broker_state: BrokerOrderState | None = None
        fill_price: Decimal | None = None
        fill_qty: Decimal | None = None
        reconciled = False
        notes = ""

        # 2.5 Automated Stop-Loss / Take-Profit exit check for active position
        if self.current_position_qty != Decimal("0") and self.current_entry_price > Decimal("0"):
            exit_triggered = False
            exit_reason = ""
            exit_price = mid_price
            spec = get_instrument_spec(self.symbol)
            quotes_map = self._get_quotes_map(mid_price)
            half_spread = (quote.ask - quote.bid) / Decimal("2")

            is_long = self.current_position_qty > Decimal("0")
            sl_hit = False
            tp_hit = False

            if is_long:
                if self.current_stop_loss is not None and candle.low <= self.current_stop_loss:
                    sl_hit = True
                if self.current_take_profit is not None and candle.high >= self.current_take_profit:
                    tp_hit = True
            else:  # Short
                if self.current_stop_loss is not None and candle.high >= self.current_stop_loss:
                    sl_hit = True
                if self.current_take_profit is not None and candle.low <= self.current_take_profit:
                    tp_hit = True

            # Documented conservative ambiguity policy: If both touched in same candle, Stop-Loss takes priority
            if sl_hit:
                exit_triggered = True
                exit_reason = "STOP_LOSS"
                if is_long:
                    # Gap check: if market opened below stop, execute at candle open
                    base_p = candle.open if candle.open <= self.current_stop_loss else self.current_stop_loss
                    exit_price = base_p - half_spread  # Sell at Bid
                else:
                    # Short gap check: if market opened above stop, execute at candle open
                    base_p = candle.open if candle.open >= self.current_stop_loss else self.current_stop_loss
                    exit_price = base_p + half_spread  # Buy at Ask
            elif tp_hit:
                exit_triggered = True
                exit_reason = "TAKE_PROFIT"
                if is_long:
                    exit_price = self.current_take_profit - half_spread  # Sell at Bid
                else:
                    exit_price = self.current_take_profit + half_spread  # Buy at Ask

            # Weekend Flatten Check (Rule 6: Friday 21:00 UTC for Forex/Metals)
            from quantara.trading.weekend_flatten import is_crypto_24_7, is_weekend_flatten_window
            if is_weekend_flatten_window(candle.availability_time) and not is_crypto_24_7(self.symbol):
                exit_triggered = True
                exit_reason = "WEEKEND_FLATTEN"
                exit_price = quote.bid if is_long else quote.ask

            # Pre-News Position Shield Check
            if not exit_triggered and self.news_guard is not None:
                shield_action = self.news_guard.evaluate_pre_news_position_shield(
                    self.symbol,
                    unrealized_pnl=self.get_account_risk_snapshot(mid_price).unrealized_pnl,
                    now=candle.availability_time,
                )
                if shield_action == "CLOSE_PRE_NEWS":
                    exit_triggered = True
                    exit_reason = "NEWS_SHIELD_CLOSE"
                    exit_price = quote.bid if is_long else quote.ask

            if exit_triggered:
                close_qty = abs(self.current_position_qty)
                exit_side = OrderSide.SELL if is_long else OrderSide.BUY

                if exit_side == OrderSide.SELL:
                    gross_quote = (exit_price - self.current_entry_price) * close_qty * spec.contract_size
                else:
                    gross_quote = (self.current_entry_price - exit_price) * close_qty * spec.contract_size

                gross_account = CurrencyConverter.convert(
                    amount=gross_quote,
                    from_currency=spec.quote_currency,
                    to_currency="USD",
                    market_quotes=quotes_map,
                )
                _, exit_fee_account = compute_instrument_execution_cost(
                    symbol=self.symbol,
                    fill_qty=close_qty,
                    fill_price=exit_price,
                    account_currency="USD",
                    market_quotes=quotes_map,
                )
                entry_fee_alloc = self.current_entry_fee
                self.current_entry_fee = Decimal("0")
                net_pnl_account = gross_account - entry_fee_alloc - exit_fee_account
                realized_account = gross_account - exit_fee_account
                new_cash_balance = self.current_cash + realized_account

                # Atomic DB persistence: register active order, execution, and position update
                db_write_successful = True
                exit_order_id = uuid4()
                raw_idemp = f"exit_{exit_reason.lower()}_{self.account_id}_{self.instrument_id}_{candle.bar_start_ns}"
                idempotency_key = hashlib.sha256(raw_idemp.encode()).hexdigest()[:64]
                client_order_id = f"ord_{idempotency_key[:24]}"
                if self.journal is not None:
                    try:
                        self.journal.record_exit_lifecycle(
                            order_id=exit_order_id,
                            idempotency_key=idempotency_key,
                            client_order_id=client_order_id,
                            account_id=self.account_id,
                            strategy_id=self.strategy_id,
                            instrument_id=self.instrument_id,
                            symbol=self.symbol,
                            side=exit_side.value,
                            quantity=close_qty,
                            fill_price=exit_price,
                            fee=exit_fee_account,
                            fee_currency="USD",
                            gross_pnl=gross_account,
                            realized_pnl=realized_account,
                            execution_kind=exit_reason,
                            filled_at=candle.availability_time,
                            remaining_quantity=Decimal("0"),
                            remaining_entry_price=Decimal("0"),
                            remaining_unrealized_pnl=Decimal("0"),
                            new_cash_balance=new_cash_balance,
                            market_state_id=(
                                f"replay_{market_state.market_state_id[:57]}"
                                if self.data_mode == "HISTORICAL_REPLAY"
                                else f"live_{market_state.market_state_id[:59]}"
                            ),
                            feature_context_version="fc_v1",
                            decision_reason=f"Automated {exit_reason} trigger",
                            data_mode=self.data_mode,
                            entry_fee=entry_fee_alloc,
                            exit_fee=exit_fee_account,
                            net_pnl=net_pnl_account,
                            decision_bar_close_at=candle.availability_time,
                            broker_tick_at=broker_tick_time,
                        )
                    except Exception as exc:
                        # Fail closed: Do NOT update in-memory position state if DB transaction failed!
                        db_write_successful = False
                        report = PipelineStepReport(
                            timestamp=candle.availability_time,
                            market_state_id=(
                                f"replay_{market_state.market_state_id[:57]}"
                                if self.data_mode == "HISTORICAL_REPLAY"
                                else f"live_{market_state.market_state_id[:59]}"
                            ),
                            feature_context_version="fc_v1",
                            signal_emitted=False,
                            risk_verdict="EXIT_FAILED_DB_ERROR",
                            order_id=None,
                            client_order_id=None,
                            broker_state=None,
                            fill_price=None,
                            fill_quantity=None,
                            reconciled=False,
                            notes=f"Database transaction failed on exit: {exc}",
                        )
                        self.step_history.append(report)
                        self.telemetry.record_step(report)
                        return report

                if db_write_successful:
                    self.current_cash = new_cash_balance
                    self.current_position_qty = Decimal("0")
                    self.current_entry_price = Decimal("0")
                    self.current_stop_loss = None
                    self.current_take_profit = None
                    if hasattr(self.adapter, "_positions"):
                        self.adapter._positions.pop(self.symbol, None)

                    report = PipelineStepReport(
                        timestamp=candle.availability_time,
                        market_state_id=market_state.market_state_id,
                        feature_context_version="fc_v1",
                        signal_emitted=False,
                        risk_verdict=f"EXIT_{exit_reason}",
                        order_id=exit_order_id,
                        client_order_id=client_order_id,
                        broker_state=BrokerOrderState.FILLED,
                        fill_price=exit_price,
                        fill_quantity=close_qty,
                        reconciled=await self.run_reconciliation(),
                        notes=f"Position closed by {exit_reason} at {exit_price} (Realized PnL: ${realized_account:.2f})",
                    )
                    self.step_history.append(report)
                    self.telemetry.record_step(report)
                    return report

        # 3. Strategy evaluation
        signal: TradeSignal | None = None
        if self.strategy_signal_fn is not None:
            signal = self.strategy_signal_fn(self._candles)

        if signal is not None:
            if isinstance(signal, tuple):
                side, qty = signal
                sig_sl = None
                sig_tp = None
                sig_rrr = None
                sig_summary = None
            else:
                side = signal.side
                qty = signal.quantity
                sig_sl = signal.stop_loss
                sig_tp = signal.take_profit
                sig_rrr = signal.risk_reward_ratio
                sig_summary = signal.ai_summary

            # Explicit Signal Semantics & Position Management
            if self.current_position_qty != Decimal("0"):
                is_same_side = (self.current_position_qty > Decimal("0") and side == OrderSide.BUY) or (
                    self.current_position_qty < Decimal("0") and side == OrderSide.SELL
                )
                if is_same_side:
                    # Same side duplicate entry suppressed
                    report = PipelineStepReport(
                        timestamp=candle.availability_time,
                        market_state_id=market_state.market_state_id,
                        feature_context_version="fc_v1",
                        signal_emitted=True,
                        risk_verdict="DUPLICATE_ENTRY_SUPPRESSED",
                        order_id=None,
                        client_order_id=None,
                        broker_state=None,
                        fill_price=None,
                        fill_quantity=None,
                        reconciled=await self.run_reconciliation(),
                        notes=f"Active position exists (Qty: {self.current_position_qty} @ {self.current_entry_price}). Duplicate entry suppressed.",
                    )
                    self.step_history.append(report)
                    self.telemetry.record_step(report)
                    return report

                # Opposite side signal: Position Reduction, Full Exit, or Reversal
                curr_abs = abs(self.current_position_qty)
                spec = get_instrument_spec(self.symbol)
                quotes_map = self._get_quotes_map(mid_price)
                exit_fill_price = quote.bid if self.current_position_qty > Decimal("0") else quote.ask

                if qty <= curr_abs:
                    # POSITION REDUCTION or FULL CLOSE (De-risking, requires no additional capital)
                    close_qty = qty
                    is_full_close = (qty == curr_abs)
                    verdict_name = "POSITION_CLOSED" if is_full_close else "POSITION_REDUCED"

                    if self.current_position_qty > Decimal("0"):
                        gross_quote = (exit_fill_price - self.current_entry_price) * close_qty * spec.contract_size
                    else:
                        gross_quote = (self.current_entry_price - exit_fill_price) * close_qty * spec.contract_size

                    gross_account = CurrencyConverter.convert(
                        amount=gross_quote,
                        from_currency=spec.quote_currency,
                        to_currency="USD",
                        market_quotes=quotes_map,
                    )
                    _, fee_account = compute_instrument_execution_cost(
                        symbol=self.symbol,
                        fill_qty=close_qty,
                        fill_price=exit_fill_price,
                        account_currency="USD",
                        market_quotes=quotes_map,
                    )
                    entry_fee_alloc = self._consume_entry_fee(close_qty, curr_abs)
                    net_pnl_account = gross_account - entry_fee_alloc - fee_account
                    realized_account = gross_account - fee_account
                    new_cash = self.current_cash + realized_account

                    rem_qty = Decimal("0") if is_full_close else (
                        (curr_abs - close_qty) * (Decimal("1") if self.current_position_qty > Decimal("0") else Decimal("-1"))
                    )
                    rem_entry = Decimal("0") if is_full_close else self.current_entry_price

                    exit_order_id = uuid4()
                    raw_idemp = f"signal_exit_{self.account_id}_{self.instrument_id}_{candle.bar_start_ns}"
                    idempotency_key = hashlib.sha256(raw_idemp.encode()).hexdigest()[:64]
                    client_order_id = f"ord_{idempotency_key[:24]}"

                    if self.journal is not None:
                        self.journal.record_exit_lifecycle(
                            order_id=exit_order_id,
                            idempotency_key=idempotency_key,
                            client_order_id=client_order_id,
                            account_id=self.account_id,
                            strategy_id=self.strategy_id,
                            instrument_id=self.instrument_id,
                            symbol=self.symbol,
                            side=side.value,
                            quantity=close_qty,
                            fill_price=exit_fill_price,
                            fee=fee_account,
                            fee_currency="USD",
                            gross_pnl=gross_account,
                            realized_pnl=realized_account,
                            execution_kind=verdict_name,
                            filled_at=candle.availability_time,
                            remaining_quantity=rem_qty,
                            remaining_entry_price=rem_entry,
                            remaining_unrealized_pnl=Decimal("0"),
                            new_cash_balance=new_cash,
                            entry_fee=entry_fee_alloc,
                            exit_fee=fee_account,
                            net_pnl=net_pnl_account,
                            market_state_id=(
                                f"replay_{market_state.market_state_id[:57]}"
                                if self.data_mode == "HISTORICAL_REPLAY"
                                else f"live_{market_state.market_state_id[:59]}"
                            ),
                            feature_context_version="fc_v1",
                            decision_reason=f"Strategy signal {verdict_name}",
                            data_mode=self.data_mode,
                            decision_bar_close_at=candle.availability_time,
                            broker_tick_at=broker_tick_time,
                        )

                    self.current_cash = new_cash
                    self.current_position_qty = rem_qty
                    self.current_entry_price = rem_entry
                    if is_full_close:
                        self.current_stop_loss = None
                        self.current_take_profit = None

                    # Synchronize broker adapter position
                    if self.adapter is not None:
                        try:
                            strat_uuid = UUID(int=int(hash(self.strategy_id) & 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF))
                            close_intent = OrderIntent.create(
                                intent_id=uuid4(),
                                strategy_id=strat_uuid,
                                strategy_version="v1.0.0",
                                account_id=self.account_id,
                                instrument_id=self.instrument_id,
                                side=side,
                                order_type=OrderType.MARKET,
                                quantity=close_qty,
                                limit_price=None,
                                time_in_force=TimeInForce.IOC,
                                signal_timestamp=candle.availability_time,
                                market_state_id=(
                                f"replay_{market_state.market_state_id[:57]}"
                                if self.data_mode == "HISTORICAL_REPLAY"
                                else f"live_{market_state.market_state_id[:59]}"
                            ),
                                feature_context_version="fc_v1",
                                bar_start_ns=candle.bar_start_ns,
                            )
                            object.__setattr__(close_intent, "symbol", self.symbol)
                            approved_close = ApprovedOrderIntent(
                                intent=close_intent,
                                evaluation_id=uuid4(),
                                evaluation_timestamp=candle.availability_time,
                                policy_version="remediation.v1",
                                fortress_signature="derisking_approved",
                            )
                            await self.adapter.submit_order(approved_close)
                        except Exception:
                            if hasattr(self.adapter, "_positions") and is_full_close:
                                self.adapter._positions.pop(self.symbol, None)
                    elif hasattr(self.adapter, "_positions") and is_full_close:
                        self.adapter._positions.pop(self.symbol, None)

                    report = PipelineStepReport(
                        timestamp=candle.availability_time,
                        market_state_id=market_state.market_state_id,
                        feature_context_version="fc_v1",
                        signal_emitted=True,
                        risk_verdict=verdict_name,
                        order_id=exit_order_id,
                        client_order_id=client_order_id,
                        broker_state=BrokerOrderState.FILLED,
                        fill_price=exit_fill_price,
                        fill_quantity=close_qty,
                        reconciled=await self.run_reconciliation(),
                        notes=f"Strategy closed {close_qty} units ({verdict_name}) at {exit_fill_price}",
                    )
                    self.step_history.append(report)
                    self.telemetry.record_step(report)
                    return report

                else:
                    # REVERSAL: Close existing position first, then proceed to evaluate remaining opposite exposure
                    close_qty = curr_abs
                    new_leg_qty = qty - curr_abs

                    if self.current_position_qty > Decimal("0"):
                        gross_quote = (exit_fill_price - self.current_entry_price) * close_qty * spec.contract_size
                    else:
                        gross_quote = (self.current_entry_price - exit_fill_price) * close_qty * spec.contract_size

                    gross_account = CurrencyConverter.convert(
                        amount=gross_quote,
                        from_currency=spec.quote_currency,
                        to_currency="USD",
                        market_quotes=quotes_map,
                    )
                    _, fee_account = compute_instrument_execution_cost(
                        symbol=self.symbol,
                        fill_qty=close_qty,
                        fill_price=exit_fill_price,
                        account_currency="USD",
                        market_quotes=quotes_map,
                    )
                    entry_fee_alloc = self._consume_entry_fee(close_qty, curr_abs)
                    net_pnl_account = gross_account - entry_fee_alloc - fee_account
                    realized_account = gross_account - fee_account
                    new_cash = self.current_cash + realized_account

                    if self.journal is not None:
                        exit_order_id = uuid4()
                        raw_idemp = f"reversal_close_{self.account_id}_{self.instrument_id}_{candle.bar_start_ns}"
                        idempotency_key = hashlib.sha256(raw_idemp.encode()).hexdigest()[:64]
                        client_order_id = f"ord_{idempotency_key[:24]}"
                        self.journal.record_exit_lifecycle(
                            order_id=exit_order_id,
                            idempotency_key=idempotency_key,
                            client_order_id=client_order_id,
                            account_id=self.account_id,
                            strategy_id=self.strategy_id,
                            instrument_id=self.instrument_id,
                            symbol=self.symbol,
                            side=side.value,
                            quantity=close_qty,
                            fill_price=exit_fill_price,
                            fee=fee_account,
                            fee_currency="USD",
                            gross_pnl=gross_account,
                            realized_pnl=realized_account,
                            execution_kind="REVERSAL_CLOSE",
                            filled_at=candle.availability_time,
                            remaining_quantity=Decimal("0"),
                            remaining_entry_price=Decimal("0"),
                            remaining_unrealized_pnl=Decimal("0"),
                            new_cash_balance=new_cash,
                            entry_fee=entry_fee_alloc,
                            exit_fee=fee_account,
                            net_pnl=net_pnl_account,
                            market_state_id=(
                                f"replay_{market_state.market_state_id[:57]}"
                                if self.data_mode == "HISTORICAL_REPLAY"
                                else f"live_{market_state.market_state_id[:59]}"
                            ),
                            feature_context_version="fc_v1",
                            decision_reason="Reversal close of existing position",
                            data_mode=self.data_mode,
                            decision_bar_close_at=candle.availability_time,
                            broker_tick_at=broker_tick_time,
                        )

                    self.current_cash = new_cash
                    self.current_position_qty = Decimal("0")
                    self.current_entry_price = Decimal("0")
                    self.current_stop_loss = None
                    self.current_take_profit = None
                    if hasattr(self.adapter, "_positions"):
                        self.adapter._positions.pop(self.symbol, None)

                    # Size the new opposite entry intent to new_leg_qty
                    qty = new_leg_qty

            signal_emitted = True

            # Non-Negotiable Invariant #6: Weekend Flatten Policy
            from quantara.trading.weekend_flatten import is_crypto_24_7, is_weekend_flatten_window
            if is_weekend_flatten_window(candle.availability_time) and not is_crypto_24_7(self.symbol):
                report = PipelineStepReport(
                    timestamp=candle.availability_time,
                    market_state_id=market_state.market_state_id,
                    feature_context_version="fc_v1",
                    signal_emitted=True,
                    risk_verdict="WEEKEND_ENTRY_BLOCKED",
                    order_id=None,
                    client_order_id=None,
                    broker_state=None,
                    fill_price=None,
                    fill_quantity=None,
                    reconciled=await self.run_reconciliation(),
                    notes="Rule 6: Forex and Commodity entries blocked during weekend window (Fri 21:00 UTC - Sun 21:00 UTC)",
                )
                self.step_history.append(report)
                self.telemetry.record_step(report)
                return report

            # News Blackout Interceptor
            if self.news_guard is not None:
                is_blackout, ev = self.news_guard.is_blackout(self.symbol, candle.availability_time)
                if is_blackout:
                    report = PipelineStepReport(
                        timestamp=candle.availability_time,
                        market_state_id=market_state.market_state_id,
                        feature_context_version="fc_v1",
                        signal_emitted=True,
                        risk_verdict="NEWS_BLACKOUT_BLOCKED",
                        order_id=None,
                        client_order_id=None,
                        broker_state=None,
                        fill_price=None,
                        fill_quantity=None,
                        reconciled=await self.run_reconciliation(),
                        notes=f"Entry blocked: High-impact economic event '{getattr(ev, 'name', 'News')}' within blackout window",
                    )
                    self.step_history.append(report)
                    self.telemetry.record_step(report)
                    return report

            strat_uuid = UUID(int=int(hash(self.strategy_id) & 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF))

            # Idempotency Guard: Suppress entry if previous order is already in-flight
            if self.gateway.has_in_flight_order(strat_uuid, self.instrument_id) or (
                self.journal is not None and self.journal.has_in_flight_orders(self.account_id, self.strategy_id)
            ):
                report = PipelineStepReport(
                    timestamp=candle.availability_time,
                    market_state_id=market_state.market_state_id,
                    feature_context_version="fc_v1",
                    signal_emitted=True,
                    risk_verdict="IN_FLIGHT_ORDER_EXISTS",
                    order_id=None,
                    client_order_id=None,
                    broker_state=None,
                    fill_price=None,
                    fill_quantity=None,
                    reconciled=await self.run_reconciliation(),
                    notes="In-flight pending order already exists for strategy; duplicate entry suppressed for idempotency.",
                )
                self.step_history.append(report)
                self.telemetry.record_step(report)
                return report

            intent = OrderIntent.create(
                intent_id=uuid4(),
                strategy_id=strat_uuid,
                strategy_version="v1.0.0",
                account_id=self.account_id,
                instrument_id=self.instrument_id,
                side=side,
                order_type=OrderType.MARKET,
                quantity=qty,
                limit_price=None,
                time_in_force=TimeInForce.IOC,
                signal_timestamp=candle.availability_time,
                market_state_id=market_state.market_state_id,
                feature_context_version="fc_v1",
                bar_start_ns=candle.bar_start_ns,
            )
            object.__setattr__(intent, "symbol", self.symbol)

            # 4. FORTRESS Pre-Trade Risk Evaluation
            account_snapshot = self.get_account_risk_snapshot(mid_price)
            eval_result = self.risk_engine.evaluate_intent(
                intent=intent,
                account=account_snapshot,
                market_state=market_state,
            )
            risk_verdict = (
                f"REJECT_{eval_result.reason.value}"
                if eval_result.verdict == RiskDecisionVerdict.REJECT and eval_result.reason
                else eval_result.verdict.value
            )
            if eval_result.verdict == RiskDecisionVerdict.REJECT:
                logger.info(
                    "Fortress Risk REJECT for %s (%s): reason=%s details=%s",
                    self.strategy_id,
                    self.symbol,
                    eval_result.reason.value if eval_result.reason else "UNKNOWN",
                    eval_result.details,
                )

            if eval_result.verdict == RiskDecisionVerdict.APPROVE:
                approved_intent = eval_result.approved_intent
                assert approved_intent is not None

                # 4.5. Telegram HITL Integration (M5a)
                if self.telegram_gateway is not None:
                    import asyncio
                    from datetime import timedelta

                    from quantara.control.types import ProposalStatus, TradeProposal

                    proposal = TradeProposal(
                        proposal_id=uuid4(),
                        strategy_id=strat_uuid,
                        strategy_version="v1.0.0",
                        account_id=self.account_id,
                        instrument_id=self.instrument_id,
                        symbol=self.symbol,
                        side=side,
                        order_type=OrderType.MARKET,
                        quantity=qty,
                        proposed_entry=mid_price,
                        bar_start_ns=candle.bar_start_ns,
                        market_state_id=market_state.market_state_id,
                        feature_context_version="fc_v1",
                        stop_loss=sig_sl,
                        take_profit=sig_tp,
                        risk_reward_ratio=sig_rrr,
                        ai_summary=sig_summary,
                        expires_at=datetime.now(UTC) + timedelta(minutes=5),
                    )

                    await self.telegram_gateway.broadcast_proposal(proposal)

                    # Wait for status change (simulated via polling)
                    while proposal.status == ProposalStatus.PENDING_ACTION:
                        await asyncio.sleep(0.5)

                    if proposal.status != ProposalStatus.APPROVED:
                        notes = f"Telegram Admin Rejected trade (Status: {proposal.status.value})"
                        report = PipelineStepReport(
                            timestamp=candle.availability_time,
                            market_state_id=(
                                f"replay_{market_state.market_state_id[:57]}"
                                if self.data_mode == "HISTORICAL_REPLAY"
                                else f"live_{market_state.market_state_id[:59]}"
                            ),
                            feature_context_version="fc_v1",
                            signal_emitted=signal_emitted,
                            risk_verdict="REJECTED_BY_ADMIN",
                            order_id=None,
                            client_order_id=None,
                            broker_state=None,
                            fill_price=None,
                            fill_quantity=None,
                            reconciled=False,
                            notes=notes,
                        )
                        self.step_history.append(report)
                        self.telemetry.record_step(report)
                        return report

                # 5. CERBERUS Gateway Registration
                order_record = self.gateway.register_intent(approved_intent)
                decision_reason = (
                    f"{self.strategy_id} {side.value.upper()} {self.symbol} @ {mid_price} "
                    f"(SL={sig_sl}, TP={sig_tp}, mode={self.data_mode})"
                )
                if self.journal is not None:
                    self.journal.record_order(
                        order_record,
                        self.account_id,
                        self.strategy_id,
                        self.instrument_id,
                        decision_reason=decision_reason,
                    )
                    try:
                        gov = self.journal.get_governance_context(self.strategy_id, self.account_id)
                        now_utc = datetime.now(UTC)
                        tick_age = (
                            (now_utc - broker_tick_time).total_seconds()
                            if broker_tick_time is not None
                            else None
                        )
                        bar_age = (now_utc - candle.availability_time).total_seconds()
                        stop_dist = (
                            abs(mid_price - sig_sl) if sig_sl is not None else None
                        )
                        planned_r = (
                            (abs(sig_tp - mid_price) / stop_dist)
                            if (sig_tp is not None and stop_dist and stop_dist > Decimal("0"))
                            else None
                        )
                        theme_val = (
                            getattr(self.strategy_spec, "theme", None)
                            if self.strategy_spec is not None
                            else None
                        )
                        payload = build_trade_decision_payload(
                            client_order_id=order_record.client_order_id,
                            order_id=order_record.order_id,
                            strategy_id=self.strategy_id,
                            account_id=self.account_id,
                            symbol=self.symbol,
                            side=side.value,
                            decision_bar_close_at=candle.availability_time,
                            data_mode=self.data_mode,
                            decision_reason=decision_reason,
                            structure_hash=gov.get("structure_hash"),
                            params_hash=gov.get("params_hash"),
                            enrollment_id=gov.get("enrollment_id"),
                            approval_id=gov.get("approval_id"),
                            enrolled_by=gov.get("enrolled_by"),
                            approved_at=gov.get("approved_at"),
                            evidence_packet_id=gov.get("evidence_packet_id"),
                            scope=gov.get("scope"),
                            features=getattr(market_state, "features", None) or {},
                            theme=str(theme_val) if theme_val is not None else None,
                            planned_entry=mid_price,
                            planned_stop=sig_sl,
                            planned_target=sig_tp,
                            planned_r_multiple=planned_r,
                            risk_percent=getattr(self.policy_config, "risk_per_trade_pct", None),
                            sizing_inputs={
                                "equity": str(self.current_cash),
                                "stop_distance": str(stop_dist) if stop_dist is not None else None,
                                "quantity": str(intent.quantity),
                            },
                            expected_win_rate=gov.get("expected_win_rate"),
                            expected_expectancy=gov.get("expected_expectancy"),
                            tick_age_seconds=tick_age,
                            bar_age_seconds=bar_age,
                            warmup_status="WARM",
                        )
                        self.journal.record_trade_decision(TradeDecisionRecord.from_payload(payload))
                    except Exception as exc:
                        logger.warning("Failed to persist trade decision record: %s", exc)

                # Mark submitted
                self.gateway.mark_submitted(order_record.order_id)
                if self.journal is not None:
                    self.journal.record_state_transition(
                        order_record.order_id,
                        OrderExecutionState.RISK_VALIDATED.value,
                        OrderExecutionState.SUBMITTED.value,
                        "Dispatched to adapter",
                    )

                # 6. Dispatch to Broker Adapter
                ack = await self.adapter.submit_order(approved_intent)
                broker_state = ack.state

                if ack.state == BrokerOrderState.UNKNOWN:
                    self.gateway.flag_unknown_state(
                        order_record.order_id, reason=ack.message or "Timeout"
                    )
                    notes = f"Order entered UNKNOWN risk freeze: {ack.message}"
                elif ack.state in (BrokerOrderState.FILLED, BrokerOrderState.PARTIALLY_FILLED):
                    self.gateway.handle_acknowledgement(order_record.order_id, ack.broker_order_id)

                    # Query authoritative fill details
                    status = await self.adapter.query_order(ack.client_order_id)
                    fill_price = status.avg_fill_price or mid_price
                    fill_qty = status.filled_qty

                    self.gateway.handle_fill(
                        order_id=order_record.order_id,
                        fill_id=f"fill_{uuid4().hex[:12]}",
                        fill_price=fill_price,
                        fill_qty=fill_qty,
                        fee=status.fees,
                        fee_currency="USD",
                    )

                    spec = get_instrument_spec(self.symbol)
                    quotes_map = self._get_quotes_map(mid_price)

                    gross_pnl = Decimal("0.0")
                    realized_pnl = Decimal("0.0")
                    net_pnl = Decimal("0.0")
                    entry_fee_val = Decimal("0.0")
                    exit_fee_val = Decimal("0.0")
                    execution_kind = "ENTRY"

                    fee_usd = (
                        status.fees
                        if status.fee_currency == "USD"
                        else CurrencyConverter.convert(
                            amount=status.fees,
                            from_currency=status.fee_currency or spec.quote_currency,
                            to_currency="USD",
                            market_quotes=quotes_map,
                        )
                    ) if status.fees else Decimal("0.0")

                    adapter_meta: dict[str, Any] = (
                        self.adapter.get_order_metadata(ack.client_order_id)
                        if hasattr(self.adapter, "get_order_metadata")
                        else {}
                    )

                    # Update internal position & cash
                    if side == OrderSide.BUY:
                        if self.current_position_qty < Decimal("0"):  # Cover short
                            curr_abs = abs(self.current_position_qty)
                            close_qty = min(curr_abs, fill_qty)
                            gross_quote = (self.current_entry_price - fill_price) * close_qty * spec.contract_size
                            gross_pnl = CurrencyConverter.convert(gross_quote, spec.quote_currency, "USD", quotes_map)
                            entry_fee_val = self._consume_entry_fee(close_qty, curr_abs)
                            exit_fee_val = fee_usd
                            net_pnl = gross_pnl - entry_fee_val - exit_fee_val
                            realized_pnl = gross_pnl - fee_usd
                            self.current_cash += realized_pnl
                            execution_kind = "EXIT_SHORT"
                            self.current_position_qty += fill_qty
                            if self.current_position_qty == Decimal("0"):
                                self.current_entry_price = Decimal("0")
                                self.current_stop_loss = None
                                self.current_take_profit = None
                            elif self.current_position_qty > Decimal("0"):
                                self._assign_brackets(OrderSide.BUY, fill_price, sig_sl, sig_tp)
                        else:  # Open / add long
                            if self.current_position_qty == Decimal("0"):
                                self._assign_brackets(OrderSide.BUY, fill_price, sig_sl, sig_tp)
                            else:
                                total_cost = (self.current_position_qty * self.current_entry_price) + (fill_qty * fill_price)
                                self.current_entry_price = total_cost / (self.current_position_qty + fill_qty)
                            self.current_position_qty += fill_qty
                            self.current_entry_fee += fee_usd
                            entry_fee_val = fee_usd
                            self.current_cash -= fee_usd
                    else:  # OrderSide.SELL
                        if self.current_position_qty > Decimal("0"):  # Close long
                            curr_abs = self.current_position_qty
                            close_qty = min(curr_abs, fill_qty)
                            gross_quote = (fill_price - self.current_entry_price) * close_qty * spec.contract_size
                            gross_pnl = CurrencyConverter.convert(gross_quote, spec.quote_currency, "USD", quotes_map)
                            entry_fee_val = self._consume_entry_fee(close_qty, curr_abs)
                            exit_fee_val = fee_usd
                            net_pnl = gross_pnl - entry_fee_val - exit_fee_val
                            realized_pnl = gross_pnl - fee_usd
                            self.current_cash += realized_pnl
                            execution_kind = "EXIT_LONG"
                            self.current_position_qty -= fill_qty
                            if self.current_position_qty == Decimal("0"):
                                self.current_entry_price = Decimal("0")
                                self.current_stop_loss = None
                                self.current_take_profit = None
                            elif self.current_position_qty < Decimal("0"):
                                self._assign_brackets(OrderSide.SELL, fill_price, sig_sl, sig_tp)
                        else:  # Open / add short
                            if self.current_position_qty == Decimal("0"):
                                self._assign_brackets(OrderSide.SELL, fill_price, sig_sl, sig_tp)
                            else:
                                total_cost = (abs(self.current_position_qty) * self.current_entry_price) + (fill_qty * fill_price)
                                self.current_entry_price = total_cost / (abs(self.current_position_qty) + fill_qty)
                            self.current_position_qty -= fill_qty
                            self.current_entry_fee += fee_usd
                            entry_fee_val = fee_usd
                            self.current_cash -= fee_usd

                    # Calculate exact mark-to-market unrealized PnL in USD
                    if self.current_position_qty != Decimal("0") and self.current_entry_price > Decimal("0"):
                        if self.current_position_qty > Decimal("0"):
                            unreal_quote = (mid_price - self.current_entry_price) * self.current_position_qty * spec.contract_size
                        else:
                            unreal_quote = (self.current_entry_price - mid_price) * abs(self.current_position_qty) * spec.contract_size
                        unrealized_pnl = CurrencyConverter.convert(unreal_quote, spec.quote_currency, "USD", quotes_map)
                    else:
                        unrealized_pnl = Decimal("0.0")

                    # Causal Journaling
                    if self.journal is not None:
                        exec_record = CausalExecutionRecord(
                            fill_id=uuid4(),
                            order_id=order_record.order_id,
                            client_order_id=order_record.client_order_id,
                            broker_fill_id=f"bf_{uuid4().hex[:8]}",
                            market_state_id=(
                                f"replay_{market_state.market_state_id[:57]}"
                                if self.data_mode == "HISTORICAL_REPLAY"
                                else f"live_{market_state.market_state_id[:59]}"
                            ),
                            feature_context_version="fc_v1",
                            intent_id=intent.intent_id,
                            risk_evaluation_id=approved_intent.evaluation_id,
                            fill_price=fill_price,
                            fill_quantity=fill_qty,
                            fee=fee_usd,
                            fee_currency="USD",
                            filled_at=datetime.now(UTC),
                            realized_pnl=realized_pnl,
                            gross_pnl=gross_pnl,
                            execution_kind=execution_kind,
                            data_mode=self.data_mode,
                            decision_bar_close_at=candle.availability_time,
                            broker_tick_at=broker_tick_time,
                            requested_quantity=adapter_meta.get("requested_qty", intent.quantity),
                            fill_ratio=adapter_meta.get("fill_ratio", Decimal("1.0")),
                            quote_timestamp=adapter_meta.get("quote_timestamp", broker_tick_time),
                            quote_source=adapter_meta.get("quote_source", "live_bridge" if self.data_mode == "LIVE_FEED" else "replay"),
                            entry_fee=entry_fee_val,
                            exit_fee=exit_fee_val,
                            slippage=adapter_meta.get("slippage", Decimal("0.0")),
                            net_pnl=net_pnl,
                            exit_reason_code=(
                                normalize_exit_reason_code(execution_kind)
                                if execution_kind != "ENTRY"
                                else None
                            ),
                            exit_reason_detail=(
                                notes if execution_kind != "ENTRY" else decision_reason
                            ),
                        )
                        self.journal.record_execution(exec_record)
                        self.journal.update_paper_position(
                            account_id=self.account_id,
                            instrument_id=self.instrument_id,
                            symbol=self.symbol,
                            quantity=self.current_position_qty,
                            entry_price=self.current_entry_price,
                            current_price=mid_price,
                            unrealized_pnl=unrealized_pnl,
                        )
                        self.journal.update_paper_account_balance(
                            account_id=self.account_id,
                            cash_balance=self.current_cash,
                        )
            else:
                reason_str = eval_result.reason.value if eval_result.reason else eval_result.details
                notes = f"FORTRESS rejected: {reason_str}"

        # 7. Active Reconciliation Pass
        reconciled = await self.run_reconciliation()

        report = PipelineStepReport(
            timestamp=candle.availability_time,
            market_state_id=market_state.market_state_id,
            feature_context_version="fc_v1",
            signal_emitted=signal_emitted,
            risk_verdict=risk_verdict,
            order_id=order_record.order_id if order_record else None,
            client_order_id=order_record.client_order_id if order_record else None,
            broker_state=broker_state,
            fill_price=fill_price,
            fill_quantity=fill_qty,
            reconciled=reconciled,
            notes=notes,
        )
        self.step_history.append(report)
        self.telemetry.record_step(report)
        return report

    async def run_reconciliation(self) -> bool:
        """Perform active reconciliation between broker and internal records."""
        positions = await self.adapter.fetch_open_positions()
        matched = True
        for pos in positions:
            if pos.symbol == self.symbol and pos.quantity != self.current_position_qty:
                matched = False
                if self.journal is not None:
                    disc = (
                        f"Position mismatch: internal {self.current_position_qty} "
                        f"vs broker {pos.quantity}"
                    )
                    self.journal.record_reconciliation_event(
                        order_id=None,
                        client_order_id="recon_check",
                        discrepancy_type=disc,
                        resolved=False,
                        notes="Flagged by active reconciliation pass",
                    )
        return matched

    def check_drift(
        self, observed: ObservedPaperMetrics | None = None
    ) -> DriftEvaluationReport | None:
        """Run drift check against backtest expectations and enforce suspension (ADR-27)."""
        if self.backtest_expectations is None:
            return None

        if observed is None:
            total_orders = sum(1 for r in self.step_history if r.order_id is not None)
            filled_orders = sum(1 for r in self.step_history if r.fill_price is not None)
            fill_rate = (
                Decimal(str(filled_orders)) / Decimal(str(total_orders))
                if total_orders > 0
                else Decimal("1.0")
            )

            slippage_bps_list: list[Decimal] = []
            for r, q in zip(self.step_history, self._quotes, strict=False):
                if r.fill_price is not None:
                    mid = (q.bid + q.ask) / Decimal("2")
                    diff = abs(r.fill_price - mid)
                    bps = (diff / mid) * Decimal("10000.0") if mid > Decimal("0") else Decimal("0")
                    slippage_bps_list.append(bps)

            mean_slippage = (
                sum(slippage_bps_list) / Decimal(str(len(slippage_bps_list)))
                if slippage_bps_list
                else Decimal("0")
            )
            mean_spread = (
                sum(
                    (q.ask - q.bid) / ((q.bid + q.ask) / Decimal("2")) * Decimal("10000.0")
                    for q in self._quotes
                )
                / Decimal(str(len(self._quotes)))
                if self._quotes
                else Decimal("0")
            )

            observed = ObservedPaperMetrics(
                total_orders=total_orders,
                filled_orders=filled_orders,
                mean_slippage_bps=mean_slippage,
                mean_spread_bps=mean_spread,
                fill_rate=fill_rate,
                mean_holding_time_seconds=self.backtest_expectations.mean_holding_time_seconds,
                realized_sharpe_ratio=self.backtest_expectations.expected_sharpe_ratio,
                realized_pnl=self.current_cash - self.initial_cash,
            )

        if self.enrollment_gate is not None:
            report = self.drift_engine.evaluate_and_enforce(
                expectations=self.backtest_expectations,
                observed=observed,
                account_id=self.account_id,
                enrollment_gate=self.enrollment_gate,
                journal=self.journal,
            )
        else:
            report = self.drift_engine.evaluate(
                expectations=self.backtest_expectations,
                observed=observed,
                account_id=self.account_id,
            )

        self.telemetry.update_drift_status(report.status)
        return report

    def get_telemetry_snapshot(self) -> PipelineTelemetrySnapshot:
        """Fetch current consolidated operational telemetry snapshot."""
        return self.telemetry.take_snapshot(
            current_cash=self.current_cash,
            current_position_qty=self.current_position_qty,
        )
