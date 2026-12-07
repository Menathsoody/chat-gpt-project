"""Tests for persisted llama.cpp health reporting."""

import asyncio

import pytest

from tg_system.ai_companion.status import run_status_reporter


@pytest.mark.asyncio
async def test_reporter_persists_available_server_state(database):
    class HealthyClient:
        async def health(self):
            return None

    task = asyncio.create_task(
        run_status_reporter(
            database,
            HealthyClient(),
            mode="managed",
            model="local-model",
            interval=3600,
        )
    )
    try:
        for _ in range(100):
            row = await database.fetch_one(
                "SELECT * FROM companion_server_status WHERE id = 1"
            )
            if row is not None:
                break
            await asyncio.sleep(0.001)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert row is not None
    assert row["mode"] == "managed"
    assert row["model"] == "local-model"
    assert row["status"] == "available"
    assert row["detail"] is None


@pytest.mark.asyncio
async def test_reporter_persists_unavailable_server_state(database):
    class UnhealthyClient:
        async def health(self):
            raise TimeoutError

    task = asyncio.create_task(
        run_status_reporter(
            database,
            UnhealthyClient(),
            mode="external",
            model="remote-alias",
            interval=3600,
        )
    )
    try:
        for _ in range(100):
            row = await database.fetch_one(
                "SELECT * FROM companion_server_status WHERE id = 1"
            )
            if row is not None:
                break
            await asyncio.sleep(0.001)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert row is not None
    assert row["mode"] == "external"
    assert row["model"] == "remote-alias"
    assert row["status"] == "unavailable"
    assert row["detail"] == "TimeoutError"
