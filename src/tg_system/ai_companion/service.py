"""Conversation persistence, bounded request queue, and generation workers."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tg_system.ai_companion.client import LlamaCppClient
from tg_system.ai_companion.context import fit_context
from tg_system.core.access import AccessService
from tg_system.core.database import Database

logger = logging.getLogger(__name__)


class QueueFullError(RuntimeError):
    """Raised when the bounded generation queue has no free capacity."""


@dataclass(slots=True)
class _Request:
    telegram_id: int
    text: str
    future: asyncio.Future[str]


class CompanionService:
    """Serialize each user's dialogue while bounding global model concurrency."""

    def __init__(
        self,
        database: Database,
        access: AccessService,
        client: LlamaCppClient,
        *,
        system_prompt_path: Path,
        model: str,
        context_size: int,
        max_output_tokens: int,
        temperature: float,
        top_p: float,
        queue_maxsize: int,
        history_scan_limit: int,
        worker_count: int,
    ) -> None:
        if queue_maxsize < 1 or history_scan_limit < 1 or worker_count < 1:
            raise ValueError("Queue, history, and worker limits must be positive")
        self._database = database
        self._access = access
        self._client = client
        self._system_prompt_path = system_prompt_path
        self._model = model
        self._context_size = context_size
        self._max_output_tokens = max_output_tokens
        self._temperature = temperature
        self._top_p = top_p
        self._history_scan_limit = history_scan_limit
        self._queue: asyncio.Queue[_Request] = asyncio.Queue(maxsize=queue_maxsize)
        self._worker_count = worker_count
        self._inflight_requests = 0
        self._workers: list[asyncio.Task[None]] = []
        self._user_locks: dict[int, tuple[asyncio.Lock, int]] = {}
        self._closing = False

    async def start(self) -> None:
        if self._workers:
            return
        self._closing = False
        self._workers = [
            asyncio.create_task(self._worker(index), name=f"companion-worker-{index}")
            for index in range(self._worker_count)
        ]

    async def close(self) -> None:
        """Stop promptly, rejecting queued work and cancelling active generations."""
        if self._closing and not self._workers:
            return
        self._closing = True

        shutdown_error = RuntimeError("AI Companion is shutting down")
        while True:
            try:
                request = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            try:
                if not request.future.done():
                    request.future.set_exception(shutdown_error)
            finally:
                self._queue.task_done()

        workers = tuple(self._workers)
        for worker in workers:
            worker.cancel()
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)
        self._workers.clear()

    async def ask(self, telegram_id: int, text: str) -> str:
        if self._closing or not self._workers:
            raise RuntimeError("AI Companion is not accepting requests")
        if not text.strip():
            raise ValueError("Message cannot be empty")
        if len(text) > 4000:
            raise ValueError("Message is too long; maximum is 4000 characters")

        # Count before the first await so even callers waiting on the same user's
        # lock are bounded by the queue plus the active worker slots.
        capacity = self._queue.maxsize + self._worker_count
        if self._inflight_requests >= capacity:
            raise QueueFullError("AI Companion request capacity is full")
        self._inflight_requests += 1
        lock: asyncio.Lock | None = None
        try:
            if not await self._access.can_use(telegram_id, "companion"):
                raise PermissionError("Access to AI Companion is blocked")
            await self._access.ensure_user(telegram_id)

            lock = self._acquire_user_lock(telegram_id)
            async with lock:
                if self._closing or not self._workers:
                    raise RuntimeError("AI Companion is not accepting requests")
                future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
                try:
                    self._queue.put_nowait(_Request(telegram_id, text.strip(), future))
                except asyncio.QueueFull as exc:
                    raise QueueFullError("AI Companion queue is full") from exc
                return await future
        finally:
            if lock is not None:
                self._release_user_lock(telegram_id, lock)
            self._inflight_requests -= 1

    def _acquire_user_lock(self, telegram_id: int) -> asyncio.Lock:
        """Get a per-user lock and count this holder/waiter without an await gap."""
        entry = self._user_locks.get(telegram_id)
        if entry is None:
            lock = asyncio.Lock()
            self._user_locks[telegram_id] = (lock, 1)
            return lock
        lock, users = entry
        self._user_locks[telegram_id] = (lock, users + 1)
        return lock

    def _release_user_lock(self, telegram_id: int, lock: asyncio.Lock) -> None:
        """Drop an unused per-user lock after its final holder/waiter exits."""
        entry = self._user_locks.get(telegram_id)
        if entry is None or entry[0] is not lock:
            return
        if entry[1] == 1:
            self._user_locks.pop(telegram_id, None)
        else:
            self._user_locks[telegram_id] = (lock, entry[1] - 1)

    async def _worker(self, worker_id: int) -> None:
        while True:
            request = await self._queue.get()
            try:
                if request.future.cancelled():
                    continue
                try:
                    answer = await self._generate(request.telegram_id, request.text)
                except asyncio.CancelledError:
                    if not request.future.done():
                        request.future.set_exception(
                            RuntimeError("AI Companion request cancelled during shutdown")
                        )
                    raise
                except Exception as exc:
                    if not request.future.done():
                        request.future.set_exception(exc)
                else:
                    if not request.future.done():
                        request.future.set_result(answer)
            finally:
                self._queue.task_done()

    async def claim_update(self, update_id: int, telegram_id: int) -> bool:
        """Atomically claim a Telegram update so redelivery cannot regenerate it."""
        if update_id < 0 or telegram_id <= 0:
            raise ValueError("Telegram update and user IDs must be valid")
        await self._access.ensure_user(telegram_id)
        await self._database.execute(
            "DELETE FROM companion_processed_updates WHERE created_at < ?",
            ((datetime.now(UTC) - timedelta(days=30)).isoformat(),),
        )
        cursor = await self._database.execute(
            """INSERT OR IGNORE INTO companion_processed_updates
               (update_id, telegram_id, created_at, status)
               VALUES (?, ?, ?, 'processing')""",
            (update_id, telegram_id, datetime.now(UTC).isoformat()),
        )
        return cursor == 1

    async def complete_update(self, update_id: int) -> None:
        """Persist successful handling so duplicate Telegram updates stay ignored."""
        await self._database.execute(
            """UPDATE companion_processed_updates SET status = 'completed'
               WHERE update_id = ? AND status = 'processing'""",
            (update_id,),
        )

    async def release_update(self, update_id: int) -> None:
        """Allow retry after a failed or interrupted update."""
        await self._database.execute(
            """DELETE FROM companion_processed_updates
               WHERE update_id = ? AND status = 'processing'""",
            (update_id,),
        )

    async def recover_interrupted_updates(self) -> int:
        """Remove in-progress claims left by a previous process instance."""
        return await self._database.execute(
            "DELETE FROM companion_processed_updates WHERE status = 'processing'"
        )

    async def _generate(self, telegram_id: int, text: str) -> str:
        prompt = await self._read_system_prompt()
        rows = await self._database.fetch_all(
            """SELECT role, content FROM companion_messages
               WHERE telegram_id = ? ORDER BY id DESC LIMIT ?""",
            (telegram_id, self._history_scan_limit),
        )
        history = [
            {"role": str(row["role"]), "content": str(row["content"])}
            for row in reversed(rows)
        ]
        messages = await fit_context(
            self._client,
            prompt,
            history,
            text,
            context_size=self._context_size,
            max_output_tokens=self._max_output_tokens,
        )
        answer = await self._client.complete(
            messages,
            model=self._model,
            max_tokens=self._max_output_tokens,
            temperature=self._temperature,
            top_p=self._top_p,
        )
        now = datetime.now(UTC).isoformat()
        async with self._database.transaction() as connection:
            for role, content in (("user", text), ("assistant", answer)):
                await connection.execute(
                    """INSERT INTO companion_messages
                       (telegram_id, role, content, created_at) VALUES (?, ?, ?, ?)""",
                    (telegram_id, role, content, now),
                )
        return answer

    async def _read_system_prompt(self) -> str:
        try:
            prompt = await asyncio.to_thread(
                self._system_prompt_path.read_text, encoding="utf-8"
            )
        except OSError as exc:
            logger.error("Could not read Companion system prompt: %s", exc)
            raise RuntimeError("AI Companion system prompt is unavailable") from exc
        if not prompt.strip():
            raise RuntimeError("AI Companion system prompt is empty")
        return prompt.strip()
