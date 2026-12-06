"""Tests for Admin Bot system monitoring."""

from types import SimpleNamespace

import pytest

from tg_system.admin_bot.monitor import SystemMonitor


@pytest.mark.asyncio
async def test_system_monitor_reports_available_metrics(monkeypatch) -> None:
    monkeypatch.setattr("tg_system.admin_bot.monitor.psutil.cpu_percent", lambda _interval: 12.5)
    monkeypatch.setattr(
        "tg_system.admin_bot.monitor.psutil.virtual_memory",
        lambda: SimpleNamespace(total=16 * 1024**3, available=8 * 1024**3, percent=50.0),
    )
    monkeypatch.setattr(
        "tg_system.admin_bot.monitor.psutil.disk_partitions",
        lambda **_kwargs: [SimpleNamespace(mountpoint="/")],
    )
    monkeypatch.setattr(
        "tg_system.admin_bot.monitor.psutil.disk_usage",
        lambda _mount: SimpleNamespace(free=100, total=200),
    )
    monkeypatch.setattr(
        "tg_system.admin_bot.monitor.psutil.sensors_temperatures",
        lambda: {"cpu": [SimpleNamespace(current=55.5)]},
        raising=False,
    )
    monkeypatch.setattr("tg_system.admin_bot.monitor.shutil.which", lambda _name: None)

    data = await SystemMonitor().snapshot()

    assert data["cpu_percent"] == 12.5
    assert data["ram_total_bytes"] == 16 * 1024**3
    assert data["ram_available_bytes"] == 8 * 1024**3
    assert data["cpu_temperature"] == {"available_max_c": 55.5}
    assert data["gpu"] is None
    assert data["disks"] == [{"mount": "/", "free_bytes": 100, "total_bytes": 200}]


@pytest.mark.asyncio
async def test_system_monitor_parses_nvidia_smi_output(monkeypatch) -> None:
    class Process:
        returncode = 0

        async def communicate(self):
            return (
                b"NVIDIA GeForce RTX, 42, 8192, 4096, 61\n",
                b"",
            )

    async def create_process(*_args, **_kwargs):
        return Process()

    monkeypatch.setattr("tg_system.admin_bot.monitor.shutil.which", lambda _name: "nvidia-smi")
    monkeypatch.setattr(
        "tg_system.admin_bot.monitor.asyncio.create_subprocess_exec", create_process
    )

    gpu = await SystemMonitor._nvidia_metrics()

    assert gpu == {
        "name": "NVIDIA GeForce RTX",
        "utilization_percent": "42",
        "vram_total_mib": "8192",
        "vram_used_mib": "4096",
        "temperature_c": "61",
    }


@pytest.mark.asyncio
async def test_system_monitor_skips_unavailable_disk_and_temperature_metrics(
    monkeypatch,
) -> None:
    monkeypatch.setattr("tg_system.admin_bot.monitor.psutil.cpu_percent", lambda _interval: 0.0)
    monkeypatch.setattr(
        "tg_system.admin_bot.monitor.psutil.virtual_memory",
        lambda: SimpleNamespace(total=1, available=1, percent=0.0),
    )
    monkeypatch.setattr(
        "tg_system.admin_bot.monitor.psutil.disk_partitions",
        lambda **_kwargs: [SimpleNamespace(mountpoint="/unavailable")],
    )

    def denied(_mount):
        raise PermissionError("not accessible")

    monkeypatch.setattr("tg_system.admin_bot.monitor.psutil.disk_usage", denied)
    monkeypatch.setattr(
        "tg_system.admin_bot.monitor.psutil.sensors_temperatures",
        lambda: (_ for _ in ()).throw(NotImplementedError),
        raising=False,
    )
    monkeypatch.setattr("tg_system.admin_bot.monitor.shutil.which", lambda _name: None)

    data = await SystemMonitor().snapshot()

    assert data["disks"] == []
    assert data["cpu_temperature"] is None
    assert data["gpu"] is None
