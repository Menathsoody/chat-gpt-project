"""Best-effort cross-platform system metrics for the Admin Bot."""

import asyncio
import shutil
import time
from typing import Any

import psutil


class SystemMonitor:
    """Collect available host metrics without inventing unsupported values."""

    def __init__(self) -> None:
        self._boot_time = psutil.boot_time()

    async def snapshot(self) -> dict[str, Any]:
        cpu_percent, memory, partitions = await asyncio.gather(
            asyncio.to_thread(psutil.cpu_percent, 0.2),
            asyncio.to_thread(psutil.virtual_memory),
            asyncio.to_thread(psutil.disk_partitions, all=False),
        )
        disks: list[dict[str, int | str]] = []
        seen: set[str] = set()
        for partition in partitions:
            if partition.mountpoint in seen:
                continue
            seen.add(partition.mountpoint)
            try:
                usage = await asyncio.to_thread(psutil.disk_usage, partition.mountpoint)
            except (PermissionError, OSError):
                continue
            disks.append({
                "mount": partition.mountpoint,
                "free_bytes": usage.free,
                "total_bytes": usage.total,
            })

        temperatures: dict[str, float] | None = None
        try:
            sensor_groups = await asyncio.to_thread(psutil.sensors_temperatures)
            values = [
                sensor.current
                for sensors in sensor_groups.values()
                for sensor in sensors
                if sensor.current is not None
            ]
            if values:
                temperatures = {"available_max_c": max(values)}
        except (AttributeError, NotImplementedError, OSError):
            pass

        gpu = await self._nvidia_metrics()
        return {
            "cpu_percent": cpu_percent,
            "ram_total_bytes": memory.total,
            "ram_available_bytes": memory.available,
            "ram_percent": memory.percent,
            "disks": disks,
            "cpu_temperature": temperatures,
            "gpu": gpu,
            "uptime_seconds": max(0, int(time.time() - self._boot_time)),
        }

    @staticmethod
    async def _nvidia_metrics() -> dict[str, str] | None:
        executable = shutil.which("nvidia-smi")
        if executable is None:
            return None
        command = [
            executable,
            "--query-gpu=name,utilization.gpu,memory.total,memory.used,temperature.gpu",
            "--format=csv,noheader,nounits",
        ]
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError:
            return None

        try:
            stdout, _ = await asyncio.wait_for(process.communicate(), timeout=3)
        except TimeoutError:
            try:
                process.kill()
            except ProcessLookupError:
                # The command may exit between the timeout and the kill attempt.
                pass
            await process.wait()
            return None
        except asyncio.CancelledError:
            # Do not leave nvidia-smi running if the Admin Bot is shutting down.
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await asyncio.shield(process.wait())
            raise
        except OSError:
            return None

        if process.returncode != 0:
            return None
        line = stdout.decode("utf-8", errors="replace").strip().splitlines()
        if not line:
            return None
        fields = [part.strip() for part in line[0].split(",")]
        if len(fields) != 5:
            return None
        return {
            "name": fields[0],
            "utilization_percent": fields[1],
            "vram_total_mib": fields[2],
            "vram_used_mib": fields[3],
            "temperature_c": fields[4],
        }
