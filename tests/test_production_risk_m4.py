"""Tests for Milestone M4: Production Risk Limits & Capital Allocation Ceilings in FORTRESS."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from pydantic import SecretStr

from quantara.chronos.types import DataQualityStatus, MarketState
from quantara.fortress.engine import FortressRiskEngine
from quantara.fortress.kill_switch import KillSwitchManager
from quantara.fortress.types import (
    AccountRiskSnapshot,
    FortressPolicyConfig,
    KillSwitchState,
    OrderIntent,
    OrderSide,
    OrderType,
    RiskDecisionVerdict,
    RiskRejectionReason,
    TimeInForce,
)
from quantara.vault.config import LiveVaultConfig, create_fortress_config_from_vault


def _make_market_state(
    *,
    best_bid: Decimal = Decimal("50000.00"),
    best_ask: Decimal = Decimal("50010.00"),
    data_quality: DataQualityStatus = DataQualityStatus.PRISTINE,
    freshness_ns: int = 10_000_000,
) -> MarketState:
    return MarketState.create(
        instrument_id=UUID("11111111-1111-4111-8111-111111111111"),
        source="ctrader",
        event_timestamp_ns=1_000_000_000,
        received_timestamp_ns=1_000_010_000,
        sequence_number=100,
        best_bid=best_bid,
        best_ask=best_ask,
        best_bid_size=Decimal("10.0"),
        best_ask_size=Decimal("10.0"),
        data_quality=data_quality,
        freshness_ns=freshness_ns,
    )


def _make_intent(
    *,
    quantity: Decimal = Decimal("0.01"),
    limit_price: Decimal | None = Decimal("50005.00"),
    order_type: OrderType = OrderType.LIMIT,
) -> OrderIntent:
    return OrderIntent.create(
        intent_id=uuid4(),
        strategy_id=uuid4(),
        strategy_version="test@1.0",
        account_id=uuid4(),
        instrument_id=UUID("11111111-1111-4111-8111-111111111111"),
        side=OrderSide.BUY,
        order_type=order_type,
        quantity=quantity,
        limit_price=limit_price,
        time_in_force=TimeInForce.GTC,
        signal_timestamp=datetime.now(UTC),
        market_state_id="state_hash_m4",
        feature_context_version="feat.v1",
        bar_start_ns=1_000_000_000,
    )


def test_capital_allocation_ceiling_bounds_snapshot() -> None:
    """Actual broker equity ($100k) remains observable, while authorized baseline is bounded."""
    raw_account = AccountRiskSnapshot(
        equity=Decimal("100000.00"),
        balance=Decimal("100000.00"),
        available_margin=Decimal("80000.00"),
        peak_equity=Decimal("100000.00"),
        daily_starting_equity=Decimal("100000.00"),
        gross_exposure=Decimal("200.00"),
        net_exposure=Decimal("200.00"),
    )
    ceiling = Decimal("1000.00")
    bounded = raw_account.with_allocation_ceiling(ceiling)

    # Observable vs Bounded
    assert raw_account.equity == Decimal("100000.00")
    assert bounded.equity == Decimal("1000.00")
    assert bounded.balance == Decimal("1000.00")
    assert bounded.available_margin == Decimal("1000.00")
    assert bounded.peak_equity == Decimal("1000.00")
    assert bounded.gross_exposure == Decimal("200.00")


def test_capital_allocation_ceiling_rejects_exceeding_order() -> None:
    """Order pushing gross exposure past allocation ceiling is rejected."""
    config = FortressPolicyConfig(
        capital_allocation_ceiling=Decimal("1000.00"),
        max_order_notional=Decimal("2000.00"),
        max_gross_exposure=Decimal("5000.00"),
    )
    engine = FortressRiskEngine(config=config)
    # Current exposure $600, order is 0.01 * 50005 = $500.05 -> new exposure $1100.05 > $1000
    account = AccountRiskSnapshot(
        equity=Decimal("10000.00"),
        balance=Decimal("10000.00"),
        available_margin=Decimal("5000.00"),
        peak_equity=Decimal("10000.00"),
        daily_starting_equity=Decimal("10000.00"),
        gross_exposure=Decimal("600.00"),
        net_exposure=Decimal("600.00"),
    )
    intent = _make_intent(quantity=Decimal("0.01"))  # $500.05
    state = _make_market_state()

    result = engine.evaluate_intent(intent, account, state)
    assert result.verdict == RiskDecisionVerdict.REJECT
    assert result.reason == RiskRejectionReason.CAPITAL_CEILING_EXCEEDED
    assert "exceeds capital allocation ceiling" in result.details


def test_hard_drawdown_limit_triggers_emergency_stop() -> None:
    """Loss exceeding 10% of allocation ceiling triggers EMERGENCY_STOP."""
    kill_switch = KillSwitchManager()
    config = FortressPolicyConfig(
        capital_allocation_ceiling=Decimal("1000.00"),
        max_drawdown_pct=Decimal("0.10"),
    )
    engine = FortressRiskEngine(config=config, kill_switch=kill_switch)

    # Account with $110 drawdown on $1,000 ceiling (equity = $890, peak = $1000)
    account = AccountRiskSnapshot(
        equity=Decimal("890.00"),
        balance=Decimal("890.00"),
        available_margin=Decimal("890.00"),
        peak_equity=Decimal("1000.00"),
        daily_starting_equity=Decimal("1000.00"),
        gross_exposure=Decimal("0"),
        net_exposure=Decimal("0"),
    )
    intent = _make_intent(quantity=Decimal("0.001"))  # ~$50
    state = _make_market_state()

    result = engine.evaluate_intent(intent, account, state)
    assert result.verdict == RiskDecisionVerdict.REJECT
    assert result.reason == RiskRejectionReason.MAX_DRAWDOWN_EXCEEDED
    assert "Triggered EMERGENCY_STOP" in result.details

    # Verify KillSwitch is now in EMERGENCY_STOP
    assert kill_switch.current_state == KillSwitchState.EMERGENCY_STOP

    # Subsequent orders are blocked because kill switch is active
    subsequent_result = engine.evaluate_intent(intent, account, state)
    assert subsequent_result.verdict == RiskDecisionVerdict.REJECT
    assert subsequent_result.reason == RiskRejectionReason.KILL_SWITCH_ACTIVE


def test_drawdown_calculated_against_ceiling_for_large_broker_account() -> None:
    """Dollar loss of $110 on a $100k broker account breaches the $1k allocation ceiling."""
    kill_switch = KillSwitchManager()
    config = FortressPolicyConfig(
        capital_allocation_ceiling=Decimal("1000.00"),
        max_drawdown_pct=Decimal("0.10"),
    )
    engine = FortressRiskEngine(config=config, kill_switch=kill_switch)

    # Broker has $100k peak, but dropped by $110 to $99,890
    account = AccountRiskSnapshot(
        equity=Decimal("99890.00"),
        balance=Decimal("99890.00"),
        available_margin=Decimal("50000.00"),
        peak_equity=Decimal("100000.00"),
        daily_starting_equity=Decimal("100000.00"),
        gross_exposure=Decimal("0"),
        net_exposure=Decimal("0"),
    )
    intent = _make_intent(quantity=Decimal("0.001"))
    state = _make_market_state()

    result = engine.evaluate_intent(intent, account, state)
    assert result.verdict == RiskDecisionVerdict.REJECT
    assert result.reason == RiskRejectionReason.MAX_DRAWDOWN_EXCEEDED
    assert kill_switch.current_state == KillSwitchState.EMERGENCY_STOP


def test_max_leverage_ratio_enforcement() -> None:
    """Leverage check enforces ratio against authorized equity."""
    config = FortressPolicyConfig(
        capital_allocation_ceiling=Decimal("5000.00"),
        max_order_notional=Decimal("5000.00"),
        max_gross_exposure=Decimal("5000.00"),
        max_leverage_ratio=Decimal("2.0"),  # max 2x leverage
    )
    engine = FortressRiskEngine(config=config)

    # Account has $1,000 equity. Max exposure allowed at 2.0x is $2,000.
    account = AccountRiskSnapshot(
        equity=Decimal("1000.00"),
        balance=Decimal("1000.00"),
        available_margin=Decimal("1000.00"),
        peak_equity=Decimal("1000.00"),
        daily_starting_equity=Decimal("1000.00"),
        gross_exposure=Decimal("0"),
        net_exposure=Decimal("0"),
    )
    # Order notional: 0.05 * 50005 = $2500.25 -> leverage 2.50x > 2.0x
    intent = _make_intent(quantity=Decimal("0.05"))
    state = _make_market_state()

    result = engine.evaluate_intent(intent, account, state)
    assert result.verdict == RiskDecisionVerdict.REJECT
    assert result.reason == RiskRejectionReason.MAX_LEVERAGE_EXCEEDED
    assert "exceeds maximum allowed 2.00x" in result.details


def test_create_fortress_config_from_vault() -> None:
    """Vault config securely constructs Fortress policy with ceiling and hard stops."""
    vault = LiveVaultConfig(
        ctrader_client_id=SecretStr("client_id_test"),
        ctrader_client_secret=SecretStr("client_secret_test"),
        ctrader_access_token=SecretStr("access_token_test"),
        ctrader_refresh_token=SecretStr("refresh_token_test"),
        telegram_admin_bot_token=SecretStr("admin_bot_token_test"),
        telegram_status_bot_token=SecretStr("status_bot_token_test"),
        authorized_founder_tg_id=SecretStr("123456789"),
        quantara_capital_allocation_ceiling="1000.00",
    )

    policy = create_fortress_config_from_vault(vault)
    assert policy.capital_allocation_ceiling == Decimal("1000.00")
    assert policy.max_order_notional == Decimal("1000.00")
    assert policy.max_gross_exposure == Decimal("1000.00")
    assert policy.max_drawdown_pct == Decimal("0.10")
    assert policy.max_leverage_ratio == Decimal("5.0")

    engine = FortressRiskEngine(config=policy)

    # Compliant order: 0.005 * 50005 = $250.025
    compliant_intent = _make_intent(quantity=Decimal("0.005"))
    account = AccountRiskSnapshot(
        equity=Decimal("1000.00"),
        balance=Decimal("1000.00"),
        available_margin=Decimal("1000.00"),
        peak_equity=Decimal("1000.00"),
        daily_starting_equity=Decimal("1000.00"),
        gross_exposure=Decimal("0"),
        net_exposure=Decimal("0"),
    )
    state = _make_market_state()
    result = engine.evaluate_intent(compliant_intent, account, state)
    assert result.verdict == RiskDecisionVerdict.APPROVE

    # Exceeding order: 0.03 * 50005 = $1500.15 > $1000 ceiling
    exceeding_intent = _make_intent(quantity=Decimal("0.03"))
    exceed_result = engine.evaluate_intent(exceeding_intent, account, state)
    assert exceed_result.verdict == RiskDecisionVerdict.REJECT
    assert exceed_result.reason == RiskRejectionReason.MAX_ORDER_SIZE_EXCEEDED
