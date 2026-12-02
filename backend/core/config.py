"""Application settings loaded from environment variables.

Real secrets are never hardcoded. Required secrets are validated when
Telegram authentication or JWT operations are invoked.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class MissingSecretError(RuntimeError):
    """Raised when a required secret is missing at the point it is used."""


class Settings(BaseSettings):
    """KRYVEX backend settings. Values come from the environment or `.env`."""

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=True,
    )

    DATABASE_URL: str = ""
    TELEGRAM_BOT_TOKEN: str = ""
    TELEGRAM_BOT_USERNAME: str = ""
    TELEGRAM_CHANNEL_ID: str = ""
    TELEGRAM_MINI_APP_SHORT_NAME: str = ""
    MINI_APP_URL: str = ""
    TELEGRAM_WEBHOOK_SECRET: str = ""
    JWT_SECRET_KEY: str = ""
    ADMIN_SESSION_SECRET: str = ""
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRE_MINUTES: int = 1440
    ADMIN_JWT_EXPIRE_MINUTES: int = 480
    TELEGRAM_AUTH_MAX_AGE_SECONDS: int = 300
    CORS_ORIGINS: str = ""
    RATE_LIMIT_AUTH_PER_MINUTE: int = Field(default=20, ge=1)
    RATE_LIMIT_ADMIN_LOGIN_PER_MINUTE: int = Field(default=10, ge=1)
    # TON in-app purchases (all optional). Leave TON_RECEIVER_ADDRESS empty and
    # the shop simply shows "coming soon". The receiver address is public (not a
    # secret); TONCENTER_API_KEY is optional and only raises toncenter rate limits.
    TON_RECEIVER_ADDRESS: str = ""
    TON_NETWORK: str = "mainnet"  # "mainnet" or "testnet"
    TONCENTER_API_KEY: str = ""
    TONCENTER_BASE_URL: str = ""  # override; default depends on TON_NETWORK

    def require_telegram_bot_token(self) -> str:
        token = (self.TELEGRAM_BOT_TOKEN or "").strip()
        if not token:
            raise MissingSecretError(
                "TELEGRAM_BOT_TOKEN is not set. Copy .env.example to .env and "
                "provide the official Telegram bot token before authenticating users."
            )
        return token

    def require_jwt_secret(self) -> str:
        secret = (self.JWT_SECRET_KEY or "").strip()
        if not secret:
            raise MissingSecretError(
                "JWT_SECRET_KEY is not set. Copy .env.example to .env and "
                "provide a long random secret before issuing or verifying tokens."
            )
        return secret

    def require_admin_secret(self) -> str:
        """Prefer ADMIN_SESSION_SECRET when set; otherwise reuse JWT_SECRET_KEY."""
        secret = (self.ADMIN_SESSION_SECRET or "").strip()
        if secret:
            return secret
        return self.require_jwt_secret()

    def telegram_bot_username(self) -> str | None:
        """Return a cleaned bot username, or None. Never invents a username."""
        raw = (self.TELEGRAM_BOT_USERNAME or "").strip().lstrip("@")
        return raw or None

    def mini_app_url(self) -> str | None:
        raw = (self.MINI_APP_URL or "").strip()
        return raw or None

    def require_webhook_secret(self) -> str:
        secret = (self.TELEGRAM_WEBHOOK_SECRET or "").strip()
        if not secret:
            raise MissingSecretError(
                "TELEGRAM_WEBHOOK_SECRET is not set. Configure the webhook secret "
                "before accepting Telegram bot updates."
            )
        return secret

    def ton_receiver_address(self) -> str | None:
        raw = (self.TON_RECEIVER_ADDRESS or "").strip()
        return raw or None

    def ton_network(self) -> str:
        return "testnet" if (self.TON_NETWORK or "").strip().lower() == "testnet" else "mainnet"

    def toncenter_base_url(self) -> str:
        override = (self.TONCENTER_BASE_URL or "").strip().rstrip("/")
        if override:
            return override
        if self.ton_network() == "testnet":
            return "https://testnet.toncenter.com"
        return "https://toncenter.com"

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]

    @property
    def jwt_expire_seconds(self) -> int:
        return int(self.JWT_EXPIRE_MINUTES) * 60

    @property
    def admin_jwt_expire_seconds(self) -> int:
        return int(self.ADMIN_JWT_EXPIRE_MINUTES) * 60


@lru_cache
def get_settings() -> Settings:
    """Return cached settings. Call `clear_settings_cache()` after env changes in tests."""
    return Settings()


def clear_settings_cache() -> None:
    get_settings.cache_clear()
