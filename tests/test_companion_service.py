"""Tests for per-user Companion history and queue processing."""

import asyncio

import pytest

from tg_system.ai_companion.service import CompanionService, QueueFullError
from tg_system.core.access import AccessService


class FakeClient:
    async def format_messages(self, messages):
        return repr(messages)

    async def count_tokens(self, text):
        return len(text)

    async def complete(self, messages, **kwargs):
        return f"reply to: {messages[-1]['content']}"


@pytest.mark.asyncio
async def test_companion_persists_separate_histories(database, tmp_path):
    prompt_path = tmp_path / "system.txt"
    prompt_path.write_text("You are a test companion.", encoding="utf-8")
    service = CompanionService(
        database,
        AccessService(database),
        FakeClient(),
        system_prompt_path=prompt_path,
        model="test-model",
        context_size=4096,
        max_output_tokens=128,
        temperature=0.7,
        top_p=0.9,
        queue_maxsize=4,
        history_scan_limit=100,
        worker_count=2,
    )
    await service.start()
    try:
        first = await service.ask(10001, "hello from A")
        second = await service.ask(10002, "hello from B")
        assert first == "reply to: hello from A"
        assert second == "reply to: hello from B"

        rows_a = await database.fetch_all(
            "SELECT role, content FROM companion_messages WHERE telegram_id = ? ORDER BY id",
            (10001,),
        )
        rows_b = await database.fetch_all(
            "SELECT role, content FROM companion_messages WHERE telegram_id = ? ORDER BY id",
            (10002,),
        )
        assert [row["content"] for row in rows_a] == [
            "hello from A", "reply to: hello from A"
        ]
        assert [row["content"] for row in rows_b] == [
            "hello from B", "reply to: hello from B"
        ]
        assert service._user_locks == {}
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_companion_rejects_empty_and_oversized_input(database, tmp_path):
    prompt_path = tmp_path / "system.txt"
    prompt_path.write_text("system", encoding="utf-8")
    service = CompanionService(
        database, AccessService(database), FakeClient(),
        system_prompt_path=prompt_path, model="test-model", context_size=4096,
        max_output_tokens=128, temperature=0.7, top_p=0.9,
        queue_maxsize=2, history_scan_limit=10, worker_count=1,
    )
    await service.start()
    try:
        with pytest.raises(ValueError, match="empty"):
            await service.ask(10003, "  ")
        with pytest.raises(ValueError, match="too long"):
            await service.ask(10003, "x" * 4001)
    finally:
        await service.close()



@pytest.mark.asyncio
async def test_companion_rejects_request_waiting_on_user_lock_during_shutdown(
    database, tmp_path
):
    prompt_path = tmp_path / "system.txt"
    prompt_path.write_text("system", encoding="utf-8")
    entered = asyncio.Event()
    release = asyncio.Event()

    class BlockingClient(FakeClient):
        async def complete(self, messages, **kwargs):
            entered.set()
            await release.wait()
            return await super().complete(messages, **kwargs)

    service = CompanionService(
        database, AccessService(database), BlockingClient(),
        system_prompt_path=prompt_path, model="test-model", context_size=4096,
        max_output_tokens=128, temperature=0.7, top_p=0.9,
        queue_maxsize=2, history_scan_limit=10, worker_count=1,
    )
    await service.start()
    first = asyncio.create_task(service.ask(10004, "first"))
    await asyncio.wait_for(entered.wait(), timeout=1)
    waiting = asyncio.create_task(service.ask(10004, "second"))
    await asyncio.sleep(0)
    closing = asyncio.create_task(service.close())
    await asyncio.sleep(0)
    release.set()

    with pytest.raises(RuntimeError, match="cancelled during shutdown"):
        await asyncio.wait_for(first, timeout=1)
    with pytest.raises(RuntimeError, match="not accepting requests"):
        await asyncio.wait_for(waiting, timeout=1)
    await asyncio.wait_for(closing, timeout=1)
    assert service._user_locks == {}


@pytest.mark.asyncio
async def test_companion_shutdown_rejects_queued_requests(database, tmp_path):
    prompt_path = tmp_path / "system.txt"
    prompt_path.write_text("system", encoding="utf-8")
    entered = asyncio.Event()
    release = asyncio.Event()

    class BlockingClient(FakeClient):
        async def complete(self, messages, **kwargs):
            entered.set()
            await release.wait()
            return "finished"

    service = CompanionService(
        database, AccessService(database), BlockingClient(),
        system_prompt_path=prompt_path, model="test-model", context_size=4096,
        max_output_tokens=128, temperature=0.7, top_p=0.9,
        queue_maxsize=4, history_scan_limit=10, worker_count=1,
    )
    await service.start()
    active = asyncio.create_task(service.ask(10005, "active"))
    await asyncio.wait_for(entered.wait(), timeout=1)
    queued = asyncio.create_task(service.ask(10006, "queued"))
    async def wait_until_queued():
        while service._queue.qsize() != 1:
            await asyncio.sleep(0.001)

    await asyncio.wait_for(wait_until_queued(), timeout=1)

    await asyncio.wait_for(service.close(), timeout=1)
    for task in (active, queued):
        with pytest.raises(RuntimeError, match="shutdown|shutting down"):
            await asyncio.wait_for(task, timeout=1)
    release.set()


@pytest.mark.asyncio
async def test_companion_bounds_active_queued_and_same_user_waiting_requests(database, tmp_path):
    prompt_path = tmp_path / "system.txt"
    prompt_path.write_text("system", encoding="utf-8")
    entered = asyncio.Event()
    release = asyncio.Event()

    class BlockingClient(FakeClient):
        async def complete(self, messages, **kwargs):
            entered.set()
            await release.wait()
            return "finished"

    service = CompanionService(
        database, AccessService(database), BlockingClient(),
        system_prompt_path=prompt_path, model="test-model", context_size=4096,
        max_output_tokens=128, temperature=0.7, top_p=0.9,
        queue_maxsize=1, history_scan_limit=10, worker_count=1,
    )
    await service.start()
    active = asyncio.create_task(service.ask(10006, "active"))
    await asyncio.wait_for(entered.wait(), timeout=1)
    queued = asyncio.create_task(service.ask(10007, "queued"))

    async def wait_until_queued():
        while service._queue.qsize() != 1:
            await asyncio.sleep(0.001)

    await asyncio.wait_for(wait_until_queued(), timeout=1)
    with pytest.raises(QueueFullError, match="capacity is full"):
        await service.ask(10006, "same user waiting")
    assert service._inflight_requests == 2

    release.set()
    assert await asyncio.wait_for(active, timeout=1) == "finished"
    assert await asyncio.wait_for(queued, timeout=1) == "finished"
    assert service._inflight_requests == 0
    await service.close()



@pytest.mark.asyncio
async def test_companion_skips_queued_request_cancelled_by_caller(database, tmp_path):
    prompt_path = tmp_path / "system.txt"
    prompt_path.write_text("system", encoding="utf-8")
    entered = asyncio.Event()
    release = asyncio.Event()
    generated: list[str] = []

    service = CompanionService(
        database,
        AccessService(database),
        FakeClient(),
        system_prompt_path=prompt_path,
        model="test-model",
        context_size=4096,
        max_output_tokens=128,
        temperature=0.7,
        top_p=0.9,
        queue_maxsize=2,
        history_scan_limit=10,
        worker_count=1,
    )

    async def generate(_telegram_id: int, text: str) -> str:
        generated.append(text)
        if text == "active":
            entered.set()
            await release.wait()
        return f"reply to: {text}"

    service._generate = generate
    await service.start()
    active = asyncio.create_task(service.ask(10008, "active"))
    await asyncio.wait_for(entered.wait(), timeout=1)
    queued = asyncio.create_task(service.ask(10009, "cancelled"))

    async def wait_until_queued() -> None:
        while service._queue.qsize() != 1:
            await asyncio.sleep(0.001)

    await asyncio.wait_for(wait_until_queued(), timeout=1)
    queued.cancel()
    with pytest.raises(asyncio.CancelledError):
        await queued

    release.set()
    assert await asyncio.wait_for(active, timeout=1) == "reply to: active"
    await asyncio.wait_for(service._queue.join(), timeout=1)
    assert generated == ["active"]
    assert service._inflight_requests == 0
    await service.close()


@pytest.mark.asyncio
async def test_companion_update_claim_is_idempotent(database):
    from pathlib import Path
    service = CompanionService(
        database, AccessService(database), FakeClient(),
        system_prompt_path=Path("unused"), model="test-model",
        context_size=4096, max_output_tokens=128, temperature=0.7,
        top_p=0.9, queue_maxsize=4, history_scan_limit=100, worker_count=1,
    )
    assert await service.claim_update(987654321, 10001) is True
    assert await service.claim_update(987654321, 10001) is False
    assert await service.claim_update(987654322, 10002) is True
    await service.complete_update(987654322)
    assert await service.claim_update(987654322, 10002) is False
    assert await service.recover_interrupted_updates() == 1
    assert await service.claim_update(987654321, 10001) is True
    assert await service.claim_update(987654322, 10002) is False
