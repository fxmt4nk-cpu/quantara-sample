from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from quantara.control.gateway import (
    ProposalExpiredError,
    TelegramControlGateway,
    UnauthorizedFounderError,
)
from quantara.control.types import OrderSide, OrderType, TradeProposal
from quantara.fortress.engine import FortressRiskEngine
from quantara.fortress.kill_switch import KillSwitchManager
from quantara.fortress.types import AccountRiskSnapshot, FortressPolicyConfig, KillSwitchState


@pytest.mark.anyio
class TestLiveReadinessM5Drills:
    """M5: Live Readiness Gates & Drills."""

    async def test_drill_1_fake_drawdown_triggers_emergency_stop(self) -> None:
        """Drill 1: -10% equity drop must immediately engage EMERGENCY_STOP."""
        ks = KillSwitchManager()
        # Hardcap 10%
        config = FortressPolicyConfig(max_drawdown_pct=Decimal("0.10"))
        engine = FortressRiskEngine(config=config, kill_switch=ks)

        # 11% drawdown
        snapshot = AccountRiskSnapshot(
            equity=Decimal("890"),
            balance=Decimal("1000"),
            available_margin=Decimal("890"),
            peak_equity=Decimal("1000"),
            daily_starting_equity=Decimal("1000"),
            gross_exposure=Decimal("0"),
            net_exposure=Decimal("0"),
        )

        import time

        from quantara.chronos.types import MarketState
        from quantara.fortress.types import OrderIntent, OrderSide, OrderType, TimeInForce

        intent = OrderIntent.create(
            intent_id=uuid4(),
            strategy_id=uuid4(),
            strategy_version="v1",
            account_id=uuid4(),
            instrument_id=uuid4(),
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("1"),
            limit_price=None,
            time_in_force=TimeInForce.IOC,
            signal_timestamp=datetime.now(UTC),
            market_state_id="mock",
            feature_context_version="mock",
            bar_start_ns=0,
        )

        ms = MarketState.create(
            instrument_id=uuid4(),
            source="mock",
            event_timestamp_ns=time.time_ns(),
            received_timestamp_ns=time.time_ns(),
            sequence_number=1,
            best_bid=Decimal("1.000"),
            best_ask=Decimal("1.001"),
            best_bid_size=Decimal("1"),
            best_ask_size=Decimal("1"),
        )
        engine.evaluate_intent(intent, snapshot, ms)
        assert ks.current_state == KillSwitchState.EMERGENCY_STOP

    async def test_drill_2_spoofed_telegram_callback_rejected(self) -> None:
        """Drill 2: Telegram callbacks from unauthorized IDs are strictly rejected."""
        gateway = TelegramControlGateway(authorized_founder_id="9999")

        with pytest.raises(UnauthorizedFounderError, match="Unauthorized user 1111 denied access"):
            gateway.parse_callback(sender_id="1111", callback_data="cmd:execute_trade:123")

    async def test_drill_3_expired_trade_proposal_rejected(self) -> None:
        """Drill 3: Delayed/expired trade execution requests must be blocked."""
        gateway = TelegramControlGateway(authorized_founder_id="9999")
        pid = uuid4()

        proposal = TradeProposal(
            proposal_id=pid,
            strategy_id=uuid4(),
            strategy_version="v1",
            account_id=uuid4(),
            instrument_id=uuid4(),
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("1"),
            proposed_entry=Decimal("60000"),
            bar_start_ns=0,
            market_state_id="mock",
            feature_context_version="mock",
            # Expired 1 hour ago
            expires_at=datetime.now(UTC) - timedelta(hours=1),
        )
        gateway.register_proposal(proposal)

        with pytest.raises(ProposalExpiredError, match="has expired"):
            gateway.parse_callback(sender_id="9999", callback_data=f"cmd:execute_trade:{pid}")
