"""Verification tests for Phase 7 Milestone M3 (Telegram Architecture B Gateway & Control API)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from quantara.cerberus.gateway import CerberusGateway
from quantara.chronos.types import DataQualityStatus, MarketState
from quantara.control import (
    AlertSeverity,
    ControlCommandType,
    MockTelegramTransport,
    ProposalAlreadyProcessedError,
    ProposalExpiredError,
    ProposalStatus,
    QuantaraControlAPI,
    TelegramAlert,
    TelegramControlGateway,
    TelegramStatusBot,
    TelegramStatusBotConfig,
    TradeProposal,
    UnauthorizedFounderError,
)
from quantara.fortress.engine import FortressRiskEngine
from quantara.fortress.kill_switch import KillSwitchManager
from quantara.fortress.types import (
    AccountRiskSnapshot,
    FortressPolicyConfig,
    KillSwitchState,
    OrderSide,
    OrderType,
)


def _make_dummy_market_state(
    bid: Decimal = Decimal("65000.00"),
    ask: Decimal = Decimal("65001.00"),
    quality: DataQualityStatus = DataQualityStatus.PRISTINE,
) -> MarketState:
    return MarketState(
        market_state_id="ms_test_control_1",
        instrument_id=uuid4(),
        source="test_feed",
        event_timestamp_ns=1_700_000_000_000_000_000,
        received_timestamp_ns=1_700_000_000_000_000_000,
        sequence_number=1,
        best_bid=bid,
        best_ask=ask,
        best_bid_size=Decimal("10.0"),
        best_ask_size=Decimal("10.0"),
        last_trade_price=bid,
        last_trade_size=Decimal("1.0"),
        data_quality=quality,
        freshness_ns=1000,
    )


def _make_dummy_account_snapshot(
    equity: Decimal = Decimal("10000.00"),
    peak_equity: Decimal = Decimal("10000.00"),
    margin: Decimal = Decimal("10000.00"),
) -> AccountRiskSnapshot:
    return AccountRiskSnapshot(
        equity=equity,
        balance=equity,
        available_margin=margin,
        peak_equity=peak_equity,
        daily_starting_equity=equity,
        gross_exposure=Decimal("0.0"),
        net_exposure=Decimal("0.0"),
    )


def test_status_bot_alert_dispatch_and_deduplication() -> None:
    async def _test() -> None:
        transport = MockTelegramTransport()
        config = TelegramStatusBotConfig(dedup_window_seconds=10.0)
        bot = TelegramStatusBot(transport=transport, config=config)

        alert = TelegramAlert(
            severity=AlertSeverity.CRITICAL,
            title="Database Latency Spike",
            message="PostgreSQL response time exceeded 50ms",
            metadata={"latency_ms": 75},
        )

        # 1. First dispatch succeeds
        success1 = await bot.dispatch_alert(alert)
        assert success1 is True
        assert len(transport.sent_messages) == 1
        assert "CRITICAL" in transport.sent_messages[0].text
        assert "latency_ms" in transport.sent_messages[0].text

        # 2. Duplicate dispatch within dedup window is suppressed
        success2 = await bot.dispatch_alert(alert)
        assert success2 is False
        assert len(transport.sent_messages) == 1  # Not sent again

    asyncio.run(_test())


def test_control_gateway_founder_authentication_and_expiry() -> None:
    gateway = TelegramControlGateway(authorized_founder_id="99887766")

    # 1. Unauthorized actor rejected immediately
    with pytest.raises(UnauthorizedFounderError):
        gateway.parse_callback(sender_id="attacker_123", callback_data="cmd:view_status:")

    # 2. Valid proposal creation
    p_id = uuid4()
    proposal = TradeProposal(
        proposal_id=p_id,
        strategy_id=uuid4(),
        strategy_version="v1.0.0",
        account_id=uuid4(),
        instrument_id=uuid4(),
        symbol="BTCUSD",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Decimal("0.10"),
        proposed_entry=Decimal("65000.00"),
        bar_start_ns=1_700_000_000_000_000_000,
        market_state_id="ms_test_1",
        feature_context_version="fc_v1",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    gateway.register_proposal(proposal)

    # 3. Authorized Founder callback parsed successfully
    cmd = gateway.parse_callback(sender_id="99887766", callback_data=f"cmd:execute_trade:{p_id}")
    assert cmd.command_type == ControlCommandType.EXECUTE_TRADE
    assert cmd.proposal_id == p_id
    assert cmd.actor_id == "99887766"

    # 4. Expired proposal rejected
    expired_p_id = uuid4()
    expired_proposal = TradeProposal(
        proposal_id=expired_p_id,
        strategy_id=uuid4(),
        strategy_version="v1.0.0",
        account_id=uuid4(),
        instrument_id=uuid4(),
        symbol="ETHUSD",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Decimal("1.0"),
        proposed_entry=Decimal("3500.00"),
        bar_start_ns=1_700_000_000_000_000_000,
        market_state_id="ms_test_1",
        feature_context_version="fc_v1",
        expires_at=datetime.now(UTC) - timedelta(seconds=10),
    )
    gateway.register_proposal(expired_proposal)

    with pytest.raises(ProposalExpiredError):
        gateway.parse_callback(
            sender_id="99887766", callback_data=f"cmd:execute_trade:{expired_p_id}"
        )


def test_control_api_execute_trade_fresh_fortress_approval() -> None:
    gateway = TelegramControlGateway(authorized_founder_id="99887766")
    kill_switch = KillSwitchManager()
    fortress = FortressRiskEngine(kill_switch=kill_switch)
    cerberus = CerberusGateway()
    control_api = QuantaraControlAPI(
        gateway=gateway,
        fortress=fortress,
        cerberus=cerberus,
        kill_switch=kill_switch,
    )

    p_id = uuid4()
    proposal = TradeProposal(
        proposal_id=p_id,
        strategy_id=uuid4(),
        strategy_version="v1.0.0",
        account_id=uuid4(),
        instrument_id=uuid4(),
        symbol="BTCUSD",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Decimal("0.10"),
        proposed_entry=Decimal("65000.00"),
        bar_start_ns=1_700_000_000_000_000_000,
        market_state_id="ms_test_control_1",
        feature_context_version="fc_v1",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    gateway.register_proposal(proposal)

    cmd = gateway.parse_callback(sender_id="99887766", callback_data=f"cmd:execute_trade:{p_id}")
    market_state = _make_dummy_market_state()
    account = _make_dummy_account_snapshot()

    # Execute trade through Control API
    result = control_api.execute_command(cmd, market_state=market_state, account=account)

    assert result.success is True
    assert result.order_id is not None
    assert proposal.status == ProposalStatus.EXECUTED

    # Replay on already executed proposal is blocked by Gateway
    with pytest.raises(ProposalAlreadyProcessedError):
        gateway.parse_callback(sender_id="99887766", callback_data=f"cmd:execute_trade:{p_id}")


def test_control_api_fresh_risk_rejection_on_drawdown_breach() -> None:
    gateway = TelegramControlGateway(authorized_founder_id="99887766")
    kill_switch = KillSwitchManager()
    fortress = FortressRiskEngine(
        config=FortressPolicyConfig(max_drawdown_pct=Decimal("0.10")),
        kill_switch=kill_switch,
    )
    cerberus = CerberusGateway()
    control_api = QuantaraControlAPI(
        gateway=gateway,
        fortress=fortress,
        cerberus=cerberus,
        kill_switch=kill_switch,
    )

    p_id = uuid4()
    proposal = TradeProposal(
        proposal_id=p_id,
        strategy_id=uuid4(),
        strategy_version="v1.0.0",
        account_id=uuid4(),
        instrument_id=uuid4(),
        symbol="BTCUSD",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Decimal("0.10"),
        proposed_entry=Decimal("65000.00"),
        bar_start_ns=1_700_000_000_000_000_000,
        market_state_id="ms_test_control_1",
        feature_context_version="fc_v1",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    gateway.register_proposal(proposal)

    cmd = gateway.parse_callback(sender_id="99887766", callback_data=f"cmd:execute_trade:{p_id}")

    # Market is pristine, but account suffered a fresh 12% drawdown between proposal and click!
    market_state = _make_dummy_market_state()
    account_breached = _make_dummy_account_snapshot(
        equity=Decimal("8800.00"),  # 12% drawdown from 10,000 peak
        peak_equity=Decimal("10000.00"),
    )

    # Execute trade through Control API -> MUST REJECT due to fresh check!
    result = control_api.execute_command(cmd, market_state=market_state, account=account_breached)

    assert result.success is False
    assert "rejected by FORTRESS" in result.message
    assert proposal.status == ProposalStatus.FAILED_RISK
    assert "max_drawdown_exceeded" in (proposal.rejection_reason or "")
    # Kill switch escalated to EMERGENCY_STOP
    assert kill_switch.current_state == KillSwitchState.EMERGENCY_STOP


def test_control_api_deny_and_emergency_stop() -> None:
    gateway = TelegramControlGateway(authorized_founder_id="99887766")
    kill_switch = KillSwitchManager()
    fortress = FortressRiskEngine(kill_switch=kill_switch)
    cerberus = CerberusGateway()
    control_api = QuantaraControlAPI(
        gateway=gateway,
        fortress=fortress,
        cerberus=cerberus,
        kill_switch=kill_switch,
    )

    # 1. Deny trade
    p_id = uuid4()
    proposal = TradeProposal(
        proposal_id=p_id,
        strategy_id=uuid4(),
        strategy_version="v1.0.0",
        account_id=uuid4(),
        instrument_id=uuid4(),
        symbol="BTCUSD",
        side=OrderSide.SELL,
        order_type=OrderType.MARKET,
        quantity=Decimal("0.50"),
        proposed_entry=Decimal("65000.00"),
        bar_start_ns=1_700_000_000_000_000_000,
        market_state_id="ms_test_control_1",
        feature_context_version="fc_v1",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )
    gateway.register_proposal(proposal)

    deny_cmd = gateway.parse_callback(sender_id="99887766", callback_data=f"cmd:deny_trade:{p_id}")
    deny_res = control_api.execute_command(
        deny_cmd,
        market_state=_make_dummy_market_state(),
        account=_make_dummy_account_snapshot(),
    )
    assert deny_res.success is True
    assert proposal.status == ProposalStatus.DENIED

    # 2. Emergency stop
    stop_cmd = gateway.parse_callback(sender_id="99887766", callback_data="cmd:emergency_stop:")
    stop_res = control_api.execute_command(
        stop_cmd,
        market_state=_make_dummy_market_state(),
        account=_make_dummy_account_snapshot(),
    )
    assert stop_res.success is True
    assert kill_switch.current_state == KillSwitchState.EMERGENCY_STOP
