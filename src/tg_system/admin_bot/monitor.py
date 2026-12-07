"""Best-effort cross-platform system metrics for the Admin Bot."""

import asyncio
import csv
import io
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
    async def _nvidia_metrics() -> dict[str, Any] | None:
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
        return SystemMonitor._parse_nvidia_output(
            stdout.decode("utf-8", errors="replace")
        )

    @staticmethod
    def _parse_nvidia_output(output: str) -> dict[str, Any] | None:
        """Parse every GPU row and expose both per-device and aggregate metrics."""
        devices: list[dict[str, str]] = []
        try:
            rows = csv.reader(io.StringIO(output))
            for row in rows:
                if not row:
                    continue
                if len(row) != 5:
                    return None
                fields = [part.strip() for part in row]
                devices.append({
                    "name": fields[0],
                    "utilization_percent": fields[1],
                    "vram_total_mib": fields[2],
                    "vram_used_mib": fields[3],
                    "temperature_c": fields[4],
                })
        except csv.Error:
            return None
        if not devices:
            return None

        def numeric(value: str) -> float | None:
            try:
                parsed = float(value)
            except (TypeError, ValueError):
                return None
            return parsed if parsed >= 0 else None

        def maximum(field: str) -> str:
            values = [value for device in devices if (value := numeric(device[field])) is not None]
            return str(max(values)) if values else "N/A"

        def total(field: str) -> str:
            values = [value for device in devices if (value := numeric(device[field])) is not None]
            if len(values) != len(devices):
                return "N/A"
            result = sum(values)
            return str(int(result)) if result.is_integer() else str(result)

        vram_ratios = [
            used * 100.0 / total_value
            for device in devices
            if (used := numeric(device["vram_used_mib"])) is not None
            and (total_value := numeric(device["vram_total_mib"])) is not None
            and total_value > 0
        ]
        return {
            "name": ", ".join(device["name"] for device in devices),
            "utilization_percent": maximum("utilization_percent"),
            "vram_total_mib": total("vram_total_mib"),
            "vram_used_mib": total("vram_used_mib"),
            "temperature_c": maximum("temperature_c"),
            # The maximum per-device ratio avoids hiding one saturated card
            # behind the aggregate VRAM capacity of the whole machine.
            "vram_percent": f"{max(vram_ratios):.1f}" if vram_ratios else "N/A",
            "devices": devices,
        }
