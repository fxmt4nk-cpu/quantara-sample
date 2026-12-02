"""Role-Based Access Control (RBAC) and identity management for Atlas (Phase 7)."""

from __future__ import annotations

import hmac
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID

from fastapi import HTTPException, Security, status
from fastapi.security import APIKeyHeader, APIKeyQuery

__all__ = [
    "AtlasRole",
    "PermissionAction",
    "PermissionResult",
    "AtlasUser",
    "AtlasRBACManager",
    "API_KEY_NAME",
    "api_key_header",
    "api_key_query",
    "get_master_token",
    "verify_founder_token",
]

API_KEY_NAME = "X-Quantara-Key"
api_key_header = APIKeyHeader(name=API_KEY_NAME, auto_error=False)
api_key_query = APIKeyQuery(name="token", auto_error=False)


def get_master_token() -> str:
    """Return configured dashboard master token."""
    return os.environ.get("QUANTARA_DASHBOARD_TOKEN", "CHANGE_ME_DEV_DASHBOARD_TOKEN")


def verify_founder_token(
    header_token: str | None = Security(api_key_header),
    query_token: str | None = Security(api_key_query),
) -> str:
    """Validate dashboard token via constant-time HMAC comparison."""
    master_token = get_master_token()
    token = header_token or query_token
    if not token or not hmac.compare_digest(token.encode(), master_token.encode()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Quantara Sentinel: Unauthorized dashboard access denied.",
            headers={"WWW-Authenticate": "ApiKey"},
        )
    return token


class AtlasRole(StrEnum):
    """Hierarchical least-privilege roles for Atlas operators."""

    SUPER_ADMIN = "super_admin"
    ADMIN = "admin"
    RISK_MANAGER = "risk_manager"
    TRADER = "trader"
    VIEWER = "viewer"


class PermissionAction(StrEnum):
    """Predefined actions protected by RBAC policy."""

    VIEW_GENERAL = "view_general"
    VIEW_STATUS = "view_status"
    VIEW_TRADERS = "view_traders"
    VIEW_ACCOUNTS = "view_accounts"
    VIEW_POSITIONS = "view_positions"
    VIEW_RISK = "view_risk"
    VIEW_PERFORMANCE = "view_performance"
    VIEW_ALERTS = "view_alerts"
    VIEW_AUDIT = "view_audit"
    VIEW_ORDERS = "view_orders"
    SUBMIT_ORDER = "submit_order"
    APPROVE_ORDER = "approve_order"
    REJECT_ORDER = "reject_order"
    EMERGENCY_PAUSE = "emergency_pause"
    EMERGENCY_RESUME = "emergency_resume"
    EMERGENCY_KILL = "emergency_kill"
    MANAGE_USERS = "manage_users"
    TOGGLE_AUTO = "toggle_auto"
    CLOSE_POSITION = "close_position"
    FLATTEN_POSITIONS = "flatten_positions"
    REVIEW_STRATEGY = "review_strategy"
    ENROLL_STRATEGY = "enroll_strategy"
    REJECT_STRATEGY = "reject_strategy"


@dataclass(frozen=True)
class PermissionResult:
    """Outcome of permission evaluation."""

    allowed: bool
    reason: str | None = None


@dataclass
class AtlasUser:
    """Registered operator account in Atlas."""

    user_id: UUID
    telegram_id: str
    username: str | None
    display_name: str
    role: AtlasRole
    allowed_accounts: set[str] | None = None  # None indicates unrestricted account access
    allowed_symbols: set[str] | None = None  # None indicates unrestricted symbols
    is_active: bool = True
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __post_init__(self) -> None:
        self.role = AtlasRole(self.role)
        self.telegram_id = str(self.telegram_id).strip()


class AtlasRBACManager:
    """Enforces server-side authorization, role checking, and user identity revocation."""

    def __init__(self) -> None:
        self._users_by_tg: dict[str, AtlasUser] = {}
        self._users_by_id: dict[UUID, AtlasUser] = {}

    def register_user(self, user: AtlasUser) -> None:
        """Register or update an Atlas user."""
        self._users_by_tg[user.telegram_id] = user
        self._users_by_id[user.user_id] = user

    def revoke_user(self, telegram_id: str) -> bool:
        """Immediately revoke an operator's access."""
        user = self._users_by_tg.get(str(telegram_id).strip())
        if user:
            user.is_active = False
            return True
        return False

    def get_user_by_telegram_id(self, telegram_id: str) -> AtlasUser | None:
        """Retrieve user by Telegram User ID."""
        return self._users_by_tg.get(str(telegram_id).strip())

    def get_user_by_id(self, user_id: UUID) -> AtlasUser | None:
        """Retrieve user by internal user UUID."""
        return self._users_by_id.get(user_id)

    def list_users(self) -> list[AtlasUser]:
        """Return list of registered users."""
        return list(self._users_by_tg.values())

    def check_permission(
        self,
        user: AtlasUser | None,
        action: PermissionAction,
        *,
        target_account: str | None = None,
        target_symbol: str | None = None,
        requester_user_id: UUID | None = None,
        target_trader_id: str | None = None,
    ) -> PermissionResult:
        """Evaluate server-side permission with default-deny semantics."""
        # 1. Unauthenticated or inactive check
        if user is None:
            return PermissionResult(allowed=False, reason="User is not registered")
        if not user.is_active:
            return PermissionResult(allowed=False, reason="User access is revoked")

        # 2. Account & Symbol scope boundaries
        if (
            target_account is not None
            and user.allowed_accounts is not None
            and target_account not in user.allowed_accounts
        ):
            return PermissionResult(
                allowed=False,
                reason=f"Account '{target_account}' is out of authorized scope",
            )
        if (
            target_symbol is not None
            and user.allowed_symbols is not None
            and target_symbol.upper() not in {s.upper() for s in user.allowed_symbols}
        ):
            return PermissionResult(
                allowed=False,
                reason=f"Symbol '{target_symbol}' is out of authorized scope",
            )

        # 3. Super Admin unrestricted (except self-approval)
        if user.role == AtlasRole.SUPER_ADMIN:
            if (
                action == PermissionAction.APPROVE_ORDER
                and requester_user_id is not None
                and requester_user_id == user.user_id
            ):
                return PermissionResult(
                    allowed=False,
                    reason="Self-approval is strictly forbidden",
                )
            return PermissionResult(allowed=True)

        # 4. Self-approval invariant for all roles
        if (
            action == PermissionAction.APPROVE_ORDER
            and requester_user_id is not None
            and requester_user_id == user.user_id
        ):
            return PermissionResult(
                allowed=False,
                reason="Self-approval is strictly forbidden",
            )

        # 5. Role-specific action policies
        if user.role == AtlasRole.ADMIN:
            if action == PermissionAction.EMERGENCY_KILL:
                return PermissionResult(
                    allowed=False,
                    reason="EMERGENCY KILL is restricted to Super Admin",
                )
            return PermissionResult(allowed=True)

        if user.role == AtlasRole.RISK_MANAGER:
            # Risk manager can view everything, approve/reject orders, pause/resume.
            # Cannot execute KILL, manage users, or toggle auto-pilot.
            disallowed = {
                PermissionAction.EMERGENCY_KILL,
                PermissionAction.MANAGE_USERS,
                PermissionAction.TOGGLE_AUTO,
                PermissionAction.ENROLL_STRATEGY,
            }
            if action in disallowed:
                return PermissionResult(
                    allowed=False,
                    reason=f"Action '{action.value}' not allowed for Risk Manager",
                )
            return PermissionResult(allowed=True)

        if user.role == AtlasRole.TRADER:
            # Traders can view general, their own positions/accounts/orders, submit orders.
            # Cannot approve/reject/kill/pause.
            allowed_for_trader = {
                PermissionAction.VIEW_GENERAL,
                PermissionAction.VIEW_STATUS,
                PermissionAction.VIEW_ACCOUNTS,
                PermissionAction.VIEW_POSITIONS,
                PermissionAction.VIEW_ORDERS,
                PermissionAction.SUBMIT_ORDER,
            }
            if action not in allowed_for_trader:
                return PermissionResult(
                    allowed=False,
                    reason=f"Action '{action.value}' not permitted for Trader role",
                )
            # Scope to trader's own identifier if provided
            if target_trader_id is not None and str(target_trader_id) != str(user.telegram_id):
                return PermissionResult(
                    allowed=False,
                    reason="Traders may only view their own trader records",
                )
            return PermissionResult(allowed=True)

        if user.role == AtlasRole.VIEWER:
            allowed_for_viewer = {
                PermissionAction.VIEW_GENERAL,
                PermissionAction.VIEW_STATUS,
                PermissionAction.VIEW_TRADERS,
                PermissionAction.VIEW_ACCOUNTS,
                PermissionAction.VIEW_POSITIONS,
                PermissionAction.VIEW_PERFORMANCE,
            }
            if action in allowed_for_viewer:
                return PermissionResult(allowed=True)
            return PermissionResult(
                allowed=False,
                reason=f"Viewers cannot perform action '{action.value}'",
            )

        # Default Deny
        return PermissionResult(allowed=False, reason="Action denied by default policy")
