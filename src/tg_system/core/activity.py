"""Debounced user activity session tracking shared by bot processes."""

import asyncio
from datetime import UTC, datetime, timedelta

from tg_system.core.database import Database

SUPPORTED_BOTS = frozenset({"companion", "anonymous", "captcha"})


class ActivityTracker:
    """Track one active session per user and bot, persisting at a bounded interval."""

    def __init__(
        self,
        database: Database,
        bot_name: str,
        *,
        heartbeat_seconds: int = 300,
    ) -> None:
        if bot_name not in SUPPORTED_BOTS:
            raise ValueError("Unsupported activity bot")
        if heartbeat_seconds < 1:
            raise ValueError("heartbeat_seconds must be positive")
        self._database = database
        self._bot_name = bot_name
        self._heartbeat = timedelta(seconds=heartbeat_seconds)
        self._last_persisted: dict[int, datetime] = {}
        self._lock = asyncio.Lock()

    async def touch(self, telegram_id: int) -> None:
        """Record activity, writing at most once per heartbeat interval per user."""
        if telegram_id <= 0:
            raise ValueError("telegram_id must be positive")
        now = datetime.now(UTC)
        async with self._lock:
            previous = self._last_persisted.get(telegram_id)
            if previous is not None and now - previous < self._heartbeat:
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
                        "UPDATE bot_activity SET last_seen_at = ? WHERE id = ?",
                        (stamp, int(row["id"])),
                    )
            self._last_persisted[telegram_id] = now

    async def close(self) -> None:
        """Close sessions touched by this process; crash sessions remain measurable."""
        async with self._lock:
            if self._last_persisted:
                ids = tuple(self._last_persisted)
                placeholders = ",".join("?" for _ in ids)
                await self._database.execute(
                    f"""UPDATE bot_activity
                        SET ended_at = COALESCE(last_seen_at, started_at)
                        WHERE bot_name = ? AND ended_at IS NULL
                          AND telegram_id IN ({placeholders})""",
                    (self._bot_name, *ids),
                )
            self._last_persisted.clear()
