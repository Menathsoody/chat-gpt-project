"""Tests for safe configuration parsing."""

import pytest
from pydantic import ValidationError

from tg_system.core.config import Settings, get_settings


def test_empty_tokens_are_treated_as_unset():
    settings = Settings(_env_file=None, admin_bot_token="   ")
    assert settings.admin_bot_token is None


def test_telegram_proxy_is_normalized():
    settings = Settings(
        _env_file=None,
        telegram_proxy="  http://127.0.0.1:10809  ",
    )
    assert settings.telegram_proxy == "http://127.0.0.1:10809"


@pytest.mark.parametrize(
    "proxy",
    [
        "ftp://proxy.example:8080",
        "http://",
        "http://proxy.example:invalid",
        "http://proxy.example:0",
        "http://proxy.example/path",
        "http://proxy.example?token=value",
        "http://proxy.example/#fragment",
        "http://proxy .example:8080",
    ],
)
def test_invalid_telegram_proxy_urls_are_rejected(proxy):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, telegram_proxy=proxy)


def test_invalid_sqlite_timeout_is_rejected():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, sqlite_busy_timeout_ms=-1)


def test_default_database_path_is_portable():
    settings = Settings(_env_file=None)
    assert settings.database_path.as_posix() == "data/tg_system.sqlite3"


def test_managed_companion_requires_matching_api_host_and_port():
    with pytest.raises(ValidationError, match="host and port must match"):
        Settings(
            _env_file=None,
            companion_server_mode="managed",
            companion_server_host="127.0.0.1",
            companion_server_port=8081,
            companion_api_base_url="http://127.0.0.1:8080",
        )


def test_managed_companion_accepts_matching_api_address():
    settings = Settings(
        _env_file=None,
        companion_server_mode="managed",
        companion_server_host="127.0.0.1",
        companion_server_port=8081,
        companion_api_base_url="http://127.0.0.1:8081",
    )
    assert settings.companion_server_mode == "managed"


def test_non_loopback_external_companion_requires_api_key():
    with pytest.raises(ValidationError, match="API_KEY is required"):
        Settings(_env_file=None, companion_api_base_url="http://model-host:8080")


def test_non_loopback_external_companion_accepts_api_key():
    settings = Settings(
        _env_file=None,
        companion_api_base_url="https://model-host:8080",
        companion_api_key="local-secret",
    )
    assert settings.companion_api_key == "local-secret"


def test_managed_companion_cannot_bind_public_interface_even_with_api_key():
    with pytest.raises(ValidationError, match="must bind to a loopback address"):
        Settings(
            _env_file=None,
            companion_server_mode="managed",
            companion_server_host="0.0.0.0",
            companion_server_port=8080,
            companion_api_base_url="http://0.0.0.0:8080",
            companion_api_key="local-secret",
        )


def test_external_companion_rejects_plain_http_with_api_key():
    with pytest.raises(ValidationError, match="HTTPS is required"):
        Settings(
            _env_file=None,
            companion_api_base_url="http://model-host:8080",
            companion_api_key="local-secret",
        )


def test_loopback_companion_does_not_require_api_key():
    settings = Settings(_env_file=None, companion_api_base_url="http://[::1]:8080")
    assert settings.companion_api_key is None


def test_backup_directory_is_configurable():
    settings = Settings(_env_file=None, backup_directory="custom-backups")
    assert settings.backup_directory.as_posix() == "custom-backups"


def test_supervisor_shutdown_timeout_covers_managed_model_shutdown():
    settings = Settings(_env_file=None)
    assert settings.supervisor_stop_timeout_seconds >= 15


def test_managed_companion_requires_supervisor_timeout_margin():
    with pytest.raises(ValidationError, match="must exceed"):
        Settings(
            _env_file=None,
            companion_server_mode="managed",
            companion_server_host="127.0.0.1",
            companion_server_port=8080,
            companion_api_base_url="http://127.0.0.1:8080",
            companion_server_shutdown_timeout_seconds=15,
            supervisor_stop_timeout_seconds=16,
        )



def test_supervisor_child_does_not_reload_shared_dotenv(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text(
        "TG_SYSTEM_COMPANION_BOT_TOKEN=secret-from-shared-dotenv\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TG_SYSTEM_DISABLE_DOTENV", "1")
    monkeypatch.delenv("TG_SYSTEM_COMPANION_BOT_TOKEN", raising=False)
    get_settings.cache_clear()
    try:
        assert get_settings().companion_bot_token is None
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com",
        "http://",
        "http://example.com:invalid",
        "http://user:password@example.com",
        "http://example.com/path?token=value",
        "http://example.com/api",
        "http://example.com:0",
        "http://example.com/#fragment",
        "http://example .com",
    ],
)
def test_invalid_companion_api_urls_are_rejected(url):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, companion_api_base_url=url)



def test_managed_companion_rejects_https_without_server_tls_configuration():
    with pytest.raises(ValidationError, match="plain HTTP on loopback"):
        Settings(
            _env_file=None,
            companion_server_mode="managed",
            companion_server_host="127.0.0.1",
            companion_server_port=8080,
            companion_api_base_url="https://127.0.0.1:8080",
        )



def test_companion_output_budget_must_fit_inside_context_window():
    with pytest.raises(ValidationError, match="MAX_TOKENS must be smaller"):
        Settings(
            _env_file=None,
            companion_context_size=512,
            companion_max_tokens=512,
        )
