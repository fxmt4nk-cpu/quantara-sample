"""Quantara Account Isolation & Dual-Track Multi-Tenancy Architecture (v2.1).

Exports canonical account models, registries, isolation guards, and lifecycle managers.
"""

from quantara.accounts.isolation import (
    AccountIsolationGuard,
    AccountIsolationViolationError,
    AccountPolicyMismatchError,
    AccountStateHaltedError,
)
from quantara.accounts.lifecycle import (
    FundedAccountLifecycleManager,
    PropLifecycleEvent,
    PropLifecycleState,
)
from quantara.accounts.models import (
    AccountFinancialState,
    AccountProfile,
    AccountRuleProfile,
    AccountStatus,
    AccountType,
    DrawdownType,
)
from quantara.accounts.reconciliation import (
    AccountReconciliationReport,
    AccountReconciler,
    ReconciliationDiscrepancy,
)
from quantara.accounts.registry import (
    PAPER_PRIMARY_ID,
    PERSONAL_VANTAGE_ID,
    PROP_5000_ID,
    AccountRegistry,
    create_default_personal_rule_profile,
    create_default_prop_rule_profile,
    get_account_registry,
)

__all__ = [
    "AccountType",
    "AccountStatus",
    "DrawdownType",
    "AccountRuleProfile",
    "AccountFinancialState",
    "AccountProfile",
    "AccountRegistry",
    "get_account_registry",
    "PERSONAL_VANTAGE_ID",
    "PROP_5000_ID",
    "PAPER_PRIMARY_ID",
    "create_default_prop_rule_profile",
    "create_default_personal_rule_profile",
    "AccountIsolationGuard",
    "AccountIsolationViolationError",
    "AccountPolicyMismatchError",
    "AccountStateHaltedError",
    "PropLifecycleState",
    "PropLifecycleEvent",
    "FundedAccountLifecycleManager",
    "ReconciliationDiscrepancy",
    "AccountReconciliationReport",
    "AccountReconciler",
]
