"""Anonymous message fan-out, reply mapping, and rate limiting."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from tg_system.core.access import AccessService
from tg_system.core.database import Database
from tg_system.core.telegram_text import telegram_text_length


class AnonymousService:
    """Persist anonymous messages and the per-recipient Telegram message map."""

    def __init__(
        self,
        database: Database,
        *,
        now: Callable[[], datetime] | None = None,
        rate_limit: timedelta = timedelta(minutes=1),
    ) -> None:
        if rate_limit <= timedelta(0):
            raise ValueError("Rate limit must be positive")
        self._database = database
        self._access = AccessService(database)
        self._now = now or (lambda: datetime.now(UTC))
        self._rate_limit = rate_limit

    async def register(self, telegram_id: int) -> bool:
        """Activate a participant only when whitelist and block rules permit it."""
        if not await self._access.can_use(telegram_id, "anonymous"):
            return False
        await self._access.ensure_user(telegram_id)
        now = self._iso(self._now())
        await self._database.execute(
            """INSERT INTO anonymous_participants (telegram_id, started_at, is_active)
               VALUES (?, ?, 1)
               ON CONFLICT(telegram_id) DO UPDATE SET
                   started_at = excluded.started_at, is_active = 1""",
            (telegram_id, now),
        )
        return True

    async def prepare_message(
        self,
        author_id: int,
        text: str,
        *,
        reply_to_telegram_message_id: int | None = None,
    ) -> dict[str, object]:
        """Validate, rate-limit, persist and select eligible recipients atomically."""
        clean_text = text.strip()
        if not clean_text:
            return {"status": "empty"}
        if telegram_text_length(clean_text) > 4096:
            return {"status": "too_long"}

        async with self._database.transaction() as connection:
            # Read time only after acquiring the SQLite write lock so contention
            # cannot make the one-minute rate limit use a stale timestamp.
            now = self._now()
            now_text = self._iso(now)
            cursor = await connection.execute(
                """SELECT 1 FROM anonymous_participants AS p
                   JOIN whitelist_entries AS w
                     ON w.telegram_id = p.telegram_id AND w.bot_name = 'anonymous'
                   WHERE p.telegram_id = ? AND p.is_active = 1
                     AND NOT EXISTS (
                       SELECT 1 FROM user_blocks AS b
                       WHERE b.telegram_id = p.telegram_id
                         AND (b.bot_name IS NULL OR b.bot_name = 'anonymous')
                         AND (b.expires_at IS NULL OR b.expires_at > ?)
                     )""",
                (author_id, now_text),
            )
            allowed = await cursor.fetchone() is not None
            await cursor.close()
            if not allowed:
                return {"status": "forbidden"}

            parent_id: int | None = None
            if reply_to_telegram_message_id is not None:
                cursor = await connection.execute(
                    """SELECT message_id FROM anonymous_deliveries
                       WHERE recipient_telegram_id = ? AND telegram_message_id = ?""",
                    (author_id, reply_to_telegram_message_id),
                )
                parent = await cursor.fetchone()
                await cursor.close()
                if parent is None:
                    return {"status": "unknown_reply"}
                parent_id = int(parent["message_id"])

            cursor = await connection.execute(
                "SELECT last_message_at FROM anonymous_rate_limits WHERE telegram_id = ?",
                (author_id,),
            )
            rate_row = await cursor.fetchone()
            await cursor.close()
            if rate_row is not None:
                last_sent = datetime.fromisoformat(str(rate_row["last_message_at"]))
                allowed_at = last_sent + self._rate_limit
                if allowed_at > now:
                    remaining = max(1, int((allowed_at - now).total_seconds() + 0.999))
                    return {"status": "rate_limited", "retry_after": remaining}

            cursor = await connection.execute(
                """INSERT INTO anonymous_messages
                   (author_telegram_id, text, created_at, reply_to_message_id)
                   VALUES (?, ?, ?, ?)""",
                (author_id, clean_text, now_text, parent_id),
            )
            message_id = int(cursor.lastrowid)
            await cursor.close()
            await connection.execute(
                """INSERT INTO anonymous_rate_limits (telegram_id, last_message_at)
                   VALUES (?, ?)
                   ON CONFLICT(telegram_id) DO UPDATE SET
                       last_message_at = excluded.last_message_at""",
                (author_id, now_text),
            )

            cursor = await connection.execute(
                """SELECT p.telegram_id, d.telegram_message_id AS reply_to_message_id
                   FROM anonymous_participants AS p
                   JOIN whitelist_entries AS w
                     ON w.telegram_id = p.telegram_id AND w.bot_name = 'anonymous'
                   LEFT JOIN anonymous_deliveries AS d
                     ON d.message_id = ? AND d.recipient_telegram_id = p.telegram_id
                   WHERE p.is_active = 1 AND p.telegram_id != ?
                     AND NOT EXISTS (
                       SELECT 1 FROM user_blocks AS b
                       WHERE b.telegram_id = p.telegram_id
                         AND (b.bot_name IS NULL OR b.bot_name = 'anonymous')
                         AND (b.expires_at IS NULL OR b.expires_at > ?)
                     )
                   ORDER BY p.telegram_id""",
                (parent_id, author_id, now_text),
            )
            recipients = [
                {
                    "telegram_id": int(row["telegram_id"]),
                    "reply_to_message_id": (
                        int(row["reply_to_message_id"])
                        if row["reply_to_message_id"] is not None else None
                    ),
                }
                for row in await cursor.fetchall()
            ]
            await cursor.close()

        return {
            "status": "accepted",
            "message_id": message_id,
            "text": clean_text,
            "recipients": recipients,
        }

    async def record_delivery(
        self, message_id: int, recipient_id: int, telegram_message_id: int
    ) -> None:
        """Persist the exact Telegram copy ID used for future reply resolution."""
        await self._database.execute(
            """INSERT INTO anonymous_deliveries
               (message_id, recipient_telegram_id, telegram_message_id, delivered_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(message_id, recipient_telegram_id) DO UPDATE SET
                   telegram_message_id = excluded.telegram_message_id,
                   delivered_at = excluded.delivered_at""",
            (message_id, recipient_id, telegram_message_id, self._iso(self._now())),
        )

    async def admin_logs(self, limit: int = 20) -> list[dict[str, int | str]]:
        """Return recent author IDs and message text for the owner-only admin view."""
        if not 1 <= limit <= 100:
            raise ValueError("Log limit must be between 1 and 100")
        rows = await self._database.fetch_all(
            """SELECT id, author_telegram_id, text, created_at, reply_to_message_id
               FROM anonymous_messages ORDER BY id DESC LIMIT ?""",
            (limit,),
        )
        return [
            {
                "id": int(row["id"]),
                "author_telegram_id": int(row["author_telegram_id"]),
                "text": str(row["text"]),
                "created_at": str(row["created_at"]),
                "reply_to_message_id": (
                    int(row["reply_to_message_id"])
                    if row["reply_to_message_id"] is not None else 0
                ),
            }
            for row in rows
        ]

    @staticmethod
    def _iso(value: datetime) -> str:
        if value.tzinfo is None:
            raise ValueError("Anonymous service clock must return timezone-aware datetimes")
        return value.astimezone(UTC).isoformat()
