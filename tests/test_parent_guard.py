"""Tests for detecting Supervisor loss in managed child processes."""

import asyncio

import psutil
import pytest

from tg_system.core.parent_guard import (
    SupervisorParentGuard,
    start_supervisor_parent_guard,
    stop_supervisor_parent_guard,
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

    replaced = SupervisorParentGuard(pid=123, create_time=1234.6)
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


def test_parent_guard_treats_zombie_parent_as_dead(monkeypatch):
    class ZombieParent:
        def create_time(self):
            return 1234.5

        def status(self):
            return psutil.STATUS_ZOMBIE

    monkeypatch.setattr(
        "tg_system.core.parent_guard.psutil.Process",
        lambda _pid: ZombieParent(),
    )
    guard = SupervisorParentGuard(pid=123, create_time=1234.5)

    assert not guard._parent_is_alive()


@pytest.mark.asyncio
async def test_parent_exit_cancels_complete_bot_lifecycle(monkeypatch):
    class ImmediateExitGuard:
        pid = 123

        async def wait_for_parent_exit(self):
            return None

    monkeypatch.setattr(
        SupervisorParentGuard,
        "from_environment",
        classmethod(lambda cls: ImmediateExitGuard()),
    )

    cleaned_up = False

    async def bot_lifecycle():
        nonlocal cleaned_up
        watcher = start_supervisor_parent_guard()
        try:
            await asyncio.Event().wait()
        finally:
            await stop_supervisor_parent_guard(watcher)
            cleaned_up = True

    lifecycle_task = asyncio.create_task(bot_lifecycle())
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(lifecycle_task, timeout=1)

    assert cleaned_up


@pytest.mark.asyncio
async def test_manual_launch_does_not_create_parent_watcher(monkeypatch):
    monkeypatch.setattr(
        SupervisorParentGuard,
        "from_environment",
        classmethod(lambda cls: None),
    )

    assert start_supervisor_parent_guard() is None
    await stop_supervisor_parent_guard(None)
