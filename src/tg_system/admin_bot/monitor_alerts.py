"""Periodic owner notifications for sustained critical host metrics."""

import asyncio
import logging
import time
from typing import Any

from aiogram import Bot

from tg_system.admin_bot.monitor import SystemMonitor
from tg_system.core.config import Settings

logger = logging.getLogger(__name__)


class CriticalMetricAlerts:
    """Detect sustained critical readings with hysteresis and notification cooldown."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._samples: dict[str, int] = {}
        self._active: set[str] = set()
        self._last_notified: dict[str, float] = {}

    @staticmethod
    def _number(value: Any) -> float | None:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if number >= 0 else None

    def evaluate(
        self, snapshot: dict[str, Any], *, now: float | None = None
    ) -> list[tuple[str, str]]:
        """Return alerts ready to send; missing telemetry never becomes a fake zero."""
        moment = time.monotonic() if now is None else now
        metrics: list[tuple[str, str, float | None, float, str]] = [
            ("cpu", "Загрузка CPU", self._number(snapshot.get("cpu_percent")),
             self._settings.monitor_cpu_percent_threshold, "%"),
            ("ram", "Использование RAM", self._number(snapshot.get("ram_percent")),
             self._settings.monitor_ram_percent_threshold, "%"),
        ]
        temperatures = snapshot.get("cpu_temperature")
        sensor_temp = (
            self._number(temperatures.get("available_max_c"))
            if isinstance(temperatures, dict) else None
        )
        metrics.append((
            "temperature", "Максимальная температура доступного датчика",
            sensor_temp, self._settings.monitor_temperature_c_threshold, " °C",
        ))

        gpu = snapshot.get("gpu")
        if isinstance(gpu, dict):
            metrics.append((
                "gpu_temperature", "Максимальная температура GPU",
                self._number(gpu.get("temperature_c")),
                self._settings.monitor_gpu_temperature_c_threshold, " °C",
            ))
            metrics.append((
                "gpu_utilization", "Максимальная загрузка GPU",
                self._number(gpu.get("utilization_percent")),
                self._settings.monitor_gpu_utilization_percent_threshold, "%",
            ))
            vram_percent = self._number(gpu.get("vram_percent"))
            if vram_percent is None:
                used = self._number(gpu.get("vram_used_mib"))
                total = self._number(gpu.get("vram_total_mib"))
                vram_percent = (
                    used * 100.0 / total
                    if used is not None and total is not None and total > 0 else None
                )
            metrics.append((
                "gpu_vram", "Максимальное использование VRAM на одной GPU", vram_percent,
                self._settings.monitor_gpu_vram_percent_threshold, "%",
            ))

        alerts: list[tuple[str, str]] = []
        for key, label, value, threshold, unit in metrics:
            if value is None:
                self._samples[key] = 0
                continue
            if value < threshold - 5:
                self._samples[key] = 0
                self._active.discard(key)
                continue
            if value < threshold:
                self._samples[key] = 0
                continue

            self._samples[key] = self._samples.get(key, 0) + 1
            if self._samples[key] < self._settings.monitor_alert_consecutive_samples:
                continue
            last_sent = self._last_notified.get(key)
            if last_sent is not None and (
                moment - last_sent < self._settings.monitor_alert_cooldown_seconds
            ):
                self._active.add(key)
                continue
            alerts.append((
                key,
                f"⚠️ Критический показатель: {label} — {value:.1f}{unit} "
                f"(порог: {threshold:.1f}{unit}). Проверь нагрузку и охлаждение.",
            ))
        return alerts

    def mark_notified(self, key: str, *, now: float | None = None) -> None:
        """Start the cooldown only after Telegram confirms the notification send."""
        self._active.add(key)
        self._last_notified[key] = time.monotonic() if now is None else now


async def run_monitor_alerts(
    bot: Bot,
    owner_id: int,
    monitor: SystemMonitor,
    settings: Settings,
) -> None:
    """Poll host metrics and notify the owner without blocking Telegram updates."""
    detector = CriticalMetricAlerts(settings)
    while True:
        try:
            snapshot = await monitor.snapshot()
            for key, message in detector.evaluate(snapshot):
                try:
                    await bot.send_message(owner_id, message)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("Could not send critical system alert to owner")
                else:
                    detector.mark_notified(key)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("System alert monitoring cycle failed")
        await asyncio.sleep(settings.monitor_interval_seconds)
