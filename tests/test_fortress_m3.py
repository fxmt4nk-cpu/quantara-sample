"""Tests for FORTRESS Deterministic Risk Engine & Kill Switch (Phase 6 M3)."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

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


def _make_market_state(
    *,
    best_bid: Decimal = Decimal("50000.00"),
    best_ask: Decimal = Decimal("50010.00"),
    data_quality: DataQualityStatus = DataQualityStatus.PRISTINE,
    freshness_ns: int = 10_000_000,
) -> MarketState:
    return MarketState.create(
        instrument_id=UUID("11111111-1111-4111-8111-111111111111"),
        source="coinbase",
        event_timestamp_ns=1_000_000_000,
        received_timestamp_ns=1_000_010_000,
        sequence_number=100,
        best_bid=best_bid,
        best_ask=best_ask,
        best_bid_size=Decimal("5.0"),
        best_ask_size=Decimal("5.0"),
        data_quality=data_quality,
        freshness_ns=freshness_ns,
    )


def _make_account(
    *,
    equity: Decimal = Decimal("100000.00"),
    balance: Decimal = Decimal("100000.00"),
    available_margin: Decimal = Decimal("50000.00"),
    peak_equity: Decimal = Decimal("100000.00"),
    daily_starting_equity: Decimal = Decimal("100000.00"),
    gross_exposure: Decimal = Decimal("10000.00"),
    net_exposure: Decimal = Decimal("10000.00"),
) -> AccountRiskSnapshot:
    return AccountRiskSnapshot(
        equity=equity,
        balance=balance,
        available_margin=available_margin,
        peak_equity=peak_equity,
        daily_starting_equity=daily_starting_equity,
        gross_exposure=gross_exposure,
        net_exposure=net_exposure,
    )


def _make_intent(
    *,
    quantity: Decimal = Decimal("0.2"),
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
        market_state_id="state_hash_123",
        feature_context_version="feat.v1",
        bar_start_ns=1_000_000_000,
    )


def test_fortress_approves_valid_intent() -> None:
    engine = FortressRiskEngine()
    intent = _make_intent()
    account = _make_account()
    state = _make_market_state()

    result = engine.evaluate_intent(intent, account, state)
    assert result.verdict == RiskDecisionVerdict.APPROVE
    assert result.approved_intent is not None
    assert result.approved_intent.intent == intent
    assert len(result.approved_intent.fortress_signature) == 64


def test_fortress_rejects_max_drawdown() -> None:
    engine = FortressRiskEngine(config=FortressPolicyConfig(max_drawdown_pct=Decimal("0.10")))
    intent = _make_intent()
    # Drawdown of 15% (peak 100k -> equity 85k)
    account = _make_account(equity=Decimal("85000.00"), peak_equity=Decimal("100000.00"))
    state = _make_market_state()

    result = engine.evaluate_intent(intent, account, state)
    assert result.verdict == RiskDecisionVerdict.REJECT
    assert result.reason == RiskRejectionReason.MAX_DRAWDOWN_EXCEEDED


def test_fortress_rejects_stale_and_degraded_market_data() -> None:
    engine = FortressRiskEngine()
    intent = _make_intent()
    account = _make_account()

    # Degraded quality
    degraded_state = _make_market_state(data_quality=DataQualityStatus.GAP_DETECTED)
    res_deg = engine.evaluate_intent(intent, account, degraded_state)
    assert res_deg.verdict == RiskDecisionVerdict.REJECT
    assert res_deg.reason == RiskRejectionReason.DATA_QUALITY_DEGRADED

    # Stale data
    stale_state = _make_market_state(freshness_ns=5_000_000_000)
    res_stale = engine.evaluate_intent(intent, account, stale_state)
    assert res_stale.verdict == RiskDecisionVerdict.REJECT
    assert res_stale.reason == RiskRejectionReason.STALE_MARKET_DATA


def test_fortress_rejects_fat_finger_price_deviation() -> None:
    # 2% band around mid price (50005.00) -> 55000 is ~10% off
    engine = FortressRiskEngine()
    intent = _make_intent(limit_price=Decimal("55000.00"))
    account = _make_account()
    state = _make_market_state()

    result = engine.evaluate_intent(intent, account, state)
    assert result.verdict == RiskDecisionVerdict.REJECT
    assert result.reason == RiskRejectionReason.PRICE_OUTSIDE_BAND


def test_kill_switch_state_transitions_and_ai_lockout() -> None:
    ks = KillSwitchManager()
    assert ks.current_state == KillSwitchState.NORMAL
    assert ks.allows_new_opening_orders is True

    # Escalate to WARNING
    ks.trigger_escalation(KillSwitchState.WARNING, triggered_by="system_monitor", reason="feed lag")
    assert ks.current_state == KillSwitchState.WARNING
    assert ks.allows_risk_reducing_exits is True
    assert ks.allows_new_opening_orders is False

    # AI lockout: AI cannot escalate or touch kill switch
    with pytest.raises(PermissionError, match="locked out"):
        ks.trigger_escalation(
            KillSwitchState.EMERGENCY_STOP,
            triggered_by="ai_discovery_agent",
            reason="rogue attempt",
        )

    # Founder recovery strictly requires Founder authority
    with pytest.raises(PermissionError, match="Only Founder JAY"):
        ks.founder_override_recovery(
            KillSwitchState.NORMAL,
            authorized_by="random_dev",
            reason="reset",
        )

    # Valid Founder recovery
    event = ks.founder_override_recovery(
        KillSwitchState.NORMAL,
        authorized_by="JAY",
        reason="incident resolved",
    )
    assert event.to_state == KillSwitchState.NORMAL
    assert ks.current_state == KillSwitchState.NORMAL


def test_fortress_brooks_regime_filtering() -> None:
    engine = FortressRiskEngine(config=FortressPolicyConfig(enable_brooks_regime_filter=True))
    account = _make_account()
    state = _make_market_state()

    # 1. Breakout intent in RANGE regime -> REJECT
    intent_breakout = OrderIntent.create(
        intent_id=uuid4(),
        strategy_id=uuid4(),
        strategy_version="test@1.0",
        account_id=uuid4(),
        instrument_id=UUID("11111111-1111-4111-8111-111111111111"),
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Decimal("0.2"),
        limit_price=Decimal("50005.00"),
        time_in_force=TimeInForce.GTC,
        signal_timestamp=datetime.now(UTC),
        market_state_id="state_hash_123",
        feature_context_version="feat.v1",
        bar_start_ns=1_000_000_000,
        strategy_type="trend_breakout",
    )
    engine.update_brooks_regime(UUID("11111111-1111-4111-8111-111111111111"), "range")
    res1 = engine.evaluate_intent(intent_breakout, account, state)
    assert res1.verdict == RiskDecisionVerdict.REJECT
    assert res1.reason == RiskRejectionReason.REGIME_MISMATCH
    assert "RANGE" in res1.details

    # 2. Breakout intent in SPIKE regime -> APPROVE
    engine.update_brooks_regime(UUID("11111111-1111-4111-8111-111111111111"), "spike")
    res2 = engine.evaluate_intent(intent_breakout, account, state)
    assert res2.verdict == RiskDecisionVerdict.APPROVE

    # 3. Mean reversion intent in SPIKE regime -> REJECT
    intent_mean_rev = OrderIntent.create(
        intent_id=uuid4(),
        strategy_id=uuid4(),
        strategy_version="test@1.0",
        account_id=uuid4(),
        instrument_id=UUID("11111111-1111-4111-8111-111111111111"),
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Decimal("0.2"),
        limit_price=Decimal("50005.00"),
        time_in_force=TimeInForce.GTC,
        signal_timestamp=datetime.now(UTC),
        market_state_id="state_hash_123",
        feature_context_version="feat.v1",
        bar_start_ns=1_000_000_000,
        strategy_type="mean_reversion",
    )
    res3 = engine.evaluate_intent(intent_mean_rev, account, state)
    assert res3.verdict == RiskDecisionVerdict.REJECT
    assert res3.reason == RiskRejectionReason.REGIME_MISMATCH
    assert "SPIKE" in res3.details
