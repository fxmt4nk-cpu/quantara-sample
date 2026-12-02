from decimal import Decimal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from quantara.fortress.types import FortressPolicyConfig

__all__ = ["LiveVaultConfig", "create_fortress_config_from_vault"]


class LiveVaultConfig(BaseSettings):
    """Isolated production credentials store.

    Credentials must be provided via a secure .env.live file with strict permissions
    or injected securely via a secret manager. These are NEVER logged in plain text.
    """

    model_config = SettingsConfigDict(
        env_file=".env.live",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # cTrader Open API Credentials
    ctrader_client_id: SecretStr = Field(..., description="cTrader Open API Client ID")
    ctrader_client_secret: SecretStr = Field(..., description="cTrader Open API Client Secret")
    ctrader_access_token: SecretStr = Field(..., description="Live account OAuth token")
    ctrader_refresh_token: SecretStr = Field(..., description="Live account refresh token")

    # Telegram Control Gateway Credentials
    telegram_admin_bot_token: SecretStr = Field(..., description="Admin bot token")
    telegram_strategy_bot_token: SecretStr | None = Field(
        default=None,
        description="Dedicated Strategy Discovery & Alpha Factory review bot token",
    )
    telegram_status_bot_token: SecretStr = Field(..., description="Status bot token")
    authorized_founder_tg_id: SecretStr = Field(..., description="JAY's Telegram User ID")
    telegram_alerts_channel_id: str | None = Field(
        default=None,
        description="Dedicated Telegram channel ID for position exits and protection alerts",
    )

    # Quantara Allocation Ceiling
    quantara_capital_allocation_ceiling: str = Field(..., description="Hardcoded USD maximum")

    mt5_login: int | None = None
    mt5_password: SecretStr | None = None
    mt5_server: str | None = None
    mt5_bridge_url: str = "http://127.0.0.1:8001"


def create_fortress_config_from_vault(
    vault: LiveVaultConfig,
    *,
    max_drawdown_pct: Decimal = Decimal("0.10"),
    max_leverage_ratio: Decimal = Decimal("5.0"),
) -> FortressPolicyConfig:
    """Construct FortressPolicyConfig binding Capital Allocation Ceiling from Vault."""
    ceiling_dec = Decimal(vault.quantara_capital_allocation_ceiling)
    return FortressPolicyConfig(
        capital_allocation_ceiling=ceiling_dec,
        max_order_notional=ceiling_dec,
        max_gross_exposure=ceiling_dec,
        max_drawdown_pct=max_drawdown_pct,
        max_leverage_ratio=max_leverage_ratio,
    )
