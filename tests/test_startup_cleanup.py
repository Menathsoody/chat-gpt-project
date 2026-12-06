"""Startup failure cleanup tests for independently launched bots."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from tg_system.admin_bot import __main__ as admin_main
from tg_system.anonymous_bot import __main__ as anonymous_main
from tg_system.captcha_bot import __main__ as captcha_main


class _FakeDatabase:
    def __init__(self, *_args, **_kwargs):
        self.is_open = False
        self.closed = False

    async def open(self):
        self.is_open = True

    async def close(self):
        self.closed = True
        self.is_open = False


class _FakeBotLock:
    def __init__(self, *_args, **_kwargs):
        self.released = False

    async def acquire(self, *, wait=False):
        return None

    def release(self):
        self.released = True


class _FakeActivity:
    def __init__(self, *_args, **_kwargs):
        self.closed = False

    async def recover_stale_sessions(self):
        return 0

    async def close(self):
        self.closed = True


def _raise_invalid_token(**_kwargs):
    raise ValueError("invalid test token")


@pytest.mark.asyncio
async def test_admin_closes_database_if_bot_construction_fails(monkeypatch):
    database = _FakeDatabase()
    lock = _FakeBotLock()
    monkeypatch.setattr(
        admin_main,
        "get_settings",
        lambda: SimpleNamespace(
            admin_bot_token="invalid",
            owner_telegram_id=1,
            log_level="INFO",
            database_path=Path("unused.sqlite3"),
            sqlite_busy_timeout_ms=5000,
        ),
    )
    monkeypatch.setattr(admin_main, "configure_logging", lambda _level: None)
    monkeypatch.setattr(admin_main, "Database", lambda *_args, **_kwargs: database)
    monkeypatch.setattr(admin_main, "BotInstanceLock", lambda *_args, **_kwargs: lock)
    monkeypatch.setattr(admin_main, "Bot", _raise_invalid_token)

    with pytest.raises(ValueError, match="invalid test token"):
        await admin_main._run()

    assert database.closed
    assert lock.released


@pytest.mark.asyncio
async def test_anonymous_closes_database_if_bot_construction_fails(monkeypatch):
    database = _FakeDatabase()
    activity = _FakeActivity()
    monkeypatch.setattr(
        anonymous_main,
        "get_settings",
        lambda: SimpleNamespace(
            anonymous_bot_token="invalid",
            log_level="INFO",
            database_path="unused.sqlite3",
            sqlite_busy_timeout_ms=5000,
        ),
    )
    monkeypatch.setattr(anonymous_main, "configure_logging", lambda _level: None)
    monkeypatch.setattr(anonymous_main, "Database", lambda *_args, **_kwargs: database)
    monkeypatch.setattr(anonymous_main, "BotInstanceLock", _FakeBotLock)
    monkeypatch.setattr(anonymous_main, "ActivityTracker", lambda *_args: activity)
    monkeypatch.setattr(anonymous_main, "Bot", _raise_invalid_token)

    with pytest.raises(ValueError, match="invalid test token"):
        await anonymous_main._run()

    assert activity.closed
    assert database.closed


@pytest.mark.asyncio
async def test_captcha_closes_database_if_bot_construction_fails(monkeypatch):
    database = _FakeDatabase()
    activity = _FakeActivity()
    monkeypatch.setattr(
        captcha_main,
        "get_settings",
        lambda: SimpleNamespace(
            captcha_bot_token="invalid",
            log_level="INFO",
            database_path="unused.sqlite3",
            sqlite_busy_timeout_ms=5000,
        ),
    )
    monkeypatch.setattr(captcha_main, "configure_logging", lambda _level: None)
    monkeypatch.setattr(captcha_main, "Database", lambda *_args, **_kwargs: database)
    monkeypatch.setattr(captcha_main, "BotInstanceLock", _FakeBotLock)
    monkeypatch.setattr(captcha_main, "ActivityTracker", lambda *_args: activity)
    monkeypatch.setattr(captcha_main, "Bot", _raise_invalid_token)

    with pytest.raises(ValueError, match="invalid test token"):
        await captcha_main._run()

    assert activity.closed
    assert database.closed


@pytest.mark.asyncio
async def test_companion_cleanup_attempts_all_resources_after_activity_failure():
    from tg_system.ai_companion import __main__ as companion_main

    closed = []

    class Resource:
        def __init__(self, name, *, fails=False):
            self.name = name
            self.fails = fails

        async def close(self):
            closed.append(self.name)
            if self.fails:
                raise RuntimeError(f"{self.name} close failed")

    class BotResource:
        def __init__(self):
            self.session = Resource("bot")

    class RuntimeResource(Resource):
        async def stop(self):
            closed.append(self.name)

    class DatabaseResource:
        is_open = True

        async def close(self):
            closed.append("database")

    activity = Resource("activity", fails=True)
    service = Resource("service")
    client = Resource("client")
    bot = BotResource()
    runtime = RuntimeResource("runtime")
    database = DatabaseResource()

    with pytest.raises(RuntimeError, match="activity close failed"):
        await companion_main._close_resources(
            activity, service, client, bot, runtime, database
        )

    assert closed == ["activity", "service", "client", "bot", "runtime", "database"]
