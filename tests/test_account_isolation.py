"""Unit and regression tests for Quantara v2.1 Account Isolation & Lifecycle Layer."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from quantara.accounts import (
    AccountFinancialState,
    AccountIsolationGuard,
    AccountIsolationViolationError,
    AccountPolicyMismatchError,
    AccountProfile,
    AccountReconciler,
    AccountRegistry,
    AccountStateHaltedError,
    AccountStatus,
    AccountType,
    DrawdownType,
    FundedAccountLifecycleManager,
    PropLifecycleState,
    create_default_personal_rule_profile,
    create_default_prop_rule_profile,
    get_account_registry,
)
from quantara.fortress.types import (
    OrderIntent,
    OrderSide,
    OrderType,
    TimeInForce,
)


def _make_intent(account_id: UUID, quantity: str = "0.10") -> OrderIntent:
    return OrderIntent(
        intent_id=uuid4(),
        strategy_id=uuid4(),
        strategy_version="1.0.0",
        account_id=account_id,
        instrument_id=uuid4(),
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Decimal(quantity),
        limit_price=Decimal("1.10500"),
        time_in_force=TimeInForce.GTC,
        signal_timestamp=datetime.now(UTC),
        market_state_id="state_test_01",
        feature_context_version="ctx_v1",
        idempotency_key=f"idemp_{uuid4()}",
    )


def test_account_rule_profile_exact_dollar_metrics() -> None:
    acc_id = uuid4()
    profile = create_default_prop_rule_profile(acc_id, nominal_size=Decimal("5000.00"))

    assert profile.nominal_size == Decimal("5000.00")
    # Contractual: 5% daily = $250.00, 10% max DD = $500.00, 8% profit = $400.00
    assert profile.contractual_daily_loss_amount == Decimal("250.00")
    assert profile.contractual_max_drawdown_amount == Decimal("500.00")
    assert profile.profit_target_amount == Decimal("400.00")

    # Internal safety buffers: 2.5% daily = $125.00, 5% max DD = $250.00, 0.5% risk = $25.00
    assert profile.internal_daily_loss_amount == Decimal("125.00")
    assert profile.internal_max_drawdown_amount == Decimal("250.00")
    assert profile.risk_per_trade_amount == Decimal("25.00")


def test_registry_initializes_canonical_tracks() -> None:
    registry = AccountRegistry()
    accounts = list(registry.all_accounts())
    assert len(accounts) >= 3

    personal = registry.get_by_name("QUANTARA_PERSONAL_VANTAGE")
    assert personal.account_type == AccountType.PERSONAL_LIVE
    assert personal.broker_id == "vantage_mt5"
    assert personal.nominal_size == Decimal("1000.00")

    prop = registry.get_by_name("QUANTARA_PROP_5000")
    assert prop.account_type == AccountType.PROP_EVALUATION
    assert prop.nominal_size == Decimal("5000.00")
    assert prop.rule_profile is not None


def test_isolation_guard_approves_matching_account_intent() -> None:
    acc_id = uuid4()
    profile = create_default_prop_rule_profile(acc_id)
    acc = AccountProfile(
        account_id=acc_id,
        account_name="TEST_PROP_ACC",
        account_type=AccountType.PROP_EVALUATION,
        broker_id="prop_test",
        currency="USD",
        nominal_size=Decimal("5000.00"),
        rule_profile=profile,
    )
    intent = _make_intent(account_id=acc_id)

    # Must succeed without error
    AccountIsolationGuard.verify_order_account_match(intent, acc, profile)


def test_isolation_guard_rejects_account_mismatch() -> None:
    acc_a_id = uuid4()
    acc_b_id = uuid4()
    acc_b = AccountProfile(
        account_id=acc_b_id,
        account_name="ACC_B",
        account_type=AccountType.PROP_EVALUATION,
        broker_id="prop_test",
        currency="USD",
        nominal_size=Decimal("5000.00"),
    )
    intent_for_a = _make_intent(account_id=acc_a_id)

    with pytest.raises(AccountIsolationViolationError) as exc_info:
        AccountIsolationGuard.verify_order_account_match(intent_for_a, acc_b)
    assert "ADR-23" in str(exc_info.value) or "references account" in str(exc_info.value)


def test_isolation_guard_rejects_foreign_rule_profile() -> None:
    acc_a_id = uuid4()
    acc_b_id = uuid4()
    acc_a = AccountProfile(
        account_id=acc_a_id,
        account_name="ACC_A",
        account_type=AccountType.PROP_EVALUATION,
        broker_id="prop_test",
        currency="USD",
        nominal_size=Decimal("5000.00"),
    )
    foreign_profile = create_default_prop_rule_profile(acc_b_id)
    intent_for_a = _make_intent(account_id=acc_a_id)

    with pytest.raises(AccountPolicyMismatchError):
        AccountIsolationGuard.verify_order_account_match(intent_for_a, acc_a, foreign_profile)


def test_isolation_guard_blocks_halted_account() -> None:
    acc_id = uuid4()
    acc = AccountProfile(
        account_id=acc_id,
        account_name="ACC_HALTED",
        account_type=AccountType.PERSONAL_LIVE,
        broker_id="vantage_mt5",
        currency="USD",
        nominal_size=Decimal("1000.00"),
        status=AccountStatus.HALTED,
    )
    intent = _make_intent(account_id=acc_id)

    with pytest.raises(AccountStateHaltedError):
        AccountIsolationGuard.verify_order_account_match(intent, acc)


def test_funded_lifecycle_manager_advances_and_breaches() -> None:
    acc_id = uuid4()
    rule_profile = create_default_prop_rule_profile(acc_id, nominal_size=Decimal("5000.00"))
    acc = AccountProfile(
        account_id=acc_id,
        account_name="PROP_TEST",
        account_type=AccountType.PROP_EVALUATION,
        broker_id="prop_broker",
        currency="USD",
        nominal_size=Decimal("5000.00"),
        rule_profile=rule_profile,
    )
    manager = FundedAccountLifecycleManager(acc, rule_profile)

    assert manager.current_state == PropLifecycleState.EVALUATION_PHASE_1

    # Normal trading within bounds
    state = manager.evaluate_progress(
        current_equity=Decimal("5150.00"),
        daily_loss_amount=Decimal("20.00"),
        max_drawdown_amount=Decimal("50.00"),
        trading_days=2,
    )
    assert state == PropLifecycleState.EVALUATION_PHASE_1

    # Internal safety buffer breach -> SUSPENDED (daily loss $130 > $125 buffer, but < $250 firm breach)
    state = manager.evaluate_progress(
        current_equity=Decimal("4870.00"),
        daily_loss_amount=Decimal("130.00"),
        max_drawdown_amount=Decimal("130.00"),
        trading_days=3,
    )
    assert state == PropLifecycleState.SUSPENDED
    assert acc.status == AccountStatus.PAUSED

    # Contractual breach -> BREACHED (max DD $550 > $500 contractual limit)
    state = manager.evaluate_progress(
        current_equity=Decimal("4450.00"),
        daily_loss_amount=Decimal("100.00"),
        max_drawdown_amount=Decimal("550.00"),
        trading_days=4,
    )
    assert state == PropLifecycleState.BREACHED
    assert acc.status == AccountStatus.BREACHED
    assert acc.kill_switch_active is True


def test_funded_lifecycle_manager_advances_to_verification_on_target() -> None:
    acc_id = uuid4()
    rule_profile = create_default_prop_rule_profile(acc_id, nominal_size=Decimal("5000.00"))
    acc = AccountProfile(
        account_id=acc_id,
        account_name="PROP_TEST_PASS",
        account_type=AccountType.PROP_EVALUATION,
        broker_id="prop_broker",
        currency="USD",
        nominal_size=Decimal("5000.00"),
        rule_profile=rule_profile,
    )
    manager = FundedAccountLifecycleManager(acc, rule_profile)

    # Profit target reached ($420 > $400) with 5 trading days
    state = manager.evaluate_progress(
        current_equity=Decimal("5420.00"),
        daily_loss_amount=Decimal("0.00"),
        max_drawdown_amount=Decimal("30.00"),
        trading_days=5,
    )
    assert state == PropLifecycleState.VERIFICATION_PHASE_2


def test_account_reconciler_detects_balance_drift_and_phantom_positions() -> None:
    reconciler = AccountReconciler(max_allowed_balance_drift=Decimal("0.05"))
    acc_id = uuid4()

    # Clean case
    clean_report = reconciler.reconcile(
        account_id=acc_id,
        ledger_balance=Decimal("5000.00"),
        broker_balance=Decimal("5000.00"),
        ledger_equity=Decimal("5050.00"),
        broker_equity=Decimal("5050.00"),
        ledger_positions={"EURUSD": Decimal("0.10")},
        broker_positions={"EURUSD": Decimal("0.10")},
    )
    assert clean_report.is_clean is True

    # Drift case: broker has phantom position and balance discrepancy
    drift_report = reconciler.reconcile(
        account_id=acc_id,
        ledger_balance=Decimal("5000.00"),
        broker_balance=Decimal("4900.00"), # $100 drift
        ledger_equity=Decimal("5000.00"),
        broker_equity=Decimal("4900.00"),
        ledger_positions={"EURUSD": Decimal("0.10")},
        broker_positions={"EURUSD": Decimal("0.10"), "XAUUSD": Decimal("0.05")}, # Phantom Gold
    )
    assert drift_report.is_clean is False
    assert len(drift_report.discrepancies) >= 2
    assert any("Balance drift" in d for d in drift_report.discrepancies)
    assert any("Phantom position" in d for d in drift_report.discrepancies)
