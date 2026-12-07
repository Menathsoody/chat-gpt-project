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



def test_nvidia_parser_reads_all_gpus_and_aggregates_peak_metrics():
    result = monitor.SystemMonitor._parse_nvidia_output(
        "NVIDIA GeForce A, 35, 8192, 4096, 55\n"
        "NVIDIA GeForce B, 97, 12288, 11000, 82\n"
    )

    assert result is not None
    assert len(result["devices"]) == 2
    assert result["devices"][1]["name"] == "NVIDIA GeForce B"
    assert result["utilization_percent"] == "97.0"
    assert result["temperature_c"] == "82.0"
    assert result["vram_used_mib"] == "15096"
    assert result["vram_total_mib"] == "20480"
    assert result["vram_percent"] == "89.5"


def test_nvidia_parser_rejects_malformed_rows():
    assert monitor.SystemMonitor._parse_nvidia_output("GPU, 20, 8192\n") is None


def test_nvidia_parser_handles_unavailable_metrics_without_fake_zero():
    result = monitor.SystemMonitor._parse_nvidia_output("GPU, N/A, N/A, N/A, N/A\n")

    assert result is not None
    assert result["utilization_percent"] == "N/A"
    assert result["temperature_c"] == "N/A"
    assert result["vram_percent"] == "N/A"
    assert result["vram_total_mib"] == "N/A"
