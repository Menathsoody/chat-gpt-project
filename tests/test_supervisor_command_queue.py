"""Tests for the SQLite-backed supervisor command queue."""

import asyncio

import pytest

from tg_system.core.database import Database

from tg_system.supervisor.command_queue import SupervisorCommandQueue
from tg_system.supervisor.registry import default_registry


@pytest.mark.asyncio
async def test_command_queue_validates_and_processes_commands(database) -> None:
    queue = SupervisorCommandQueue(database, default_registry())

    with pytest.raises(ValueError, match="Unknown managed process"):
        await queue.enqueue("unknown", "start")
    with pytest.raises(ValueError, match="Unsupported process action"):
        await queue.enqueue("captcha", "shell")

    command_id = await queue.enqueue("captcha", "start")
    command = await queue.claim_next()

    assert command == {
        "id": command_id,
        "process_name": "captcha",
        "action": "start",
    }
    assert await queue.claim_next() is None

    await queue.finish(command_id)
    row = await database.fetch_one(
        "SELECT status, error FROM supervisor_commands WHERE id = ?",
        (command_id,),
    )
    assert row["status"] == "done"
    assert row["error"] is None


@pytest.mark.asyncio
async def test_interrupted_command_can_be_recovered(database) -> None:
    queue = SupervisorCommandQueue(database, default_registry())
    command_id = await queue.enqueue("anonymous", "restart")
    assert await queue.claim_next() is not None

    await queue.recover_inflight()
    command = await queue.claim_next()

    assert command is not None
    assert command["id"] == command_id



@pytest.mark.asyncio
async def test_two_queue_consumers_cannot_claim_the_same_command(database) -> None:
    second_database = Database(database.path)
    await second_database.open()
    try:
        first_queue = SupervisorCommandQueue(database, default_registry())
        second_queue = SupervisorCommandQueue(second_database, default_registry())
        command_id = await first_queue.enqueue("captcha", "restart")

        first_claim, second_claim = await asyncio.gather(
            first_queue.claim_next(),
            second_queue.claim_next(),
        )

        claims = [claim for claim in (first_claim, second_claim) if claim is not None]
        assert len(claims) == 1
        assert claims[0]["id"] == command_id
    finally:
        await second_database.close()
