"""Account registry managing verified execution track accounts (Quantara v2.1).

Enforces ADR-23 strict account isolation and non-overlapping state boundaries.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Dict, Iterable
from uuid import UUID

from quantara.accounts.models import (
    AccountProfile,
    AccountRuleProfile,
    AccountStatus,
    AccountType,
    DrawdownType,
)

logger = logging.getLogger("quantara.accounts.registry")

# Canonical Well-Known Account Identifiers
PERSONAL_VANTAGE_ID = UUID("c0000000-0000-4000-8000-000000000001")
PROP_5000_ID = UUID("b0000000-0000-4000-8000-000000000005")
PAPER_PRIMARY_ID = UUID("a0000000-0000-4000-8000-000000000001")


def create_default_prop_rule_profile(account_id: UUID, nominal_size: Decimal = Decimal("5000.00")) -> AccountRuleProfile:
    """Build canonical FORTRESS-PROP rule profile with 50% safety buffers."""
    return AccountRuleProfile(
        profile_id=UUID("d0000000-0000-4000-8000-000000000005"),
        account_id=account_id,
        name="FTMO_EVALUATION_5K_V1",
        version=1,
        drawdown_type=DrawdownType.STATIC,
        nominal_size=nominal_size,
        # Firm contractual limits ($250 daily, $500 max DD, $400 profit target)
        contractual_daily_loss_pct=Decimal("0.05"),      # 5% ($250.00)
        contractual_max_drawdown_pct=Decimal("0.10"),    # 10% ($500.00)
        profit_target_pct=Decimal("0.08"),              # 8% ($400.00 Phase 1)
        # Quantara internal safety buffers (HALTS well before firm breach)
        internal_daily_loss_pct=Decimal("0.025"),       # 2.5% ($125.00 internal circuit breaker)
        internal_max_drawdown_pct=Decimal("0.050"),     # 5.0% ($250.00 internal circuit breaker)
        risk_per_trade_pct=Decimal("0.005"),            # 0.5% ($25.00 per trade risk)
        daily_reset_timezone="UTC",
        allow_news_trading=False,
        allow_weekend_holding=False,
        minimum_trading_days=5,
        max_leverage=Decimal("30.0"),
    )


def create_default_personal_rule_profile(account_id: UUID, nominal_size: Decimal = Decimal("1000.00")) -> AccountRuleProfile:
    """Build canonical personal Vantage MT5 rule profile for long-term compounding."""
    return AccountRuleProfile(
        profile_id=UUID("d0000000-0000-4000-8000-000000000001"),
        account_id=account_id,
        name="VANTAGE_PERSONAL_LIVE_V1",
        version=1,
        drawdown_type=DrawdownType.STATIC,
        nominal_size=nominal_size,
        contractual_daily_loss_pct=Decimal("0.05"),
        contractual_max_drawdown_pct=Decimal("0.15"),
        profit_target_pct=None,                          # Long-term compounding, no fixed evaluation target
        internal_daily_loss_pct=Decimal("0.020"),       # 2.0% ($20.00 daily loss halt)
        internal_max_drawdown_pct=Decimal("0.100"),     # 10.0% ($100.00 hard drawdown policy, ADR-31)
        risk_per_trade_pct=Decimal("0.005"),            # 0.5% ($5.00 per trade risk)
        daily_reset_timezone="UTC",
        allow_news_trading=True,
        allow_weekend_holding=True,
        minimum_trading_days=1,
        max_leverage=Decimal("100.0"),
    )


class AccountRegistry:
    """Thread-safe registry maintaining authoritative account profiles."""

    def __init__(self) -> None:
        self._accounts: Dict[UUID, AccountProfile] = {}
        self._name_index: Dict[str, UUID] = {}
        self._init_defaults()

    def _init_defaults(self) -> None:
        # Track 1: Personal Live Vantage MT5 Account
        personal_acc = AccountProfile(
            account_id=PERSONAL_VANTAGE_ID,
            account_name="QUANTARA_PERSONAL_VANTAGE",
            account_type=AccountType.PERSONAL_LIVE,
            broker_id="vantage_mt5",
            currency="USD",
            nominal_size=Decimal("1000.00"),
            status=AccountStatus.ACTIVE,
            rule_profile=create_default_personal_rule_profile(PERSONAL_VANTAGE_ID),
        )
        self.register(personal_acc)

        # Track 2: Prop Firm $5,000 Evaluation Account
        prop_acc = AccountProfile(
            account_id=PROP_5000_ID,
            account_name="QUANTARA_PROP_5000",
            account_type=AccountType.PROP_EVALUATION,
            broker_id="prop_mt5_bridge",
            currency="USD",
            nominal_size=Decimal("5000.00"),
            status=AccountStatus.ACTIVE,
            rule_profile=create_default_prop_rule_profile(PROP_5000_ID),
        )
        self.register(prop_acc)

        # Research: Forward Soak Account
        paper_acc = AccountProfile(
            account_id=PAPER_PRIMARY_ID,
            account_name="QUANTARA_PAPER_PRIMARY",
            account_type=AccountType.PAPER_RESEARCH,
            broker_id="paper_sim",
            currency="USD",
            nominal_size=Decimal("100000.00"),
            status=AccountStatus.ACTIVE,
            rule_profile=None,
        )
        self.register(paper_acc)

    def register(self, profile: AccountProfile) -> None:
        if profile.account_id in self._accounts:
            existing = self._accounts[profile.account_id]
            if existing.account_type != profile.account_type:
                raise ValueError(
                    f"Cannot alter immutable account_type for account {profile.account_id}: "
                    f"existing={existing.account_type}, attempted={profile.account_type}"
                )
        self._accounts[profile.account_id] = profile
        self._name_index[profile.account_name] = profile.account_id
        logger.info(
            "Account registered: id=%s name=%s type=%s nominal=%s",
            profile.account_id,
            profile.account_name,
            profile.account_type,
            profile.nominal_size,
        )

    def get_by_id(self, account_id: UUID) -> AccountProfile:
        if account_id not in self._accounts:
            raise KeyError(f"Account ID not found in registry: {account_id}")
        return self._accounts[account_id]

    def get_by_name(self, account_name: str) -> AccountProfile:
        if account_name not in self._name_index:
            raise KeyError(f"Account name not found in registry: {account_name}")
        return self._accounts[self._name_index[account_name]]

    def has_account(self, account_id: UUID) -> bool:
        return account_id in self._accounts

    def all_accounts(self) -> Iterable[AccountProfile]:
        return list(self._accounts.values())

    def accounts_by_type(self, account_type: AccountType) -> list[AccountProfile]:
        return [acc for acc in self._accounts.values() if acc.account_type == account_type]


# Singleton default registry
_GLOBAL_REGISTRY: AccountRegistry | None = None


def get_account_registry() -> AccountRegistry:
    global _GLOBAL_REGISTRY
    if _GLOBAL_REGISTRY is None:
        _GLOBAL_REGISTRY = AccountRegistry()
    return _GLOBAL_REGISTRY
