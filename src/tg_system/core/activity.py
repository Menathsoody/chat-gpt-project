"""Debounced user activity session tracking shared by bot processes."""

import asyncio
import time
from collections import OrderedDict
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from tg_system.core.database import Database

SUPPORTED_BOTS = frozenset({"blackjack", "companion", "anonymous", "captcha"})
_MAX_ACTIVITY_CACHE_ENTRIES = 4096


class ActivityTracker:
    """Track one active session per user and bot, persisting at a bounded interval."""

    def __init__(
        self,
        database: Database,
        bot_name: str,
        *,
        heartbeat_seconds: int = 300,
        monotonic: Callable[[], float] | None = None,
    ) -> None:
        if bot_name not in SUPPORTED_BOTS:
            raise ValueError("Unsupported activity bot")
        if heartbeat_seconds < 1:
            raise ValueError("heartbeat_seconds must be positive")
        self._database = database
        self._bot_name = bot_name
        self._heartbeat = timedelta(seconds=heartbeat_seconds)
        self._monotonic = monotonic or time.monotonic
        self._last_persisted: OrderedDict[int, float] = OrderedDict()
        self._lock = asyncio.Lock()

    async def touch(self, telegram_id: int) -> None:
        """Record activity, writing at most once per heartbeat interval per user."""
        if telegram_id <= 0:
            raise ValueError("telegram_id must be positive")
        now = datetime.now(UTC)
        monotonic_now = self._monotonic()
        async with self._lock:
            previous = self._last_persisted.get(telegram_id)
            if (
                previous is not None
                and monotonic_now - previous < self._heartbeat.total_seconds()
            ):
                self._last_persisted.move_to_end(telegram_id)
                return

            stamp = now.isoformat()
            async with self._database.transaction() as connection:
                await connection.execute(
                    """INSERT INTO users (telegram_id, created_at, updated_at)
                       VALUES (?, ?, ?)
                       ON CONFLICT(telegram_id) DO NOTHING""",
                    (telegram_id, stamp, stamp),
                )
                cursor = await connection.execute(
                    """SELECT id FROM bot_activity
                       WHERE telegram_id = ? AND bot_name = ? AND ended_at IS NULL
                       ORDER BY id DESC LIMIT 1""",
                    (telegram_id, self._bot_name),
                )
                row = await cursor.fetchone()
                await cursor.close()
                if row is None:
                    await connection.execute(
                        """INSERT INTO bot_activity
                           (telegram_id, bot_name, started_at, ended_at, last_seen_at)
                           VALUES (?, ?, ?, NULL, ?)""",
                        (telegram_id, self._bot_name, stamp, stamp),
                    )
                else:
                    await connection.execute(
                        """UPDATE bot_activity
                           SET last_seen_at = MAX(COALESCE(last_seen_at, started_at), ?)
                           WHERE id = ?""",
                        (stamp, int(row["id"])),
                    )
            self._last_persisted[telegram_id] = monotonic_now
            self._last_persisted.move_to_end(telegram_id)
            while len(self._last_persisted) > _MAX_ACTIVITY_CACHE_ENTRIES:
                self._last_persisted.popitem(last=False)

    async def recover_stale_sessions(self) -> int:
        """Close sessions left open by a previous process that crashed or was killed."""
        if not self._database.is_open:
            raise RuntimeError("Database must be open before recovering activity sessions")
        changed = await self._database.execute(
            """UPDATE bot_activity
               SET ended_at = MAX(COALESCE(last_seen_at, started_at), started_at)
               WHERE bot_name = ? AND ended_at IS NULL""",
            (self._bot_name,),
        )
        self._last_persisted.clear()
        return changed

    async def close(self) -> None:
        """Close all sessions for this bot; its process is protected by a singleton lock."""
        async with self._lock:
            if self._database.is_open:
                await self._database.execute(
                    """UPDATE bot_activity
                       SET ended_at = MAX(COALESCE(last_seen_at, started_at), started_at)
                       WHERE bot_name = ? AND ended_at IS NULL""",
                    (self._bot_name,),
                )
            self._last_persisted.clear()
