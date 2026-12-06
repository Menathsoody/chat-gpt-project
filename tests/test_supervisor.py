"""Tests for process registry and supervisor safety contracts."""

from pathlib import Path

import pytest

from tg_system.supervisor.manager import ProcessManager
from tg_system.supervisor.registry import ProcessDefinition, default_registry


def test_default_registry_contains_only_four_user_bots() -> None:
    registry = default_registry()

    assert set(registry) == {"blackjack", "companion", "anonymous", "captcha"}
    assert registry["companion"].module == "tg_system.ai_companion"
    assert all(definition.module.startswith("tg_system.") for definition in registry.values())


def test_registry_rejects_mismatched_names(database) -> None:
    with pytest.raises(ValueError, match="Registry keys"):
        ProcessManager(
            database,
            {"wrong": ProcessDefinition("captcha", "tg_system.captcha_bot")},
        )


def test_registry_rejects_invalid_timing(database) -> None:
    with pytest.raises(ValueError, match="timing"):
        ProcessManager(
            database,
            default_registry(),
            stop_timeout=0,
        )


@pytest.mark.asyncio
async def test_unknown_process_is_rejected(database) -> None:
    manager = ProcessManager(database, default_registry(), project_root=Path.cwd())

    with pytest.raises(ValueError, match="Unknown managed process"):
        await manager.start("not-registered")

    await manager.close()
