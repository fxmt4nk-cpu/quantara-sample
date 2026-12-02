"""Unit tests for FORTRESS-PROP dedicated prop firm risk engine (Quantara v2.1)."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4
import pytest

from quantara.accounts.models import AccountRuleProfile, DrawdownType
from quantara.accounts.registry import create_default_prop_rule_profile
from quantara.chronos.types import DataQualityStatus, MarketState
from quantara.fortress.kill_switch import KillSwitchManager
from quantara.fortress.prop_policy import FortressPropEngine, FortressPropPolicyConfig
from quantara.fortress.types import (
    AccountRiskSnapshot,
    KillSwitchState,
    OrderIntent,
    OrderSide,
    OrderType,
    RiskDecisionVerdict,
    RiskRejectionReason,
    TimeInForce,
)


def _make_market_state(price: str = "1.10000", freshness_ns: int = 10_000_000) -> MarketState:
    p = Decimal(price)
    return MarketState.create(
        instrument_id=UUID("11111111-1111-4111-8111-111111111111"),
        source="vantage_mt5",
        event_timestamp_ns=1_000_000_000,
        received_timestamp_ns=1_000_010_000,
        sequence_number=100,
        best_bid=p,
        best_ask=p + Decimal("0.00010"),
        best_bid_size=Decimal("1000000"),
        best_ask_size=Decimal("1000000"),
        data_quality=DataQualityStatus.PRISTINE,
        freshness_ns=freshness_ns,
    )


def _make_intent(account_id: UUID, timestamp: datetime | None = None) -> OrderIntent:
    ts = timestamp or datetime.now(UTC)
    return OrderIntent(
        intent_id=uuid4(),
        strategy_id=uuid4(),
        strategy_version="1.0.0",
        account_id=account_id,
        instrument_id=uuid4(),
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Decimal("0.10"),
        limit_price=Decimal("1.10000"),
        time_in_force=TimeInForce.GTC,
        signal_timestamp=ts,
        market_state_id="state_mock_01",
        feature_context_version="ctx_v1",
        idempotency_key=f"idemp_{uuid4()}",
    )


def test_fortress_prop_approves_safe_intent() -> None:
    acc_id = uuid4()
    rule_profile = create_default_prop_rule_profile(acc_id, nominal_size=Decimal("5000.00"))
    engine = FortressPropEngine(rule_profile=rule_profile)

    now = datetime.now(UTC)
    market = _make_market_state()
    intent = _make_intent(acc_id, timestamp=now)
    account = AccountRiskSnapshot(
        equity=Decimal("5050.00"),
        balance=Decimal("5000.00"),
        available_margin=Decimal("4500.00"),
        peak_equity=Decimal("5050.00"),
        daily_starting_equity=Decimal("5000.00"),
        gross_exposure=Decimal("10000.00"),
        net_exposure=Decimal("10000.00"),
    )

    result = engine.evaluate_prop_intent(intent, account, market)
    assert result.verdict == RiskDecisionVerdict.APPROVE
    assert result.approved_intent is not None
    assert result.approved_intent.intent.intent_id == intent.intent_id


def test_fortress_prop_rejects_on_internal_daily_loss_buffer() -> None:
    acc_id = uuid4()
    rule_profile = create_default_prop_rule_profile(acc_id, nominal_size=Decimal("5000.00"))
    # Internal daily loss buffer is $125.00
    engine = FortressPropEngine(rule_profile=rule_profile)

    now = datetime.now(UTC)
    market = _make_market_state()
    intent = _make_intent(acc_id, timestamp=now)
    # Starting equity $5,000, current equity $4,870 -> $130 loss (> $125 buffer)
    account = AccountRiskSnapshot(
        equity=Decimal("4870.00"),
        balance=Decimal("4870.00"),
        available_margin=Decimal("4500.00"),
        peak_equity=Decimal("5000.00"),
        daily_starting_equity=Decimal("5000.00"),
        gross_exposure=Decimal("0.00"),
        net_exposure=Decimal("0.00"),
    )

    result = engine.evaluate_prop_intent(intent, account, market)
    assert result.verdict == RiskDecisionVerdict.REJECT
    assert result.reason == RiskRejectionReason.DAILY_LOSS_EXCEEDED
    assert "Daily loss" in result.details


def test_fortress_prop_rejects_on_max_drawdown_buffer() -> None:
    acc_id = uuid4()
    rule_profile = create_default_prop_rule_profile(acc_id, nominal_size=Decimal("5000.00"))
    # Internal max DD buffer is $250.00
    engine = FortressPropEngine(rule_profile=rule_profile)

    now = datetime.now(UTC)
    market = _make_market_state()
    intent = _make_intent(acc_id, timestamp=now)
    # Nominal $5,000, current equity $4,740 -> $260 drawdown (> $250 buffer)
    account = AccountRiskSnapshot(
        equity=Decimal("4740.00"),
        balance=Decimal("4740.00"),
        available_margin=Decimal("4500.00"),
        peak_equity=Decimal("5000.00"),
        daily_starting_equity=Decimal("4760.00"), # Daily loss is only $20
        gross_exposure=Decimal("0.00"),
        net_exposure=Decimal("0.00"),
    )

    result = engine.evaluate_prop_intent(intent, account, market)
    assert result.verdict == RiskDecisionVerdict.REJECT
    assert result.reason == RiskRejectionReason.MAX_DRAWDOWN_EXCEEDED
    assert "drawdown" in result.details.lower()


def test_fortress_prop_rejects_during_news_blackout() -> None:
    acc_id = uuid4()
    rule_profile = create_default_prop_rule_profile(acc_id, nominal_size=Decimal("5000.00"))
    assert rule_profile.allow_news_trading is False
    engine = FortressPropEngine(rule_profile=rule_profile)

    now = datetime.now(UTC)
    market = _make_market_state()
    intent = _make_intent(acc_id, timestamp=now)
    account = AccountRiskSnapshot(
        equity=Decimal("5000.00"),
        balance=Decimal("5000.00"),
        available_margin=Decimal("4500.00"),
        peak_equity=Decimal("5000.00"),
        daily_starting_equity=Decimal("5000.00"),
        gross_exposure=Decimal("0.00"),
        net_exposure=Decimal("0.00"),
    )

    result = engine.evaluate_prop_intent(intent, account, market, is_news_blackout=True)
    assert result.verdict == RiskDecisionVerdict.REJECT
    assert "news" in result.details.lower()


def test_fortress_prop_rejects_on_aggregate_open_risk_ceiling() -> None:
    acc_id = uuid4()
    rule_profile = create_default_prop_rule_profile(acc_id, nominal_size=Decimal("5000.00"))
    engine = FortressPropEngine(rule_profile=rule_profile)

    now = datetime.now(UTC)
    market = _make_market_state()
    intent = _make_intent(acc_id, timestamp=now)
    account = AccountRiskSnapshot(
        equity=Decimal("5000.00"),
        balance=Decimal("5000.00"),
        available_margin=Decimal("4500.00"),
        peak_equity=Decimal("5000.00"),
        daily_starting_equity=Decimal("5000.00"),
        gross_exposure=Decimal("0.00"),
        net_exposure=Decimal("0.00"),
    )

    # Current open risk is already $80.00, and this trade adds $25.00 -> $105.00 (> $100 ceiling)
    result = engine.evaluate_prop_intent(
        intent, account, market, current_aggregate_open_risk=Decimal("80.00")
    )
    assert result.verdict == RiskDecisionVerdict.REJECT
    assert result.reason == RiskRejectionReason.MAX_EXPOSURE_EXCEEDED
