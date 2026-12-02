"""Live Paper Trading Orchestrator (Phase 6 M5)."""

import asyncio
import logging
from decimal import Decimal
from uuid import uuid4

from quantara.cerberus.adapters.simulated import SimulatedPaperAdapter
from quantara.chronos.binance import BinanceWebSocketTransport
from quantara.chronos.client import ChronosFeedHandler
from quantara.chronos.features import BarAccumulator
from quantara.chronos.types import NormalizedL1Quote
from quantara.market_data import NormalizedCandle, Timeframe
from quantara.strategies.templates import build_ema_cross_spec
from quantara.trading.pipeline import PaperTradingPipeline

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


class LivePaperOrchestrator:
    def __init__(self, symbol: str = "btcusdt"):
        self.symbol = symbol.upper()
        self.instrument_id = uuid4()

        # 1. Setup CHRONOS
        self.transport = BinanceWebSocketTransport(symbol=symbol)
        self.feed_handler = ChronosFeedHandler(
            instrument_id=self.instrument_id,
            source="binance",
            transport=self.transport,
            feed_url="mock",
        )

        # 2. Setup Bar Accumulator
        self.bar_accum = BarAccumulator(
            instrument_id=self.instrument_id,
            timeframe=Timeframe.M1,
            bar_start_ns=0,
            bar_end_ns=60_000_000_000,
        )

        # 3. Setup Strategy & Pipeline
        ema_spec = build_ema_cross_spec(
            strategy_key="dogfood_ema_cross",
            hypothesis_id=uuid4(),
            hypothesis_lineage_id=uuid4(),
            fast_period=4,
            slow_period=10,
        )

        from quantara.fortress.types import OrderSide

        # Dummy signal fn for testing
        from quantara.trading.pipeline import TradeSignal

        def ema_cross_signal(candles: list[NormalizedCandle]) -> TradeSignal | None:
            logger.info(f"Checking signal for {len(candles)} candles")
            if len(candles) > 2 and len(candles) % 3 == 0:
                entry = candles[-1].close
                sl = entry - Decimal("100.00")
                tp = entry + Decimal("300.00")
                rr = Decimal("3.0")
                return TradeSignal(
                    side=OrderSide.BUY,
                    quantity=Decimal("0.01"),
                    stop_loss=sl,
                    take_profit=tp,
                    risk_reward_ratio=rr,
                    ai_summary="EMA fast crossed slow upward. Volume profile supports breakout.",
                )
            return None

        from quantara.control.gateway import TelegramControlGateway
        from quantara.control.live_transport import LiveTelegramTransport
        from quantara.vault.config import LiveVaultConfig

        self.vault = LiveVaultConfig()

        self.telegram_transport = LiveTelegramTransport(
            self.vault.telegram_admin_bot_token.get_secret_value()
        )
        self.telegram_gateway = TelegramControlGateway(
            authorized_founder_id=self.vault.authorized_founder_tg_id.get_secret_value(),
            admin_chat_id=self.vault.authorized_founder_tg_id.get_secret_value(),
            transport=self.telegram_transport,
            environment="PAPER",
        )

        self.pipeline = PaperTradingPipeline(
            account_id=uuid4(),
            strategy_id="dogfood_ema_cross",
            instrument_id=self.instrument_id,
            symbol=self.symbol,
            adapter=SimulatedPaperAdapter(),
            strategy_spec=ema_spec,
            strategy_signal_fn=ema_cross_signal,
            initial_cash=Decimal("10000.00"),
            telegram_gateway=self.telegram_gateway,
        )

        self.open_trades = []
        for i in range(12):
            self.open_trades.append(
                {
                    "id": str(uuid4())[:8],
                    "symbol": f"COIN{i}USDT",
                    "side": "BUY",
                    "qty": Decimal("0.1"),
                    "entry": Decimal("50000") + i * 10,
                    "pnl": Decimal("50") + i * 5,
                }
            )

        self.running = True

    async def poll_telegram(self):
        offset = None
        from quantara.control.types import ProposalStatus

        while self.running:
            try:
                updates = await self.telegram_transport.get_updates(offset=offset, timeout=30)
                if not updates.get("ok"):
                    continue

                for update in updates.get("result", []):
                    offset = update["update_id"] + 1

                    if "callback_query" in update:
                        query = update["callback_query"]
                        sender_id = str(query["from"]["id"])
                        data = query.get("data", "")

                        logger.info(f"Received callback '{data}' from {sender_id}")

                        if data.startswith("cmd:page:"):
                            page = int(data.split(":")[2])
                            await self.send_current_page(sender_id, page=page)
                            continue
                        elif data.startswith("cmd:close_trade:"):
                            trade_id = data.split(":")[2]
                            self.open_trades = [t for t in self.open_trades if t["id"] != trade_id]
                            await self.telegram_transport.send_message(
                                chat_id=sender_id, text=f"✅ Trade {trade_id} closed."
                            )
                            continue

                        command = self.telegram_gateway.parse_callback(sender_id, data)

                        if command.proposal_id:
                            proposal = self.telegram_gateway.get_proposal(command.proposal_id)
                            if proposal:
                                from quantara.control.types import ControlCommandType

                                msg_text = ""
                                if command.command_type == ControlCommandType.EXECUTE_TRADE:
                                    proposal.status = ProposalStatus.APPROVED
                                    msg_text = "✅ Paper Proposal APPROVED."
                                    # Add to open trades for demo
                                    self.open_trades.append(
                                        {
                                            "id": str(proposal.proposal_id)[:8],
                                            "symbol": proposal.symbol,
                                            "side": proposal.side.value.upper(),
                                            "qty": proposal.quantity,
                                            "entry": proposal.proposed_entry,
                                            "pnl": Decimal("0.00"),
                                        }
                                    )
                                elif command.command_type == ControlCommandType.DENY_TRADE:
                                    proposal.status = ProposalStatus.DENIED
                                    msg_text = "❌ Paper Proposal DENIED."
                                elif command.command_type == ControlCommandType.VIEW_DETAILS:
                                    msg_text = (
                                        f"📊 <b>DETAILS for {proposal.symbol}</b>\n"
                                        f"<b>R:R Ratio:</b> {proposal.risk_reward_ratio}\n"
                                        f"<b>Stop Loss:</b> {proposal.stop_loss}\n"
                                        f"<b>Take Profit:</b> {proposal.take_profit}\n"
                                        f"<b>AI Note:</b> {proposal.ai_summary}\n"
                                        f"<b>Strategy ID:</b> {proposal.strategy_id}\n"
                                    )
                                else:
                                    msg_text = f"Command {command.command_type.value} applied."

                                await self.telegram_transport.send_message(
                                    chat_id=sender_id, text=msg_text
                                )

                    elif "message" in update:
                        msg = update["message"]
                        sender_id = str(msg["from"]["id"])
                        text = msg.get("text", "")
                        if text.startswith("/current"):
                            await self.send_current_page(sender_id, page=1)

            except Exception as e:
                logger.error(f"Telegram polling error: {e}")
                await asyncio.sleep(5)

    async def send_current_page(self, chat_id: str, page: int):
        page_size = 5
        start_idx = (page - 1) * page_size
        end_idx = start_idx + page_size
        trades_page = self.open_trades[start_idx:end_idx]

        total_pnl = sum(t["pnl"] for t in self.open_trades)
        equity = self.pipeline.current_cash + total_pnl

        lines = [
            f"<b>[🧪 PAPER] HOLDINGS (Page {page})</b>",
            f"<b>Equity:</b> ${equity:,.2f} | <b>Total P&L:</b> ${total_pnl:,.2f}",
            "",
        ]

        buttons = []
        for t in trades_page:
            pnl_str = f"${t['pnl']}"
            lines.append(
                f"• <b>{t['id']}</b> {t['side']} {t['qty']} "
                f"{t['symbol']} @ {t['entry']} (P&L: {pnl_str})"
            )
            buttons.append(
                [{"text": f"❌ Close {t['id']}", "callback_data": f"cmd:close_trade:{t['id']}"}]
            )

        nav_buttons = []
        if page > 1:
            nav_buttons.append({"text": "⬅️ Prev", "callback_data": f"cmd:page:{page - 1}"})
        if end_idx < len(self.open_trades):
            nav_buttons.append({"text": "Next ➡️", "callback_data": f"cmd:page:{page + 1}"})

        if nav_buttons:
            buttons.append(nav_buttons)

        await self.telegram_transport.send_message(
            chat_id=chat_id,
            text="\n".join(lines),
            reply_markup={"inline_keyboard": buttons} if buttons else None,
        )

    async def run(self):
        logger.info(f"Starting Live Paper Trading Orchestrator for {self.symbol}...")

        # Start telegram poller in background
        poll_task = asyncio.create_task(self.poll_telegram())

        # Mock connection delay
        await asyncio.sleep(1)

        # Generator for mock binance aggTrade messages
        import json
        import time

        from quantara.chronos.types import StreamMessage

        async def mock_stream_messages():
            price = Decimal("60000.00")
            seq = 0

            # Initial quote
            now_ns = int(time.time() * 1_000_000_000)
            seq += 1
            payload = json.dumps(
                {
                    "type": "quote",
                    "event_time_ns": now_ns,
                    "bid": str(price - Decimal("0.5")),
                    "ask": str(price + Decimal("0.5")),
                    "bid_size": "1.0",
                    "ask_size": "1.0",
                }
            )
            yield StreamMessage(
                source="binance",
                channel="btcusdt",
                sequence=seq,
                received_time_ns=now_ns,
                raw_payload=payload,
            )

            while self.running:
                price += Decimal("5.00")
                now_ns = int(time.time() * 1_000_000_000)
                seq += 1
                payload = json.dumps(
                    {
                        "type": "trade",
                        "trade_id": str(seq),
                        "event_time_ns": now_ns,
                        "price": str(price),
                        "quantity": "0.1",
                        "side": "buy",
                    }
                )
                yield StreamMessage(
                    source="binance",
                    channel="btcusdt",
                    sequence=seq,
                    received_time_ns=now_ns,
                    raw_payload=payload,
                )
                await asyncio.sleep(0.3)

        try:
            async for msg in mock_stream_messages():
                market_state = self.feed_handler.process_raw_message(msg)
                if not market_state:
                    continue

                # Check if bar closed (simplified 1s bars for speed)
                now_ns = market_state.event_timestamp_ns
                if now_ns >= self.bar_accum.bar_end_ns:
                    if self.bar_accum.open is not None:
                        candle = self.bar_accum.to_candle()
                        if candle:
                            logger.info(f"Closed candle: {candle.close} vol: {candle.volume}")

                            # Fire pipeline step
                            quote = NormalizedL1Quote(
                                instrument_id=self.instrument_id,
                                source="binance",
                                sequence=market_state.sequence_number,
                                event_time_ns=market_state.event_timestamp_ns,
                                bid=(
                                    market_state.best_bid
                                    or market_state.last_trade_price
                                    or Decimal("0")
                                ),
                                ask=(
                                    market_state.best_ask
                                    or market_state.last_trade_price
                                    or Decimal("0")
                                ),
                                bid_size=market_state.best_bid_size or Decimal("0"),
                                ask_size=market_state.best_ask_size or Decimal("0"),
                                received_time_ns=market_state.received_timestamp_ns,
                            )
                            report = await self.pipeline.step_candle(candle, quote)
                            if report.signal_emitted:
                                logger.info(
                                    f"Signal Emitted! Risk Verdict: {report.risk_verdict}, "
                                    f"Notes: {report.notes}, Order: {report.order_id}, "
                                    f"Fill Qty: {report.fill_quantity} @ {report.fill_price}"
                                )
                                logger.info(
                                    f"Current Position: {self.pipeline.current_position_qty} "
                                    f"Cash: {self.pipeline.current_cash}"
                                )

                    # Reset accumulator
                    self.bar_accum = BarAccumulator(
                        instrument_id=self.instrument_id,
                        timeframe=Timeframe.M1,
                        bar_start_ns=now_ns,
                        bar_end_ns=now_ns + 1_000_000_000,  # 1 sec bars for speed
                    )

                if market_state.last_trade_price:
                    self.bar_accum.update_trade(
                        price=market_state.last_trade_price,
                        quantity=market_state.last_trade_size or Decimal("0"),
                        timestamp_ns=market_state.event_timestamp_ns,
                    )

        except asyncio.CancelledError:
            pass
        finally:
            self.running = False
            poll_task.cancel()
            await self.feed_handler.stop()


if __name__ == "__main__":
    orch = LivePaperOrchestrator()
    asyncio.run(orch.run())
