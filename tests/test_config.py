"""Tests for safe configuration parsing."""
from tg_system.core.config import Settings


def test_empty_tokens_are_treated_as_unset():
    settings = Settings(_env_file=None, admin_bot_token="   ")
    assert settings.admin_bot_token is None


def test_invalid_sqlite_timeout_is_rejected():
    from pydantic import ValidationError
    import pytest

    with pytest.raises(ValidationError):
        Settings(_env_file=None, sqlite_busy_timeout_ms=-1)


def test_default_database_path_is_portable():
    settings = Settings(_env_file=None)
    assert settings.database_path.as_posix() == "data/tg_system.sqlite3"
