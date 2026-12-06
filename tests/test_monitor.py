"""Tests for best-effort system monitoring subprocess cleanup."""

import asyncio

import pytest

from tg_system.admin_bot import monitor


class _TimedOutProcess:
    returncode = None

    async def communicate(self):
        raise TimeoutError

    def kill(self):
        raise ProcessLookupError

    async def wait(self):
        self.returncode = -9
        return self.returncode


class _BlockedProcess:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.killed = False
        self.returncode = None

    async def communicate(self):
        self.started.set()
        await asyncio.Event().wait()

    def kill(self):
        self.killed = True
        self.returncode = -9

    async def wait(self):
        return self.returncode


@pytest.mark.asyncio
async def test_nvidia_timeout_handles_process_exit_race(monkeypatch):
    process = _TimedOutProcess()
    monkeypatch.setattr(monitor.shutil, "which", lambda _: "/usr/bin/nvidia-smi")

    async def create_process(*args, **kwargs):
        return process

    monkeypatch.setattr(monitor.asyncio, "create_subprocess_exec", create_process)

    assert await monitor.SystemMonitor._nvidia_metrics() is None
    assert process.returncode == -9


@pytest.mark.asyncio
async def test_nvidia_metrics_cancellation_kills_child_process(monkeypatch):
    process = _BlockedProcess()
    monkeypatch.setattr(monitor.shutil, "which", lambda _: "/usr/bin/nvidia-smi")

    async def create_process(*args, **kwargs):
        return process

    monkeypatch.setattr(monitor.asyncio, "create_subprocess_exec", create_process)

    task = asyncio.create_task(monitor.SystemMonitor._nvidia_metrics())
    await asyncio.wait_for(process.started.wait(), timeout=1)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert process.killed
