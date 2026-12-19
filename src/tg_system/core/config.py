"""Centralized environment-based application configuration."""
import ipaddress
import os
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, PositiveInt, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _is_loopback_host(host: str) -> bool:
    """Return whether a configured API host is an explicit loopback address."""
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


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
    companion_bot_token: str | None = None
    anonymous_bot_token: str | None = None
    captcha_bot_token: str | None = None
    blackjack_bot_token: str | None = None
    telegram_proxy: str | None = None
    database_path: Path = Path("data/tg_system.sqlite3")
    backup_directory: Path = Path("backups")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    sqlite_busy_timeout_ms: int = Field(default=5000, ge=0, le=120000)
    supervisor_poll_interval_seconds: float = Field(default=1.0, gt=0, le=60)
    supervisor_stop_timeout_seconds: float = Field(default=20.0, gt=0, le=300)
    supervisor_restart_limit: int = Field(default=3, ge=0, le=20)
    supervisor_restart_window_seconds: float = Field(default=300.0, gt=0, le=86400)
    supervisor_restart_delay_seconds: float = Field(default=2.0, ge=0, le=300)

    # AI Companion / llama.cpp API settings.
    companion_server_mode: Literal["external", "managed"] = "external"
    companion_server_executable: str = "llama-server"
    companion_model_path: Path | None = None
    companion_server_host: str = "127.0.0.1"
    companion_server_port: int = Field(default=8080, ge=1, le=65535)
    companion_server_gpu_layers: int = Field(default=-1, ge=-1, le=200)
    companion_server_threads: PositiveInt = 6
    companion_server_batch_size: PositiveInt = 512
    companion_server_startup_timeout_seconds: float = Field(default=180.0, gt=0, le=1800)
    companion_server_shutdown_timeout_seconds: float = Field(default=15.0, gt=0, le=120)
    companion_api_base_url: str = "http://127.0.0.1:8080"
    companion_api_key: str | None = None
    companion_model: str = "local-model"
    companion_system_prompt_path: Path = Path("config/companion_system_prompt.txt")
    companion_context_size: PositiveInt = 4096
    companion_max_tokens: PositiveInt = 512
    companion_temperature: float = Field(default=0.7, ge=0, le=2)
    companion_top_p: float = Field(default=0.9, gt=0, le=1)
    companion_request_timeout_seconds: float = Field(default=180.0, gt=0, le=1800)
    companion_max_concurrent_requests: int = Field(default=1, ge=1, le=16)
    companion_queue_maxsize: PositiveInt = 100
    companion_history_scan_limit: PositiveInt = 500

    @field_validator(
        "admin_bot_token", "companion_bot_token",
        "anonymous_bot_token", "captcha_bot_token",
        "blackjack_bot_token", "companion_api_key",
        mode="before",
    )
    @classmethod
    def normalize_optional_token(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("telegram_proxy", mode="before")
    @classmethod
    def validate_telegram_proxy(cls, value: object) -> object:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("Telegram proxy must be a URL string")
        normalized = value.strip()
        if not normalized:
            return None
        try:
            parsed = urlsplit(normalized)
            hostname = parsed.hostname
            port = parsed.port
        except ValueError as exc:
            raise ValueError("Telegram proxy URL is malformed") from exc
        if (
            parsed.scheme not in {"http", "https"}
            or not hostname
            or port == 0
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or any(character.isspace() for character in normalized)
        ):
            raise ValueError(
                "Telegram proxy must be a valid http:// or https:// URL "
                "without a path, query, or fragment"
            )
        return normalized

    @field_validator("companion_api_base_url")
    @classmethod
    def validate_companion_url(cls, value: str) -> str:
        normalized = value.strip().rstrip("/")
        try:
            parsed = urlsplit(normalized)
            hostname = parsed.hostname
            port = parsed.port
        except ValueError as exc:
            raise ValueError("Companion API URL is malformed") from exc
        if (
            parsed.scheme not in {"http", "https"}
            or not hostname
            or parsed.username is not None
            or parsed.password is not None
            or port == 0
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
            or any(character.isspace() for character in normalized)
        ):
            raise ValueError(
                "Companion API URL must be a valid http:// or https:// URL "
                "without embedded credentials, query, or fragment"
            )
        return normalized

    @model_validator(mode="after")
    def validate_managed_server_address(self) -> "Settings":
        parsed = urlsplit(self.companion_api_base_url)
        if self.companion_max_tokens >= self.companion_context_size:
            raise ValueError(
                "COMPANION_MAX_TOKENS must be smaller than COMPANION_CONTEXT_SIZE"
            )
        if self.companion_server_mode == "managed":
            if not _is_loopback_host(self.companion_server_host):
                raise ValueError(
                    "Managed llama-server must bind to a loopback address; use "
                    "external mode with HTTPS for a remote server"
                )
            if parsed.scheme != "http":
                raise ValueError(
                    "Managed llama-server currently uses plain HTTP on loopback; "
                    "set COMPANION_API_BASE_URL to http://"
                )
            actual_port = parsed.port or 80
            address_mismatch = parsed.hostname != self.companion_server_host
            port_mismatch = actual_port != self.companion_server_port
            if address_mismatch or port_mismatch:
                raise ValueError(
                    "In managed mode COMPANION_API_BASE_URL host and port must match "
                    "COMPANION_SERVER_HOST and COMPANION_SERVER_PORT"
                )
            if (
                self.supervisor_stop_timeout_seconds
                < self.companion_server_shutdown_timeout_seconds + 2
            ):
                raise ValueError(
                    "Supervisor stop timeout must exceed the managed llama-server "
                    "shutdown timeout by at least 2 seconds"
                )

        hosts = [parsed.hostname or ""]
        if any(not _is_loopback_host(host) for host in hosts):
            if not self.companion_api_key:
                raise ValueError(
                    "TG_SYSTEM_COMPANION_API_KEY is required when the llama.cpp API "
                    "uses a non-loopback network address"
                )
            if parsed.scheme != "https":
                raise ValueError(
                    "HTTPS is required when the llama.cpp API uses a non-loopback "
                    "network address; do not send bearer keys over plain HTTP"
                )
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return one cached settings instance per process.

    Supervisor-managed child processes set TG_SYSTEM_DISABLE_DOTENV=1 because
    their filtered environment is authoritative and the shared .env file may
    contain secrets belonging to sibling applications.
    """
    if os.getenv("TG_SYSTEM_DISABLE_DOTENV") == "1":
        return Settings(_env_file=None)
    return Settings()
