"""Anonymous message fan-out, durable delivery outbox, reply mapping, and rate limiting."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from tg_system.core.access import AccessService
from tg_system.core.database import Database
from tg_system.core.telegram_text import telegram_text_length


class AnonymousService:
    """Persist anonymous messages and recoverable per-recipient delivery jobs."""

    def __init__(
        self,
        database: Database,
        *,
        now: Callable[[], datetime] | None = None,
        rate_limit: timedelta = timedelta(minutes=1),
        outbox_max_pending: int = 5000,
        max_recipients: int = 100,
    ) -> None:
        if rate_limit <= timedelta(0):
            raise ValueError("Rate limit must be positive")
        if outbox_max_pending < 1 or max_recipients < 1:
            raise ValueError("Anonymous queue limits must be positive")
        self._database = database
        self._access = AccessService(database)
        self._now = now or (lambda: datetime.now(UTC))
        self._rate_limit = rate_limit
        self._outbox_max_pending = outbox_max_pending
        self._max_recipients = max_recipients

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
        """Validate, rate-limit, persist and enqueue fan-out atomically."""
        clean_text = text.strip()
        if not clean_text:
            return {"status": "empty"}
        if telegram_text_length(clean_text) > 4096:
            return {"status": "too_long"}

        async with self._database.transaction() as connection:
            # Read time after acquiring SQLite's write lock; otherwise contention
            # can make the one-minute rate limit use a stale timestamp.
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

            # Bound fan-out memory and the durable delivery backlog. The
            # write transaction serializes admissions, preventing oversubscription.
            cursor = await connection.execute(
                """SELECT COUNT(*) AS total
                   FROM anonymous_participants AS p
                   JOIN whitelist_entries AS w
                     ON w.telegram_id = p.telegram_id AND w.bot_name = 'anonymous'
                   WHERE p.is_active = 1 AND p.telegram_id != ?
                     AND NOT EXISTS (
                       SELECT 1 FROM user_blocks AS b
                       WHERE b.telegram_id = p.telegram_id
                         AND (b.bot_name IS NULL OR b.bot_name = 'anonymous')
                         AND (b.expires_at IS NULL OR b.expires_at > ?)
                     )""",
                (author_id, now_text),
            )
            recipient_count_row = await cursor.fetchone()
            await cursor.close()
            recipient_count = int(recipient_count_row["total"]) if recipient_count_row else 0
            cursor = await connection.execute(
                """SELECT COUNT(*) AS total FROM anonymous_delivery_outbox
                   WHERE status IN ('pending', 'sending')"""
            )
            queue_row = await cursor.fetchone()
            await cursor.close()
            queue_depth = int(queue_row["total"]) if queue_row else 0
            if (
                recipient_count > self._max_recipients
                or queue_depth + recipient_count > self._outbox_max_pending
            ):
                return {
                    "status": "overloaded",
                    "queue_depth": queue_depth,
                    "queue_capacity": self._outbox_max_pending,
                    "recipient_count": recipient_count,
                    "max_recipients": self._max_recipients,
                }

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

            for recipient in recipients:
                await connection.execute(
                    """INSERT INTO anonymous_delivery_outbox
                       (message_id, recipient_telegram_id,
                        reply_to_telegram_message_id, status, created_at, updated_at)
                       VALUES (?, ?, ?, 'pending', ?, ?)""",
                    (
                        message_id,
                        recipient["telegram_id"],
                        recipient["reply_to_message_id"],
                        now_text,
                        now_text,
                    ),
                )

        return {
            "status": "accepted",
            "message_id": message_id,
            "text": clean_text,
            "recipients": recipients,
        }

    async def pending_deliveries(self) -> list[dict[str, int | str | None]]:
        """Return queued jobs; sending jobs are never automatically replayed."""
        rows = await self._database.fetch_all(
            """SELECT o.message_id, o.recipient_telegram_id, o.reply_to_telegram_message_id,
                      m.text
               FROM anonymous_delivery_outbox AS o
               JOIN anonymous_messages AS m ON m.id = o.message_id
               WHERE o.status = 'pending'
               ORDER BY o.created_at, o.message_id, o.recipient_telegram_id"""
        )
        return [
            {
                "message_id": int(row["message_id"]),
                "recipient_telegram_id": int(row["recipient_telegram_id"]),
                "reply_to_message_id": (
                    int(row["reply_to_telegram_message_id"])
                    if row["reply_to_telegram_message_id"] is not None else None
                ),
                "text": str(row["text"]),
            }
            for row in rows
        ]

    async def recover_interrupted_deliveries(self) -> int:
        """Mark jobs interrupted during a send as uncertain, never replay them."""
        return await self._database.execute(
            """UPDATE anonymous_delivery_outbox
               SET status = 'uncertain',
                   last_error = 'Process stopped while Telegram delivery was in progress',
                   updated_at = ?
               WHERE status = 'sending'""",
            (self._iso(self._now()),),
        )

    async def mark_delivery_sending(self, message_id: int, recipient_id: int) -> bool:
        """Claim a job only while the recipient is still eligible for Anonymous."""
        now_text = self._iso(self._now())
        async with self._database.transaction() as connection:
            cursor = await connection.execute(
                """UPDATE anonymous_delivery_outbox AS o
                   SET status = 'sending', attempts = attempts + 1,
                       last_error = NULL, updated_at = ?
                   WHERE o.message_id = ? AND o.recipient_telegram_id = ?
                     AND o.status = 'pending'
                     AND EXISTS (
                       SELECT 1 FROM anonymous_participants AS p
                       JOIN whitelist_entries AS w
                         ON w.telegram_id = p.telegram_id AND w.bot_name = 'anonymous'
                       WHERE p.telegram_id = o.recipient_telegram_id AND p.is_active = 1
                     )
                     AND NOT EXISTS (
                       SELECT 1 FROM user_blocks AS b
                       WHERE b.telegram_id = o.recipient_telegram_id
                         AND (b.bot_name IS NULL OR b.bot_name = 'anonymous')
                         AND (b.expires_at IS NULL OR b.expires_at > ?)
                     )""",
                (now_text, message_id, recipient_id, now_text),
            )
            claimed = cursor.rowcount == 1
            await cursor.close()
            if claimed:
                return True

            # A queued message may outlive an Admin whitelist removal or block.
            # Close that job instead of delivering to a now-ineligible recipient.
            await connection.execute(
                """UPDATE anonymous_delivery_outbox AS o
                   SET status = 'failed',
                       last_error = 'Recipient is no longer eligible',
                       updated_at = ?
                   WHERE o.message_id = ? AND o.recipient_telegram_id = ?
                     AND o.status = 'pending'
                     AND (
                       NOT EXISTS (
                         SELECT 1 FROM anonymous_participants AS p
                         JOIN whitelist_entries AS w
                           ON w.telegram_id = p.telegram_id AND w.bot_name = 'anonymous'
                         WHERE p.telegram_id = o.recipient_telegram_id AND p.is_active = 1
                       )
                       OR EXISTS (
                         SELECT 1 FROM user_blocks AS b
                         WHERE b.telegram_id = o.recipient_telegram_id
                           AND (b.bot_name IS NULL OR b.bot_name = 'anonymous')
                           AND (b.expires_at IS NULL OR b.expires_at > ?)
                       )
                     )""",
                (now_text, message_id, recipient_id, now_text),
            )
            return False

    async def mark_delivery_uncertain(
        self,
        message_id: int,
        recipient_id: int,
        error: str,
        *,
        telegram_message_id: int | None = None,
    ) -> None:
        """Persist an ambiguous send outcome without risking a duplicate retry."""
        await self._database.execute(
            """UPDATE anonymous_delivery_outbox
               SET status = 'uncertain', telegram_message_id = ?,
                   last_error = ?, updated_at = ?
               WHERE message_id = ? AND recipient_telegram_id = ?
                 AND status IN ('sending', 'uncertain')""",
            (
                telegram_message_id,
                error[:500],
                self._iso(self._now()),
                message_id,
                recipient_id,
            ),
        )

    async def mark_delivery_failed(
        self, message_id: int, recipient_id: int, error: str
    ) -> None:
        """Record a definitive Telegram rejection; this job must not be replayed."""
        await self._database.execute(
            """UPDATE anonymous_delivery_outbox
               SET status = 'failed', last_error = ?, updated_at = ?
               WHERE message_id = ? AND recipient_telegram_id = ?
                 AND status = 'sending'""",
            (error[:500], self._iso(self._now()), message_id, recipient_id),
        )

    async def recover_known_deliveries(self) -> int:
        """Complete mappings when the Telegram message ID was saved before interruption."""
        rows = await self._database.fetch_all(
            """SELECT message_id, recipient_telegram_id, telegram_message_id
               FROM anonymous_delivery_outbox
               WHERE status = 'uncertain' AND telegram_message_id IS NOT NULL"""
        )
        recovered = 0
        for row in rows:
            await self.record_delivery(
                int(row["message_id"]),
                int(row["recipient_telegram_id"]),
                int(row["telegram_message_id"]),
            )
            recovered += 1
        return recovered

    async def record_delivery(
        self, message_id: int, recipient_id: int, telegram_message_id: int
    ) -> None:
        """Atomically persist Telegram's copy ID and mark the outbox job sent."""
        now_text = self._iso(self._now())
        async with self._database.transaction() as connection:
            await connection.execute(
                """INSERT INTO anonymous_deliveries
                   (message_id, recipient_telegram_id, telegram_message_id, delivered_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(message_id, recipient_telegram_id) DO UPDATE SET
                       telegram_message_id = excluded.telegram_message_id,
                       delivered_at = excluded.delivered_at""",
                (message_id, recipient_id, telegram_message_id, now_text),
            )
            cursor = await connection.execute(
                """UPDATE anonymous_delivery_outbox
                   SET status = 'sent', telegram_message_id = ?,
                       last_error = NULL, updated_at = ?
                   WHERE message_id = ? AND recipient_telegram_id = ?""",
                (telegram_message_id, now_text, message_id, recipient_id),
            )
            if cursor.rowcount != 1:
                await cursor.close()
                raise RuntimeError("Anonymous delivery outbox record is missing")
            await cursor.close()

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
