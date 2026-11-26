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
    TELEGRAM_CHANNEL_ID: str = ""
    JWT_SECRET_KEY: str = ""
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRE_MINUTES: int = 1440
    TELEGRAM_AUTH_MAX_AGE_SECONDS: int = 300
    CORS_ORIGINS: str = ""
    RATE_LIMIT_AUTH_PER_MINUTE: int = Field(default=20, ge=1)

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

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]

    @property
    def jwt_expire_seconds(self) -> int:
        return int(self.JWT_EXPIRE_MINUTES) * 60


@lru_cache
def get_settings() -> Settings:
    """Return cached settings. Call `clear_settings_cache()` after env changes in tests."""
    return Settings()


def clear_settings_cache() -> None:
    get_settings.cache_clear()
