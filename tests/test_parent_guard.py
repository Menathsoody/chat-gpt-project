"""Tests for detecting Supervisor loss in managed child processes."""

import asyncio

import psutil
import pytest

from tg_system.core.parent_guard import (
    SupervisorParentGuard,
    run_polling_with_parent_guard,
)


def test_parent_guard_requires_complete_identity(monkeypatch):
    monkeypatch.setenv("TG_SYSTEM_SUPERVISOR_PID", "123")
    monkeypatch.delenv("TG_SYSTEM_SUPERVISOR_CREATE_TIME", raising=False)

    with pytest.raises(RuntimeError, match="incomplete"):
        SupervisorParentGuard.from_environment()


def test_parent_guard_is_disabled_for_manual_bot_launch(monkeypatch):
    monkeypatch.delenv("TG_SYSTEM_SUPERVISOR_PID", raising=False)
    monkeypatch.delenv("TG_SYSTEM_SUPERVISOR_CREATE_TIME", raising=False)

    assert SupervisorParentGuard.from_environment() is None


def test_parent_guard_validates_exact_process_identity(monkeypatch):
    class Parent:
        def __init__(self, pid):
            self.pid = pid

        def create_time(self):
            return 1234.5

        def status(self):
            return "running"

    monkeypatch.setattr("tg_system.core.parent_guard.psutil.Process", Parent)
    guard = SupervisorParentGuard(pid=123, create_time=1234.5)

    assert guard._parent_is_alive()

    replaced = SupervisorParentGuard(pid=123, create_time=9999.0)
    assert not replaced._parent_is_alive()


def test_parent_guard_treats_missing_or_inaccessible_parent_as_dead(monkeypatch):
    def missing_process(_pid):
        raise psutil.NoSuchProcess(_pid)

    monkeypatch.setattr("tg_system.core.parent_guard.psutil.Process", missing_process)
    guard = SupervisorParentGuard(pid=123, create_time=1234.5)

    assert not guard._parent_is_alive()

    def inaccessible_process(_pid):
        raise psutil.AccessDenied(_pid)

    monkeypatch.setattr("tg_system.core.parent_guard.psutil.Process", inaccessible_process)
    assert not guard._parent_is_alive()


@pytest.mark.asyncio
async def test_parent_exit_cancels_polling_and_allows_normal_cleanup(monkeypatch):
    class ImmediateExitGuard:
        pid = 123

        async def wait_for_parent_exit(self):
            return None

    monkeypatch.setattr(
        SupervisorParentGuard,
        "from_environment",
        classmethod(lambda cls: ImmediateExitGuard()),
    )

    class Dispatcher:
        cancelled = False

        async def start_polling(self, _bot, **_kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                self.cancelled = True

    dispatcher = Dispatcher()
    await asyncio.wait_for(
        run_polling_with_parent_guard(dispatcher, object(), allowed_updates=[]),
        timeout=1,
    )

    assert dispatcher.cancelled


@pytest.mark.asyncio
async def test_manual_launch_keeps_regular_polling(monkeypatch):
    monkeypatch.setattr(
        SupervisorParentGuard,
        "from_environment",
        classmethod(lambda cls: None),
    )

    class Dispatcher:
        called = False

        async def start_polling(self, _bot, **kwargs):
            self.called = True
            assert kwargs == {"allowed_updates": []}

    dispatcher = Dispatcher()
    await run_polling_with_parent_guard(dispatcher, object(), allowed_updates=[])

    assert dispatcher.called
