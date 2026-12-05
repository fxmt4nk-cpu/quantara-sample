"""Simulated paper broker adapter with ADR-21 / ADR-14 execution realism."""

from __future__ import annotations

import asyncio
import contextlib
import random
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_DOWN, ROUND_UP, Decimal
from typing import Any
from uuid import UUID, uuid4

from quantara.cerberus.adapters.protocol import (
    BrokerAdapter,
    BrokerBalance,
    BrokerCancelAck,
    BrokerOrderAck,
    BrokerOrderState,
    BrokerOrderStatus,
    BrokerPosition,
)
from quantara.fortress.types import ApprovedOrderIntent, OrderSide, OrderType, TimeInForce
from quantara.market_data import _as_decimal
from quantara.market_data.currency import (
    CurrencyConverter,
    compute_instrument_execution_cost,
    get_instrument_spec,
)

__all__ = [
    "SimulatedExecutionConfig",
    "SimulatedMarketQuote",
    "SimulatedPaperAdapter",
]


@dataclass(frozen=True)
class SimulatedExecutionConfig:
    """Configuration for paper execution realism simulation (ADR-21 / ADR-14)."""

    base_slippage_bps: Decimal = Decimal("5.0")
    gamma_bps: Decimal = Decimal("2.0")
    max_volume_participation_pct: Decimal = Decimal("0.05")  # 5% volume cap
    taker_fee_pct: Decimal = Decimal("0.0010")  # 10 bps
    maker_fee_pct: Decimal = Decimal("0.0005")  # 5 bps
    tick_size: Decimal = Decimal("0.01")
    mean_latency_ms: float = 50.0
    std_latency_ms: float = 15.0
    enable_network_delay: bool = False
    default_cash_currency: str = "USD"
    default_base_currency: str = "BTC"
    min_fill_ratio: Decimal = Decimal("1.0")
    enforce_fresh_quotes: bool = False
    max_quote_age_seconds: float = 300.0
    use_bar_volume_cap: bool = False
    use_instrument_cost_model: bool = True


@dataclass
class SimulatedMarketQuote:
    """Current top-of-book and bar volume context for simulated execution."""

    symbol: str
    bid_price: Decimal
    ask_price: Decimal
    bar_volume: Decimal
    atr: Decimal = Decimal("0.0")
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))
    quote_source: str = "unknown"
    is_placeholder: bool = False

    @property
    def mid_price(self) -> Decimal:
        return (self.bid_price + self.ask_price) / Decimal("2")

    @property
    def spread(self) -> Decimal:
        return self.ask_price - self.bid_price


@dataclass
class _SimulatedOrderInternal:
    """Internal tracker for simulated broker orders."""

    client_order_id: str
    broker_order_id: str
    symbol: str
    side: OrderSide
    order_type: OrderType
    time_in_force: TimeInForce
    requested_qty: Decimal
    limit_price: Decimal | None
    state: BrokerOrderState
    filled_qty: Decimal = Decimal("0")
    avg_fill_price: Decimal | None = None
    fees: Decimal = Decimal("0")
    fee_currency: str = "USD"
    slippage: Decimal = Decimal("0")
    quote_timestamp: datetime | None = None
    quote_source: str = "unknown"
    rejection_reason: str | None = None
    queue_volume_needed: Decimal = Decimal("0")
    queue_volume_accumulated: Decimal = Decimal("0")
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @property
    def remaining_qty(self) -> Decimal:
        return self.requested_qty - self.filled_qty


class SimulatedPaperAdapter(BrokerAdapter):
    """Realistic in-memory paper trading adapter implementing ADR-21 realism core."""

    def __init__(
        self,
        config: SimulatedExecutionConfig | None = None,
        initial_balances: dict[str, Decimal] | None = None,
    ) -> None:
        self.config = config or SimulatedExecutionConfig()
        self._quotes: dict[str, SimulatedMarketQuote] = {}
        self._instrument_symbols: dict[UUID, str] = {}
        self._orders: dict[str, _SimulatedOrderInternal] = {}  # by client_order_id
        self._orders_by_broker_id: dict[str, _SimulatedOrderInternal] = {}
        self._positions: dict[str, BrokerPosition] = {}

        # Initialize cash balances
        base_balances = initial_balances or {
            self.config.default_cash_currency: Decimal("100000.00"),
            self.config.default_base_currency: Decimal("0.0"),
        }
        self._balances: dict[str, Decimal] = {
            curr: _as_decimal(amt, field_name=f"balance_{curr}")
            for curr, amt in base_balances.items()
        }

    def set_market_quote(
        self,
        symbol: str,
        bid_price: Decimal,
        ask_price: Decimal,
        bar_volume: Decimal,
        atr: Decimal = Decimal("0.0"),
        instrument_id: UUID | None = None,
        timestamp: datetime | None = None,
        quote_source: str = "live_bridge",
        is_placeholder: bool = False,
    ) -> None:
        """Update top-of-book and bar volume for an instrument."""
        if bid_price <= Decimal("0") or ask_price <= Decimal("0"):
            raise ValueError("Quote prices must be strictly positive")
        if ask_price < bid_price:
            raise ValueError("ask_price cannot be less than bid_price")
        if bar_volume < Decimal("0"):
            raise ValueError("bar_volume cannot be negative")

        self._quotes[symbol] = SimulatedMarketQuote(
            symbol=symbol,
            bid_price=bid_price,
            ask_price=ask_price,
            bar_volume=bar_volume,
            atr=atr,
            timestamp=timestamp or datetime.now(UTC),
            quote_source=quote_source,
            is_placeholder=is_placeholder,
        )
        if instrument_id is not None:
            self._instrument_symbols[instrument_id] = symbol

    def _quantize_price(
        self, price: Decimal, side: OrderSide, symbol: str | None = None
    ) -> Decimal:
        """Adverse quantization to instrument tick_size (ROUND_UP for Buys, ROUND_DOWN for Sells)."""
        tick = self.config.tick_size
        if symbol:
            with contextlib.suppress(KeyError):
                tick = get_instrument_spec(symbol).tick_size
        rounding = ROUND_UP if side == OrderSide.BUY else ROUND_DOWN
        return (price / tick).quantize(Decimal("1"), rounding=rounding) * tick

    def _compute_fill_price(
        self,
        side: OrderSide,
        quote: SimulatedMarketQuote,
        is_maker: bool = False,
        symbol: str | None = None,
    ) -> Decimal:
        """Compute realistic fill price applying spread crossing and dimensional slippage.
        Follows ADR-14 and ADR-21 realism models.
        """
        mid = quote.mid_price
        if is_maker:
            # Maker orders fill at touch with no adverse slippage
            return quote.ask_price if side == OrderSide.SELL else quote.bid_price

        # Taker / Market order: spread crossing
        base_price = quote.ask_price if side == OrderSide.BUY else quote.bid_price

        # Dimensional volatility-scaled slippage:
        vol_ratio = quote.atr / mid if mid > Decimal("0") else Decimal("0")
        slippage_bps = self.config.base_slippage_bps + (self.config.gamma_bps * vol_ratio)
        slippage_price = mid * (slippage_bps / Decimal("10000"))

        if side == OrderSide.BUY:
            raw_fill = base_price + slippage_price
        else:
            raw_fill = base_price - slippage_price

        return self._quantize_price(raw_fill, side, symbol=symbol or quote.symbol)

    async def _simulate_latency(self) -> None:
        """Inject network transport and matching engine latency."""
        if not self.config.enable_network_delay:
            return
        delay_ms = max(
            5.0,
            random.gauss(self.config.mean_latency_ms, self.config.std_latency_ms),
        )
        await asyncio.sleep(delay_ms / 1000.0)

    async def submit_order(self, intent: ApprovedOrderIntent) -> BrokerOrderAck:
        """Submit approved order intent with realistic execution dynamics."""
        await self._simulate_latency()

        raw_intent: Any = getattr(intent, "intent", intent)
        client_order_id = f"ord_{raw_intent.idempotency_key[:24]}"
        if client_order_id in self._orders:
            existing = self._orders[client_order_id]
            return BrokerOrderAck(
                client_order_id=client_order_id,
                broker_order_id=existing.broker_order_id,
                state=existing.state,
                submitted_at=existing.created_at,
                message="Duplicate order returned existing state",
            )

        broker_order_id = f"sim_{uuid4().hex[:16]}"
        symbol = getattr(raw_intent, "symbol", None)
        if symbol is None and hasattr(raw_intent, "instrument_id"):
            symbol = self._instrument_symbols.get(raw_intent.instrument_id)
        if symbol is None and len(self._quotes) == 1:
            symbol = next(iter(self._quotes.keys()))
        if symbol is None:
            symbol = self.config.default_base_currency

        quote = self._quotes.get(symbol)
        if quote is None:
            for q_sym, q_val in self._quotes.items():
                if q_sym.replace("/", "").lower() == str(symbol).replace("/", "").lower():
                    quote = q_val
                    symbol = q_sym
                    break

        if quote is None:
            # Rejection due to lack of market data
            rejected_order = _SimulatedOrderInternal(
                client_order_id=client_order_id,
                broker_order_id=broker_order_id,
                symbol=symbol,
                side=raw_intent.side,
                order_type=raw_intent.order_type,
                time_in_force=raw_intent.time_in_force,
                requested_qty=raw_intent.quantity,
                limit_price=raw_intent.limit_price,
                state=BrokerOrderState.REJECTED,
                rejection_reason=f"No active market quote for symbol {symbol}",
            )
            self._orders[client_order_id] = rejected_order
            self._orders_by_broker_id[broker_order_id] = rejected_order
            return BrokerOrderAck(
                client_order_id=client_order_id,
                broker_order_id=broker_order_id,
                state=BrokerOrderState.REJECTED,
                submitted_at=datetime.now(UTC),
                message=rejected_order.rejection_reason,
            )

        # Fail-closed quote quality checks (Phase 0.1)
        quote_reject_reason: str | None = None
        if quote.is_placeholder or quote.quote_source in ("placeholder", "default", "fallback"):
            quote_reject_reason = (
                f"Rejected placeholder/default quote (source={quote.quote_source})"
            )
        elif quote.bid_price <= Decimal("0") or quote.ask_price <= Decimal("0") or quote.ask_price < quote.bid_price:
            quote_reject_reason = "Invalid quote bid/ask"
        elif self.config.enforce_fresh_quotes:
            age_sec = (datetime.now(UTC) - quote.timestamp).total_seconds()
            if age_sec > self.config.max_quote_age_seconds:
                quote_reject_reason = (
                    f"Stale market quote (age {age_sec:.1f}s > max {self.config.max_quote_age_seconds:.1f}s)"
                )

        if quote_reject_reason is not None:
            rejected_order = _SimulatedOrderInternal(
                client_order_id=client_order_id,
                broker_order_id=broker_order_id,
                symbol=symbol,
                side=raw_intent.side,
                order_type=raw_intent.order_type,
                time_in_force=raw_intent.time_in_force,
                requested_qty=raw_intent.quantity,
                limit_price=raw_intent.limit_price,
                state=BrokerOrderState.REJECTED,
                quote_timestamp=quote.timestamp,
                quote_source=quote.quote_source,
                rejection_reason=quote_reject_reason,
            )
            self._orders[client_order_id] = rejected_order
            self._orders_by_broker_id[broker_order_id] = rejected_order
            return BrokerOrderAck(
                client_order_id=client_order_id,
                broker_order_id=broker_order_id,
                state=BrokerOrderState.REJECTED,
                submitted_at=datetime.now(UTC),
                message=quote_reject_reason,
            )

        order_record = _SimulatedOrderInternal(
            client_order_id=client_order_id,
            broker_order_id=broker_order_id,
            symbol=symbol,
            side=raw_intent.side,
            order_type=raw_intent.order_type,
            time_in_force=raw_intent.time_in_force,
            requested_qty=raw_intent.quantity,
            limit_price=raw_intent.limit_price,
            state=BrokerOrderState.OPEN,
            quote_timestamp=quote.timestamp,
            quote_source=quote.quote_source,
        )

        if raw_intent.order_type == OrderType.MARKET:
            self._execute_market_order(order_record, quote)
        elif raw_intent.order_type == OrderType.LIMIT:
            self._evaluate_limit_order(order_record, quote)

        self._orders[client_order_id] = order_record
        self._orders_by_broker_id[broker_order_id] = order_record

        return BrokerOrderAck(
            client_order_id=client_order_id,
            broker_order_id=broker_order_id,
            state=order_record.state,
            submitted_at=order_record.created_at,
            message=order_record.rejection_reason,
        )

    def _execute_market_order(
        self, order: _SimulatedOrderInternal, quote: SimulatedMarketQuote
    ) -> None:
        """Fill market order immediately respecting liquidity ceiling, min fill ratio, and per-instrument costs."""
        spec = get_instrument_spec(order.symbol)
        if self.config.use_bar_volume_cap:
            effective_vol = (
                quote.bar_volume if quote.bar_volume > Decimal("0") else Decimal("1000000.0")
            )
            max_allowed_qty = effective_vol * self.config.max_volume_participation_pct
        else:
            max_allowed_qty = spec.max_order_units

        fill_qty = min(order.requested_qty, max_allowed_qty)

        if order.requested_qty <= Decimal("0") or fill_qty <= Decimal("0"):
            order.state = BrokerOrderState.REJECTED
            order.rejection_reason = "Zero fillable quantity"
            order.updated_at = datetime.now(UTC)
            return

        fill_ratio = fill_qty / order.requested_qty
        if fill_ratio < self.config.min_fill_ratio:
            order.state = BrokerOrderState.REJECTED
            order.rejection_reason = (
                f"Fill ratio {fill_ratio:.4f} below minimum {self.config.min_fill_ratio}"
            )
            order.updated_at = datetime.now(UTC)
            return

        fill_price = self._compute_fill_price(
            order.side, quote, is_maker=False, symbol=order.symbol
        )
        cash_curr = self.config.default_cash_currency
        quotes_map = self._get_quotes_map()

        base_touch = quote.ask_price if order.side == OrderSide.BUY else quote.bid_price
        slippage_quote = abs(fill_price - base_touch) * fill_qty * spec.contract_size
        slippage_account = CurrencyConverter.convert(
            amount=slippage_quote,
            from_currency=spec.quote_currency,
            to_currency=cash_curr,
            market_quotes=quotes_map,
        )

        if self.config.use_instrument_cost_model:
            _, fee = compute_instrument_execution_cost(
                symbol=order.symbol,
                fill_qty=fill_qty,
                fill_price=fill_price,
                account_currency=cash_curr,
                market_quotes=quotes_map,
            )
        else:
            fee = fill_qty * fill_price * self.config.taker_fee_pct

        order.filled_qty = fill_qty
        order.avg_fill_price = fill_price
        order.fees = fee
        order.fee_currency = cash_curr
        order.slippage = slippage_account
        order.updated_at = datetime.now(UTC)

        if fill_qty == order.requested_qty:
            order.state = BrokerOrderState.FILLED
        else:
            order.state = BrokerOrderState.PARTIALLY_FILLED

        self._update_balances_and_positions(order.symbol, order.side, fill_qty, fill_price, fee)

    def _evaluate_limit_order(
        self, order: _SimulatedOrderInternal, quote: SimulatedMarketQuote
    ) -> None:
        """Evaluate limit order against current book."""
        assert order.limit_price is not None

        # Cross check
        if (order.side == OrderSide.BUY and order.limit_price >= quote.ask_price) or (
            order.side == OrderSide.SELL and order.limit_price <= quote.bid_price
        ):
            # Immediate taker fill
            self._execute_market_order(order, quote)
            return

        # Rests in book behind queue
        order.state = BrokerOrderState.OPEN
        # Queue simulation: 10% of bar volume ahead of order in queue
        order.queue_volume_needed = quote.bar_volume * Decimal("0.10")
        order.queue_volume_accumulated = Decimal("0")

    def on_market_event(
        self,
        symbol: str,
        current_bid: Decimal,
        current_ask: Decimal,
        traded_volume: Decimal,
        atr: Decimal = Decimal("0.0"),
    ) -> None:
        """Simulate real-time bar/trade progress to trigger pending resting limit orders."""
        self.set_market_quote(symbol, current_bid, current_ask, traded_volume, atr)

        for order in list(self._orders.values()):
            if order.state != BrokerOrderState.OPEN or order.symbol != symbol:
                continue

            assert order.limit_price is not None
            order.queue_volume_accumulated += traded_volume

            fill_triggered = (
                (order.side == OrderSide.BUY and current_ask <= order.limit_price)
                or (order.side == OrderSide.SELL and current_bid >= order.limit_price)
                or (order.queue_volume_accumulated >= order.queue_volume_needed)
            )

            if fill_triggered:
                fill_price = order.limit_price
                fill_qty = order.requested_qty
                cash_curr = self.config.default_cash_currency
                if self.config.use_instrument_cost_model:
                    _, fee = compute_instrument_execution_cost(
                        symbol=order.symbol,
                        fill_qty=fill_qty,
                        fill_price=fill_price,
                        account_currency=cash_curr,
                        market_quotes=self._get_quotes_map(),
                    )
                else:
                    fee = fill_qty * fill_price * self.config.maker_fee_pct

                order.filled_qty = fill_qty
                order.avg_fill_price = fill_price
                order.fees = fee
                order.fee_currency = cash_curr
                order.state = BrokerOrderState.FILLED
                order.updated_at = datetime.now(UTC)

                self._update_balances_and_positions(
                    order.symbol, order.side, fill_qty, fill_price, fee
                )

    def _get_quotes_map(self) -> dict[str, Decimal]:
        """Return canonical symbol -> mid_price mapping."""
        return {sym: q.mid_price for sym, q in self._quotes.items()}

    def _update_balances_and_positions(
        self,
        symbol: str,
        side: OrderSide,
        quantity: Decimal,
        price: Decimal,
        fee: Decimal,
    ) -> None:
        """Update internal cash balance and asset position records using institutional CFD margin accounting."""
        cash_curr = self.config.default_cash_currency
        quote = self._quotes.get(symbol)
        curr_price = quote.mid_price if quote else price
        quotes_map = self._get_quotes_map()
        spec = get_instrument_spec(symbol)

        existing_pos = self._positions.get(symbol)
        current_pos_qty = existing_pos.quantity if existing_pos else Decimal("0")
        current_entry_price = existing_pos.entry_price if existing_pos else Decimal("0")

        if side == OrderSide.BUY:
            if current_pos_qty < Decimal("0"):
                # Covering short position (partially, fully, or reversing)
                close_qty = min(abs(current_pos_qty), quantity)
                gross_pnl_quote = (current_entry_price - price) * close_qty * spec.contract_size
                gross_pnl_cash = CurrencyConverter.convert(
                    amount=gross_pnl_quote,
                    from_currency=spec.quote_currency,
                    to_currency=cash_curr,
                    market_quotes=quotes_map,
                )
                self._balances[cash_curr] += (gross_pnl_cash - fee)

                new_qty = current_pos_qty + quantity
                if new_qty > Decimal("0"):  # Reversed to Long
                    new_entry = price
                elif new_qty == Decimal("0"):  # Completely Flat
                    new_entry = Decimal("0")
                else:  # Still Short, just reduced
                    new_entry = current_entry_price
            else:
                # Opening or adding to Long position (margin only, fee deducted)
                self._balances[cash_curr] -= fee
                new_qty = current_pos_qty + quantity
                if new_qty > Decimal("0"):
                    new_entry = ((current_pos_qty * current_entry_price) + (quantity * price)) / new_qty
                else:
                    new_entry = Decimal("0")
        else:  # OrderSide.SELL
            if current_pos_qty > Decimal("0"):
                # Closing Long position (partially, fully, or reversing)
                close_qty = min(current_pos_qty, quantity)
                gross_pnl_quote = (price - current_entry_price) * close_qty * spec.contract_size
                gross_pnl_cash = CurrencyConverter.convert(
                    amount=gross_pnl_quote,
                    from_currency=spec.quote_currency,
                    to_currency=cash_curr,
                    market_quotes=quotes_map,
                )
                self._balances[cash_curr] += (gross_pnl_cash - fee)

                new_qty = current_pos_qty - quantity
                if new_qty < Decimal("0"):  # Reversed to Short
                    new_entry = price
                elif new_qty == Decimal("0"):  # Completely Flat
                    new_entry = Decimal("0")
                else:  # Still Long, just reduced
                    new_entry = current_entry_price
            else:
                # Opening or adding to Short position (margin only, fee deducted; NEVER add notional)
                self._balances[cash_curr] -= fee
                new_qty = current_pos_qty - quantity
                if new_qty < Decimal("0"):
                    new_entry = ((abs(current_pos_qty) * current_entry_price) + (quantity * price)) / abs(new_qty)
                else:
                    new_entry = Decimal("0")

        # Mark-to-market unrealized PnL in cash currency
        if new_qty != Decimal("0") and new_entry > Decimal("0"):
            if new_qty > Decimal("0"):
                unrealized_quote = (curr_price - new_entry) * new_qty * spec.contract_size
            else:
                unrealized_quote = (new_entry - curr_price) * abs(new_qty) * spec.contract_size

            unrealized_pnl = CurrencyConverter.convert(
                amount=unrealized_quote,
                from_currency=spec.quote_currency,
                to_currency=cash_curr,
                market_quotes=quotes_map,
            )
        else:
            unrealized_pnl = Decimal("0.0")

        self._positions[symbol] = BrokerPosition(
            symbol=symbol,
            quantity=new_qty,
            entry_price=new_entry,
            current_price=curr_price,
            unrealized_pnl=unrealized_pnl,
            updated_at=datetime.now(UTC),
        )

    async def cancel_order(self, client_order_id: str) -> BrokerCancelAck:
        """Cancel an open order."""
        await self._simulate_latency()
        order = self._orders.get(client_order_id)
        if not order:
            return BrokerCancelAck(
                client_order_id=client_order_id,
                broker_order_id=None,
                cancelled=False,
                timestamp=datetime.now(UTC),
                message="Order not found",
            )

        if order.state in (BrokerOrderState.FILLED, BrokerOrderState.CANCELLED):
            return BrokerCancelAck(
                client_order_id=client_order_id,
                broker_order_id=order.broker_order_id,
                cancelled=False,
                timestamp=datetime.now(UTC),
                message=f"Order cannot be cancelled in state {order.state.value}",
            )

        order.state = BrokerOrderState.CANCELLED
        order.updated_at = datetime.now(UTC)
        return BrokerCancelAck(
            client_order_id=client_order_id,
            broker_order_id=order.broker_order_id,
            cancelled=True,
            timestamp=datetime.now(UTC),
        )

    async def query_order(self, client_order_id: str) -> BrokerOrderStatus:
        """Query state of order."""
        await self._simulate_latency()
        order = self._orders.get(client_order_id)
        if not order:
            return BrokerOrderStatus(
                client_order_id=client_order_id,
                broker_order_id="unknown",
                state=BrokerOrderState.UNKNOWN,
                order_side="unknown",
                order_type="unknown",
                quantity=Decimal("0"),
                filled_qty=Decimal("0"),
                remaining_qty=Decimal("0"),
                avg_fill_price=None,
                fees=Decimal("0"),
                fee_currency="USD",
                updated_at=datetime.now(UTC),
            )

        return BrokerOrderStatus(
            client_order_id=order.client_order_id,
            broker_order_id=order.broker_order_id,
            state=order.state,
            order_side=order.side.value,
            order_type=order.order_type.value,
            quantity=order.requested_qty,
            filled_qty=order.filled_qty,
            remaining_qty=order.remaining_qty,
            avg_fill_price=order.avg_fill_price,
            fees=order.fees,
            fee_currency=order.fee_currency,
            updated_at=order.updated_at,
        )

    def get_order_metadata(self, client_order_id: str) -> dict[str, Any]:
        """Return execution quality metadata (quote source/timestamp, slippage, rejection_reason)."""
        order = self._orders.get(client_order_id)
        if not order:
            return {}
        fill_ratio = (
            order.filled_qty / order.requested_qty
            if order.requested_qty > Decimal("0")
            else Decimal("0")
        )
        return {
            "requested_qty": order.requested_qty,
            "filled_qty": order.filled_qty,
            "fill_ratio": fill_ratio,
            "quote_timestamp": order.quote_timestamp,
            "quote_source": order.quote_source,
            "slippage": order.slippage,
            "rejection_reason": order.rejection_reason,
        }

    async def fetch_open_positions(self) -> Sequence[BrokerPosition]:
        """Fetch active positions."""
        await self._simulate_latency()
        return [p for p in self._positions.values() if p.quantity != Decimal("0")]

    async def fetch_account_balances(self) -> Sequence[BrokerBalance]:
        """Fetch cash and asset balances including real-time equity, used margin and free margin."""
        await self._simulate_latency()
        now = datetime.now(UTC)
        cash_curr = self.config.default_cash_currency
        cash_balance = self._balances.get(cash_curr, Decimal("0.0"))
        quotes_map = self._get_quotes_map()

        # Aggregate total unrealized PnL and required margin across all positions
        total_unrealized_cash = Decimal("0.0")
        total_used_margin = Decimal("0.0")

        for pos in self._positions.values():
            if pos.quantity != Decimal("0"):
                total_unrealized_cash += pos.unrealized_pnl
                spec = get_instrument_spec(pos.symbol)
                # Notional in quote currency
                notional_quote = abs(pos.quantity) * pos.current_price * spec.contract_size
                # Convert notional to account cash currency
                notional_cash = CurrencyConverter.convert(
                    amount=notional_quote,
                    from_currency=spec.quote_currency,
                    to_currency=cash_curr,
                    market_quotes=quotes_map,
                )
                total_used_margin += notional_cash * spec.margin_rate

        equity = cash_balance + total_unrealized_cash
        free_margin = max(Decimal("0.0"), equity - total_used_margin)

        balances: list[BrokerBalance] = [
            BrokerBalance(
                currency=cash_curr,
                total=equity,
                available=free_margin,
                locked=total_used_margin,
                updated_at=now,
            )
        ]
        return balances
