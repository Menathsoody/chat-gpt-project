"""Cross-bot anti-spam protection for Companion and Anonymous."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Literal

from tg_system.core.database import Database

SpamStatus = Literal["allowed", "forbidden", "blocked", "newly_blocked"]
PROTECTED_BOTS = frozenset({"companion", "anonymous"})
SPAM_BLOCK_REASON = "Global anti-spam: 10 messages in 2 seconds"


class SpamGuard:
    """Apply one shared message-rate threshold to non-CAPTCHA user bots."""

    def __init__(
        self,
        database: Database,
        *,
        now: Callable[[], datetime] | None = None,
        message_limit: int = 10,
        window: timedelta = timedelta(seconds=2),
        block_duration: timedelta = timedelta(minutes=30),
    ) -> None:
        if message_limit < 1 or window <= timedelta(0) or block_duration <= timedelta(0):
            raise ValueError("Spam guard limits and durations must be positive")
        self._database = database
        self._now = now or (lambda: datetime.now(UTC))
        self._message_limit = message_limit
        self._window = window
        self._block_duration = block_duration

    async def check(self, telegram_id: int, bot_name: str) -> SpamStatus:
        """Count an authorized user's message and block both protected bots at threshold."""
        if isinstance(telegram_id, bool) or telegram_id <= 0:
            raise ValueError("telegram_id must be a positive integer")
        if bot_name not in PROTECTED_BOTS:
            raise ValueError("Spam guard is enabled only for Companion and Anonymous")

        async with self._database.transaction() as connection:
            # Read the clock only after acquiring SQLite's write lock so lock
            # contention cannot turn an expired burst into a false positive.
            now = self._now()
            if now.tzinfo is None:
                raise ValueError("Spam guard clock must return timezone-aware datetimes")
            now = now.astimezone(UTC)
            now_text = now.isoformat()
            cutoff_text = (now - self._window).isoformat()
            expires_text = (now + self._block_duration).isoformat()

            cursor = await connection.execute(
                """SELECT 1 FROM user_blocks
                   WHERE telegram_id = ? AND bot_name = ? AND reason = ?
                     AND (expires_at IS NULL OR expires_at > ?)
                   LIMIT 1""",
                (telegram_id, bot_name, SPAM_BLOCK_REASON, now_text),
            )
            spam_blocked = await cursor.fetchone() is not None
            await cursor.close()
            if spam_blocked:
                return "blocked"

            cursor = await connection.execute(
                """SELECT 1 FROM user_blocks
                   WHERE telegram_id = ?
                     AND (bot_name IS NULL OR bot_name = ?)
                     AND (expires_at IS NULL OR expires_at > ?)
                   LIMIT 1""",
                (telegram_id, bot_name, now_text),
            )
            manually_blocked = await cursor.fetchone() is not None
            await cursor.close()
            if manually_blocked:
                return "forbidden"

            if bot_name == "anonymous":
                cursor = await connection.execute(
                    """SELECT 1 FROM whitelist_entries
                       WHERE telegram_id = ? AND bot_name = 'anonymous' LIMIT 1""",
                    (telegram_id,),
                )
                whitelisted = await cursor.fetchone() is not None
                await cursor.close()
                if not whitelisted:
                    return "forbidden"

            await connection.execute(
                """INSERT INTO users (telegram_id, created_at, updated_at)
                   VALUES (?, ?, ?)
                   ON CONFLICT(telegram_id) DO NOTHING""",
                (telegram_id, now_text, now_text),
            )
            await connection.execute(
                "DELETE FROM spam_events WHERE received_at < ?",
                (cutoff_text,),
            )
            await connection.execute(
                """INSERT INTO spam_events (telegram_id, bot_name, received_at)
                   VALUES (?, ?, ?)""",
                (telegram_id, bot_name, now_text),
            )
            cursor = await connection.execute(
                """SELECT COUNT(*) AS total FROM spam_events
                   WHERE telegram_id = ? AND received_at >= ?""",
                (telegram_id, cutoff_text),
            )
            row = await cursor.fetchone()
            await cursor.close()
            if int(row["total"]) < self._message_limit:
                return "allowed"

            for protected_bot in sorted(PROTECTED_BOTS):
                await connection.execute(
                    """INSERT INTO user_blocks
                       (telegram_id, bot_name, reason, created_at, expires_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (
                        telegram_id,
                        protected_bot,
                        SPAM_BLOCK_REASON,
                        now_text,
                        expires_text,
                    ),
                )
            await connection.execute(
                "DELETE FROM spam_events WHERE telegram_id = ?",
                (telegram_id,),
            )
            return "newly_blocked"
