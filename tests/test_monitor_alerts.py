"""Tests for sustained critical system metric notifications."""

from tg_system.admin_bot.monitor_alerts import CriticalMetricAlerts
from tg_system.core.config import Settings


def _settings(**overrides):
    return Settings(_env_file=None, **overrides)


def _snapshot(**overrides):
    data = {
        "cpu_percent": 20.0,
        "ram_percent": 30.0,
        "cpu_temperature": {"available_max_c": 40.0},
        "gpu": {
            "temperature_c": "50",
            "vram_used_mib": "4096",
            "vram_total_mib": "8192",
        },
    }
    data.update(overrides)
    return data


def test_alert_requires_consecutive_critical_samples_and_resets_with_hysteresis():
    alerts = CriticalMetricAlerts(_settings(
        monitor_alert_consecutive_samples=2,
        monitor_cpu_percent_threshold=90,
        monitor_alert_cooldown_seconds=10,
    ))

    assert alerts.evaluate(_snapshot(cpu_percent=95), now=10) == []
    first_alert = alerts.evaluate(_snapshot(cpu_percent=96), now=20)
    assert len(first_alert) == 1
    assert first_alert[0][0] == "cpu"
    alerts.mark_notified("cpu", now=20)

    assert alerts.evaluate(_snapshot(cpu_percent=93), now=30) == []
    assert alerts.evaluate(_snapshot(cpu_percent=80), now=40) == []
    assert alerts.evaluate(_snapshot(cpu_percent=96), now=50) == []
    second_alert = alerts.evaluate(_snapshot(cpu_percent=96), now=60)
    assert len(second_alert) == 1
    assert second_alert[0][0] == "cpu"


def test_alert_ignores_missing_or_invalid_metrics():
    alerts = CriticalMetricAlerts(_settings())
    assert alerts.evaluate({
        "cpu_percent": None,
        "ram_percent": "N/A",
        "cpu_temperature": None,
        "gpu": {"temperature_c": "N/A", "vram_used_mib": "N/A", "vram_total_mib": "0"},
    }, now=1) == []


def test_alerts_include_ram_temperature_gpu_utilization_and_gpu_vram():
    alerts = CriticalMetricAlerts(_settings(monitor_alert_consecutive_samples=1))
    snapshot = _snapshot(
        ram_percent=99,
        cpu_temperature={"available_max_c": 90},
        gpu={
            "utilization_percent": "99",
            "temperature_c": "90",
            "vram_used_mib": "7900",
            "vram_total_mib": "8192",
        },
    )
    keys = {key for key, _ in alerts.evaluate(snapshot, now=1)}
    assert {
        "ram", "temperature", "gpu_utilization", "gpu_temperature", "gpu_vram"
    } <= keys
