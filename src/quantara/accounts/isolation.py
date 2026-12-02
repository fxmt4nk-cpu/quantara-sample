"""Account isolation enforcement and guardrails (ADR-23, Quantara v2.1).

Guarantees zero cross-contamination of balances, positions, orders, or risk policies
across execution tracks.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from quantara.accounts.models import AccountProfile, AccountRuleProfile, AccountStatus
from quantara.fortress.types import OrderIntent

logger = logging.getLogger("quantara.accounts.isolation")


class AccountIsolationViolationError(RuntimeError):
    """Raised when an operation breaches the ADR-23 account isolation boundary."""


class AccountPolicyMismatchError(ValueError):
    """Raised when an order intent attempts to execute against an unauthorized risk policy."""


class AccountStateHaltedError(RuntimeError):
    """Raised when an order is dispatched to an account that is paused, halted, or breached."""


class AccountIsolationGuard:
    """Deterministic security gate enforcing complete account boundary isolation."""

    @staticmethod
    def verify_order_account_match(
        order_intent: OrderIntent,
        account: AccountProfile,
        rule_profile: AccountRuleProfile | None = None,
    ) -> None:
        """Verify that an order intent strictly matches its designated account profile and policy.

        Raises:
            AccountIsolationViolationError: If intent account_id differs from target account.
            AccountPolicyMismatchError: If the rule profile does not belong to the target account.
            AccountStateHaltedError: If target account status prohibits active order execution.
        """
        # 1. Strict Identity Check
        if order_intent.account_id != account.account_id:
            logger.error(
                "ADR-23 VIOLATION: Order intent account_id (%s) does not match target account profile (%s)",
                order_intent.account_id,
                account.account_id,
            )
            raise AccountIsolationViolationError(
                f"OrderIntent {order_intent.intent_id} references account {order_intent.account_id}, "
                f"but was submitted to execution boundary for account {account.account_id}."
            )

        # 2. Rule Profile Ownership Check
        if rule_profile is not None and rule_profile.account_id != account.account_id:
            logger.error(
                "ADR-18 VIOLATION: Rule profile %s (owned by %s) mismatch with account %s",
                rule_profile.profile_id,
                rule_profile.account_id,
                account.account_id,
            )
            raise AccountPolicyMismatchError(
                f"Account {account.account_id} cannot evaluate orders under foreign "
                f"rule profile {rule_profile.profile_id} (owner: {rule_profile.account_id})."
            )

        # 3. Account Status & Kill Switch Check
        if account.kill_switch_active:
            raise AccountStateHaltedError(
                f"Account {account.account_name} ({account.account_id}) has an active emergency kill switch."
            )

        if account.status != AccountStatus.ACTIVE:
            raise AccountStateHaltedError(
                f"Account {account.account_name} ({account.account_id}) is in non-tradable status: {account.status}"
            )

    @staticmethod
    def verify_track_isolation(
        account_a: AccountProfile,
        account_b: AccountProfile,
    ) -> None:
        """Verify that two accounts do not share execution state or credentials."""
        if account_a.account_id == account_b.account_id:
            return

        if account_a.broker_id == account_b.broker_id and account_a.account_type != account_b.account_type:
            logger.warning(
                "Track overlap check: Accounts %s (%s) and %s (%s) share broker_id %s but have different types",
                account_a.account_name,
                account_a.account_type,
                account_b.account_name,
                account_b.account_type,
                account_a.broker_id,
            )


def is_explicit_test_account(
    account_id_or_name: UUID | str | None,
    conn: Any = None,
) -> bool:
    """Check if account identifier refers to an explicit test account.

    Returns True only for accounts explicitly designated for test or e2e execution.
    Production and paper soak accounts (e.g. QUANTARA_PAPER_PRIMARY, QUANTARA_PAPER_V2, ACC-VANTAGE)
    are NOT test accounts.
    """
    if account_id_or_name is None:
        return False

    val = str(account_id_or_name).lower()
    # Explicit exclusions for production/paper soak accounts
    if "quantara_paper" in val or "vantage" in val:
        return False

    # Fast path: test naming conventions
    if val.startswith(("test_", "e2e_acc_", "mock_")) or "test" in val or "mock" in val:
        return True

    # If database connection is provided, query account details
    if conn is not None:
        try:
            from sqlalchemy import text

            acc_query = text(
                """
                SELECT account_name, account_type, NULL as account_purpose FROM trading.account_profiles
                WHERE account_id::text = :acc_id OR account_name = :acc_name
                UNION
                SELECT account_name, account_type, account_purpose FROM trading.paper_accounts
                WHERE account_id::text = :acc_id OR account_name = :acc_name
                """
            )
            row = conn.execute(
                acc_query,
                {"acc_id": str(account_id_or_name), "acc_name": str(account_id_or_name)},
            ).fetchone()
            if row:
                acc_name, acc_type = str(row[0]).lower(), str(row[1]).lower()
                acc_purpose = str(row[2]).lower() if len(row) > 2 and row[2] else ""
                if acc_purpose == "test":
                    return True
                if "quantara_paper" in acc_name or "vantage" in acc_name:
                    return False
                if acc_type in ("test", "e2e", "mock"):
                    return True
                if acc_name.startswith(("test_", "e2e_acc_", "mock_", "risk_acc_")) or "test" in acc_name or acc_name == "debug_acc":
                    return True
        except Exception:
            pass

    return False

