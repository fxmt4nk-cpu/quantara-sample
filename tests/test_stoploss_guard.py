"""Tests for StoplossGuard and FORTRESS consecutive loss protection."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from quantara.chronos.types import DataQualityStatus, MarketState
from quantara.fortress.engine import FortressRiskEngine
from quantara.fortress.stoploss_guard import StoplossGuard
from quantara.fortress.types import (
    AccountRiskSnapshot,
    FortressPolicyConfig,
    OrderIntent,
    OrderSide,
    OrderType,
    RiskDecisionVerdict,
    RiskRejectionReason,
    TimeInForce,
)


def _make_intent(
    instrument_id: UUID | None = None,
    signal_timestamp: datetime | None = None,
) -> OrderIntent:
    return OrderIntent(
        intent_id=uuid4(),
        strategy_id=uuid4(),
        strategy_version="1.0.0",
        account_id=uuid4(),
        instrument_id=instrument_id or UUID("11111111-1111-4111-8111-111111111111"),
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=Decimal("0.1"),
        limit_price=None,
        time_in_force=TimeInForce.IOC,
        signal_timestamp=signal_timestamp or datetime.now(UTC),
        market_state_id="ms_01",
        feature_context_version="fc_01",
        idempotency_key=f"idem_{uuid4()}",
    )


def _make_market_state(instrument_id: UUID) -> MarketState:
    return MarketState.create(
        instrument_id=instrument_id,
        source="vantage",
        event_timestamp_ns=1_000_000_000,
        received_timestamp_ns=1_000_010_000,
        sequence_number=1,
        best_bid=Decimal("2000.00"),
        best_ask=Decimal("2000.20"),
        best_bid_size=Decimal("10.0"),
        best_ask_size=Decimal("10.0"),
        data_quality=DataQualityStatus.PRISTINE,
        freshness_ns=10_000_000,
    )


def _make_account() -> AccountRiskSnapshot:
    return AccountRiskSnapshot(
        equity=Decimal("5000.00"),
        balance=Decimal("5000.00"),
        available_margin=Decimal("4000.00"),
        peak_equity=Decimal("5000.00"),
        daily_starting_equity=Decimal("5000.00"),
        gross_exposure=Decimal("0.00"),
        net_exposure=Decimal("0.00"),
    )


def test_stoploss_guard_unit_cooldown_trigger() -> None:
    guard = StoplossGuard(max_consecutive_losses=3, window_seconds=7200, cooldown_seconds=14400)
    inst = "EURUSD"
    base_time = datetime(2026, 10, 29, 10, 0, 0, tzinfo=UTC)

    # Loss 1
    assert not guard.record_loss(inst, timestamp=base_time)
    locked, _ = guard.is_locked(inst, now=base_time)
    assert not locked

    # Loss 2 (30 min later)
    assert not guard.record_loss(inst, timestamp=base_time + timedelta(minutes=30))
    locked, _ = guard.is_locked(inst, now=base_time + timedelta(minutes=30))
    assert not locked

    # Loss 3 (60 min later) -> triggers cooldown!
    triggered = guard.record_loss(inst, timestamp=base_time + timedelta(minutes=60))
    assert triggered
    locked, unlock_time = guard.is_locked(inst, now=base_time + timedelta(minutes=60))
    assert locked
    assert unlock_time == base_time + timedelta(minutes=60) + timedelta(seconds=14400)

    # Still locked 2 hours later
    locked, _ = guard.is_locked(inst, now=base_time + timedelta(hours=3))
    assert locked

    # Expired 5 hours after trigger (60m + 4h = 5h from base)
    locked, _ = guard.is_locked(inst, now=base_time + timedelta(hours=6))
    assert not locked


def test_stoploss_guard_win_resets_streak() -> None:
    guard = StoplossGuard(max_consecutive_losses=3, window_seconds=7200, cooldown_seconds=14400)
    inst = "GBPUSD"
    base_time = datetime(2026, 10, 29, 10, 0, 0, tzinfo=UTC)

    guard.record_loss(inst, timestamp=base_time)
    guard.record_loss(inst, timestamp=base_time + timedelta(minutes=10))
    # Win resets streak
    guard.record_win(inst)

    # Next loss should be loss 1, not loss 3
    triggered = guard.record_loss(inst, timestamp=base_time + timedelta(minutes=20))
    assert not triggered
    locked, _ = guard.is_locked(inst, now=base_time + timedelta(minutes=20))
    assert not locked


def test_fortress_engine_blocks_order_when_cooldown_active() -> None:
    config = FortressPolicyConfig(
        enable_stoploss_guard=True,
        stoploss_guard_max_losses=3,
        stoploss_guard_cooldown_seconds=3600,
    )
    engine = FortressRiskEngine(config=config)
    inst_id = UUID("22222222-2222-4222-8222-222222222222")
    mkt = _make_market_state(inst_id)
    acc = _make_account()
    now = datetime(2026, 10, 29, 12, 0, 0, tzinfo=UTC)

    # Order 1 clears fine
    intent = _make_intent(instrument_id=inst_id, signal_timestamp=now)
    res = engine.evaluate_intent(intent, acc, mkt)
    assert res.verdict == RiskDecisionVerdict.APPROVE

    # Simulate 3 consecutive losses
    engine.record_trade_result(inst_id, pnl=Decimal("-25.00"), timestamp=now)
    engine.record_trade_result(inst_id, pnl=Decimal("-15.00"), timestamp=now + timedelta(minutes=5))
    cooldown_hit = engine.record_trade_result(
        inst_id, pnl=Decimal("-30.00"), timestamp=now + timedelta(minutes=10)
    )
    assert cooldown_hit

    # Subsequent order intent for this instrument MUST be rejected
    reject_intent = _make_intent(
        instrument_id=inst_id, signal_timestamp=now + timedelta(minutes=15)
    )
    res2 = engine.evaluate_intent(reject_intent, acc, mkt)
    assert res2.verdict == RiskDecisionVerdict.REJECT
    assert res2.reason == RiskRejectionReason.STOPLOSS_GUARD_COOLDOWN
    assert "StoplossGuard cooldown active" in res2.details

    # Other instruments are unaffected
    other_id = UUID("33333333-3333-4333-8333-333333333333")
    other_mkt = _make_market_state(other_id)
    other_intent = _make_intent(
        instrument_id=other_id, signal_timestamp=now + timedelta(minutes=15)
    )
    res_other = engine.evaluate_intent(other_intent, acc, other_mkt)
    assert res_other.verdict == RiskDecisionVerdict.APPROVE

    # Clear cooldown manually
    engine.clear_cooldown(inst_id)
    res_cleared = engine.evaluate_intent(reject_intent, acc, mkt)
    assert res_cleared.verdict == RiskDecisionVerdict.APPROVE
