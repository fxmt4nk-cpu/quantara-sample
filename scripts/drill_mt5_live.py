"""Live Order Drill for Vantage MetaTrader 5 Adapter."""

import asyncio
import logging
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

from pydantic import SecretStr

from quantara.cerberus.adapters.mt5 import (
    HttpMT5Transport,
    MetaTrader5Adapter,
    MetaTrader5AdapterConfig,
)
from quantara.cerberus.adapters.protocol import BrokerOrderState
from quantara.fortress.types import (
    ApprovedOrderIntent,
    OrderIntent,
    OrderSide,
    OrderType,
    TimeInForce,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("drill_mt5")


async def main() -> None:
    logger.info("Starting live MT5 order drill on VantageMarkets-Demo...")

    transport = HttpMT5Transport(base_url="http://127.0.0.1:8001", timeout=10.0)
    config = MetaTrader5AdapterConfig(
        bridge_url="http://127.0.0.1:8001",
        account_id=10000000,
        password=SecretStr("Rq8#p%h!"),
        server="VantageMarkets-Demo",
        timeout_seconds=10.0,
        magic_number=888999,
    )
    adapter = MetaTrader5Adapter(config=config, transport=transport)

    # 1. Authenticate & Check Balance
    await adapter.ensure_authenticated()
    balances = await adapter.fetch_account_balances()
    logger.info("Account balance: %s", balances)
    assert len(balances) > 0, "No account balance returned"
    assert balances[0].currency == "USD", f"Unexpected currency: {balances[0].currency}"
    logger.info("PASS: Initial balance verified ($%s)", balances[0].total)

    # 2. Check initial open positions
    init_positions = await adapter.fetch_open_positions()
    logger.info("Initial open positions: %d", len(init_positions))

    # 3. Dispatch Micro Test Order (0.01 lot BTCUSD Market Buy)
    now_utc = datetime.now(UTC)
    raw_intent = OrderIntent.create(
        intent_id=uuid4(),
        strategy_id=uuid4(),
        strategy_version="v1.0.0",
        account_id=uuid4(),
        instrument_id=uuid4(),
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Decimal("0.01"),
        limit_price=None,
        time_in_force=TimeInForce.IOC,
        signal_timestamp=now_utc,
        market_state_id="ms_drill_mt5",
        feature_context_version="fc_v1",
        bar_start_ns=1_700_000_000_000_000_000,
    )
    intent = ApprovedOrderIntent.stamp(
        intent=raw_intent,
        evaluation_id=uuid4(),
        policy_version="fortress.v1.0",
    )

    logger.info("Submitting 0.01 BTCUSD BUY order to Vantage MT5...")
    ack = await adapter.submit_order(intent)
    logger.info("Order ACK: %s", ack)

    if ack.state != BrokerOrderState.FILLED:
        logger.error("Order submission failed or rejected: %s", ack)
        await transport.close()
        raise RuntimeError(f"Order not filled: {ack}")

    # Extract ticket ID
    ticket_str = ack.broker_order_id.replace("mt5_ticket_", "")
    ticket_num = int(ticket_str)
    logger.info("PASS: Order FILLED! Vantage Ticket ID: %d", ticket_num)

    # 4. Verify Position in Open Positions
    await asyncio.sleep(1)
    open_positions = await adapter.fetch_open_positions()
    logger.info("Open positions after fill: %d", len(open_positions))
    found = False
    for p in open_positions:
        logger.info(
            "Position: %s qty=%s entry=%s pnl=%s",
            p.symbol,
            p.quantity,
            p.entry_price,
            p.unrealized_pnl,
        )
        if p.symbol == "BTCUSD":
            found = True
    assert found, "BTCUSD position not found in open positions"
    logger.info("PASS: Position confirmed active on Vantage terminal.")

    # 5. Close Position
    logger.info("Closing position ticket %d...", ticket_num)
    close_res = await adapter.close_position(ticket_num)
    logger.info("Close result: %s", close_res)
    assert close_res.get("retcode") in (10009, 10008), f"Close failed: {close_res}"
    logger.info("PASS: Position ticket %d closed successfully on Vantage!", ticket_num)

    # 6. Verify Position List Cleared
    await asyncio.sleep(1)
    final_positions = await adapter.fetch_open_positions()
    logger.info("Final open positions: %d", len(final_positions))
    assert not any(p.symbol == "BTCUSD" for p in final_positions), (
        "BTCUSD position still open after close"
    )
    logger.info("PASS: Position closed cleanly. Full cycle verified.")

    # 7. Final Balances
    final_balances = await adapter.fetch_account_balances()
    logger.info(
        "Final Balance: $%s (Equity: $%s)", final_balances[0].total, final_balances[0].available
    )

    await transport.close()
    logger.info("=== LIVE MT5 ORDER DRILL COMPLETED WITH 100% SUCCESS ===")


if __name__ == "__main__":
    asyncio.run(main())
