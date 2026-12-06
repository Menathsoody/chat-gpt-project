"""Centralized environment-based application configuration."""
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, PositiveInt, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Settings shared by application processes.

    Tokens are optional here: each process validates only its own token.
    """

    model_config = SettingsConfigDict(
        env_prefix="TG_SYSTEM_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    owner_telegram_id: PositiveInt | None = None
    admin_bot_token: str | None = None
    blackjack_bot_token: str | None = None
    companion_bot_token: str | None = None
    anonymous_bot_token: str | None = None
    captcha_bot_token: str | None = None
    database_path: Path = Path("data/tg_system.sqlite3")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    sqlite_busy_timeout_ms: int = Field(default=5000, ge=0, le=120000)
    supervisor_poll_interval_seconds: float = Field(default=1.0, gt=0, le=60)
    supervisor_stop_timeout_seconds: float = Field(default=10.0, gt=0, le=300)
    supervisor_restart_limit: int = Field(default=3, ge=0, le=20)
    supervisor_restart_window_seconds: float = Field(default=300.0, gt=0, le=86400)
    supervisor_restart_delay_seconds: float = Field(default=2.0, ge=0, le=300)

    @field_validator(
        "admin_bot_token", "blackjack_bot_token", "companion_bot_token",
        "anonymous_bot_token", "captcha_bot_token", mode="before",
    )
    @classmethod
    def normalize_optional_token(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return one cached settings instance per process."""
    return Settings()
