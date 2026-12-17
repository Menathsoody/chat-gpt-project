"""Persistent CAPTCHA challenge state transitions."""

import random
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from tg_system.core.access import AccessService
from tg_system.core.database import Database


class CaptchaService:
    """Manage one independent, restart-safe challenge schedule per user."""

    def __init__(
        self,
        database: Database,
        *,
        randint: Callable[[int, int], int] = random.randint,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._database = database
        self._access = AccessService(database)
        self._randint = randint
        self._now = now or (lambda: datetime.now(UTC))

    async def register(self, telegram_id: int) -> bool:
        """Register a whitelisted user and schedule their first challenge."""
        if not await self._access.can_use(telegram_id, "captcha"):
            return False
        await self._access.ensure_user(telegram_id)
        now = self._now()
        next_at = self._iso(now + self._interval())
        await self._database.execute(
            """INSERT OR IGNORE INTO captcha_state
               (telegram_id, next_task_at, task_status, updated_at)
               VALUES (?, ?, 'waiting', ?)""",
            (telegram_id, next_at, self._iso(now)),
        )
        return True

    async def due_user_ids(self, limit: int = 100) -> list[int]:
        """Return due or undelivered users, bounded to avoid unbounded work."""
        if not 1 <= limit <= 1000:
            raise ValueError("CAPTCHA scheduler batch limit must be between 1 and 1000")
        now = self._iso(self._now())
        rows = await self._database.fetch_all(
            """SELECT s.telegram_id FROM captcha_state AS s
               JOIN whitelist_entries AS w
                 ON w.telegram_id = s.telegram_id AND w.bot_name = 'captcha'
               WHERE (
                   (s.task_status = 'waiting' AND s.next_task_at <= ?)
                   OR
                   (s.task_status = 'active' AND s.delivery_state = 'pending'
                    AND s.task_message_id IS NULL AND s.next_task_at <= ?
                    AND s.task_expires_at > ?)
               )
                 AND NOT EXISTS (
                   SELECT 1 FROM user_blocks AS b
                   WHERE b.telegram_id = s.telegram_id
                     AND (b.bot_name IS NULL OR b.bot_name = 'captcha')
                     AND (b.expires_at IS NULL OR b.expires_at > ?)
                 )
               ORDER BY COALESCE(s.task_expires_at, s.next_task_at) LIMIT ?""",
            (now, now, now, now, limit),
        )
        return [int(row["telegram_id"]) for row in rows]

    async def activate_due(self, telegram_id: int) -> tuple[int, str] | None:
        """Atomically activate one due challenge; return number and expiry."""
        async with self._database.transaction() as connection:
            now = self._now()
            now_text = self._iso(now)
            cursor = await connection.execute(
                """SELECT s.challenge_number, s.task_expires_at
                   FROM captcha_state AS s
                   JOIN whitelist_entries AS w
                     ON w.telegram_id = s.telegram_id AND w.bot_name = 'captcha'
                   WHERE s.telegram_id = ? AND s.task_status = 'active'
                     AND s.delivery_state = 'pending'
                     AND s.task_message_id IS NULL AND s.next_task_at <= ?
                     AND s.task_expires_at > ?
                     AND NOT EXISTS (
                       SELECT 1 FROM user_blocks AS b
                       WHERE b.telegram_id = s.telegram_id
                         AND (b.bot_name IS NULL OR b.bot_name = 'captcha')
                         AND (b.expires_at IS NULL OR b.expires_at > ?)
                     )""",
                (telegram_id, now_text, now_text, now_text),
            )
            pending = await cursor.fetchone()
            await cursor.close()
            if pending is not None:
                cursor = await connection.execute(
                    """UPDATE captcha_state SET delivery_state = 'sending', updated_at = ?
                       WHERE telegram_id = ? AND task_status = 'active'
                         AND delivery_state = 'pending' AND task_message_id IS NULL
                         AND challenge_number = ? AND task_expires_at = ?""",
                    (
                        now_text, telegram_id, int(pending["challenge_number"]),
                        str(pending["task_expires_at"]),
                    ),
                )
                claimed = cursor.rowcount == 1
                await cursor.close()
                if claimed:
                    return (
                        int(pending["challenge_number"]),
                        str(pending["task_expires_at"]),
                    )
                return None

            expires = now + timedelta(minutes=30)
            number = self._randint(0, 99)
            cursor = await connection.execute(
                """UPDATE captcha_state
                   SET task_status = 'active', challenge_number = ?,
                       task_expires_at = ?, task_message_id = NULL,
                       task_delivered_at = NULL, delivery_state = 'sending',
                       updated_at = ?
                   WHERE telegram_id = ? AND task_status = 'waiting'
                     AND next_task_at <= ?
                     AND EXISTS (
                       SELECT 1 FROM whitelist_entries
                       WHERE telegram_id = ? AND bot_name = 'captcha'
                     )
                     AND NOT EXISTS (
                       SELECT 1 FROM user_blocks
                       WHERE telegram_id = ?
                         AND (bot_name IS NULL OR bot_name = 'captcha')
                         AND (expires_at IS NULL OR expires_at > ?)
                     )""",
                (number, self._iso(expires), now_text, telegram_id,
                 now_text, telegram_id, telegram_id, now_text),
            )
            activated = cursor.rowcount == 1
            await cursor.close()
        return (number, self._iso(expires)) if activated else None

    async def set_task_message_id(
        self,
        telegram_id: int,
        message_id: int,
        *,
        challenge_number: int,
        task_expires_at: str,
    ) -> bool:
        """Persist delivery only if the same challenge is still active."""
        async with self._database.transaction() as connection:
            now = self._now()
            delivered_at = self._iso(now)
            expires_at = self._iso(now + timedelta(minutes=30))
            cursor = await connection.execute(
                """UPDATE captcha_state
                   SET task_message_id = ?, task_delivered_at = ?,
                       task_expires_at = ?, delivery_state = 'delivered', updated_at = ?
                   WHERE telegram_id = ? AND task_status = 'active'
                     AND delivery_state = 'sending'
                     AND challenge_number = ? AND task_expires_at = ?
                     AND task_message_id IS NULL""",
                (
                    message_id, delivered_at, expires_at, delivered_at,
                    telegram_id, challenge_number, task_expires_at,
                ),
            )
            changed = cursor.rowcount
            await cursor.close()
            if changed == 1:
                return True

            # A commit may succeed even if the caller observes a transient error.
            # Treat the same already-persisted Telegram message ID as success.
            cursor = await connection.execute(
                """SELECT 1 FROM captcha_state
                   WHERE telegram_id = ? AND task_status = 'active'
                     AND delivery_state = 'delivered'
                     AND challenge_number = ? AND task_message_id = ?
                     AND task_delivered_at IS NOT NULL""",
                (telegram_id, challenge_number, message_id),
            )
            existing = await cursor.fetchone()
            await cursor.close()
            return existing is not None

    async def answer(self, telegram_id: int, raw_answer: str) -> dict[str, object]:
        """Apply an answer once, including expiry and score update atomically."""
        async with self._database.transaction() as connection:
            now = self._now()
            now_text = self._iso(now)
            cursor = await connection.execute(
                """SELECT 1 FROM whitelist_entries AS w
                   WHERE w.telegram_id = ? AND w.bot_name = 'captcha'
                     AND NOT EXISTS (
                       SELECT 1 FROM user_blocks AS b
                       WHERE b.telegram_id = w.telegram_id
                         AND (b.bot_name IS NULL OR b.bot_name = 'captcha')
                         AND (b.expires_at IS NULL OR b.expires_at > ?)
                     )""",
                (telegram_id, now_text),
            )
            allowed = await cursor.fetchone() is not None
            await cursor.close()
            if not allowed:
                return {"status": "forbidden"}

            cursor = await connection.execute(
                """SELECT challenge_number, task_expires_at, task_message_id,
                          task_delivered_at, delivery_state
                   FROM captcha_state
                   WHERE telegram_id = ? AND task_status = 'active'""",
                (telegram_id,),
            )
            row = await cursor.fetchone()
            await cursor.close()
            if row is None:
                return {"status": "inactive"}

            message_id = row["task_message_id"]
            expiry = datetime.fromisoformat(str(row["task_expires_at"]))
            if (
                row["delivery_state"] in ("delivered", "uncertain", "pending")
                and expiry <= now
            ):
                next_at = self._iso(now + self._interval())
                await self._close_task(connection, telegram_id, next_at, now)
                return {"status": "expired", "message_id": message_id}

            try:
                parsed = int(raw_answer.strip())
            except (TypeError, ValueError):
                parsed = None
            if parsed != row["challenge_number"]:
                return {"status": "incorrect", "message_id": message_id}

            next_at = self._iso(now + self._interval())
            await connection.execute(
                """INSERT INTO captcha_scores (telegram_id, points, updated_at)
                   VALUES (?, 1, ?)
                   ON CONFLICT(telegram_id) DO UPDATE SET
                       points = captcha_scores.points + 1,
                       updated_at = excluded.updated_at""",
                (telegram_id, self._iso(now)),
            )
            await self._close_task(connection, telegram_id, next_at, now)
            cursor = await connection.execute(
                "SELECT points FROM captcha_scores WHERE telegram_id = ?",
                (telegram_id,),
            )
            score = await cursor.fetchone()
            await cursor.close()
            return {
                "status": "correct",
                "points": int(score["points"]),
                "message_id": message_id,
                "next_task_at": next_at,
            }

    async def expire_due(self, limit: int = 100) -> list[dict[str, int | None]]:
        """Close a bounded batch atomically and return eligible notification targets."""
        if not 1 <= limit <= 1000:
            raise ValueError("CAPTCHA expiry batch limit must be between 1 and 1000")
        expired: list[dict[str, int | None]] = []

        # Read time only after acquiring the write lock to avoid stale expiry checks.
        async with self._database.transaction() as connection:
            now = self._now()
            now_text = self._iso(now)
            cursor = await connection.execute(
                """SELECT s.telegram_id, s.task_message_id, s.task_expires_at,
                          CASE WHEN EXISTS (
                              SELECT 1 FROM whitelist_entries AS w
                              WHERE w.telegram_id = s.telegram_id
                                AND w.bot_name = 'captcha'
                          ) AND NOT EXISTS (
                              SELECT 1 FROM user_blocks AS b
                              WHERE b.telegram_id = s.telegram_id
                                AND (b.bot_name IS NULL OR b.bot_name = 'captcha')
                                AND (b.expires_at IS NULL OR b.expires_at > ?)
                          ) THEN 1 ELSE 0 END AS can_notify
                   FROM captcha_state AS s
                   WHERE s.task_status = 'active'
                     AND s.delivery_state IN ('delivered', 'uncertain', 'pending')
                     AND s.task_expires_at <= ?
                   ORDER BY s.task_expires_at, s.telegram_id LIMIT ?""",
                (now_text, now_text, limit),
            )
            rows = await cursor.fetchall()
            await cursor.close()

            for row in rows:
                telegram_id = int(row["telegram_id"])
                next_at = self._iso(now + self._interval())
                closed = await self._close_task(
                    connection,
                    telegram_id,
                    next_at,
                    now,
                    expected_expiry=str(row["task_expires_at"]),
                    expired_at=now_text,
                )
                if closed and row["can_notify"]:
                    expired.append({
                        "telegram_id": telegram_id,
                        "message_id": (
                            int(row["task_message_id"])
                            if row["task_message_id"] is not None
                            else None
                        ),
                    })
        return expired

    async def defer_failed_delivery(
        self,
        telegram_id: int,
        *,
        challenge_number: int,
        task_expires_at: str,
        retry_delay: timedelta = timedelta(minutes=1),
    ) -> None:
        """Delay retry of the exact challenge without invalidating possible delivery."""
        if retry_delay <= timedelta(0):
            raise ValueError("retry_delay must be positive")
        async with self._database.transaction() as connection:
            now = self._now()
            now_text = self._iso(now)
            expires_at = datetime.fromisoformat(task_expires_at)
            retry_at = now + retry_delay
            # The original expiry is only a provisional guard until Telegram
            # confirms delivery. Keep the same challenge retryable even when
            # its backoff reaches or exceeds that provisional 30-minute window.
            retry_expiry = (
                retry_at + timedelta(minutes=30)
                if retry_at >= expires_at
                else expires_at
            )
            cursor = await connection.execute(
                """UPDATE captcha_state
                   SET next_task_at = ?, task_expires_at = ?,
                       delivery_state = 'pending', updated_at = ?
                   WHERE telegram_id = ? AND task_status = 'active'
                     AND delivery_state = 'sending'
                     AND challenge_number = ? AND task_expires_at = ?
                     AND task_message_id IS NULL""",
                (
                    self._iso(retry_at), self._iso(retry_expiry), now_text,
                    telegram_id, challenge_number, task_expires_at,
                ),
            )
            await cursor.close()

    async def abandon_permanently_failed_delivery(
        self,
        telegram_id: int,
        *,
        challenge_number: int,
        task_expires_at: str,
    ) -> bool:
        """Close a challenge after a permanent Telegram rejection."""
        async with self._database.transaction() as connection:
            now = self._now()
            now_text = self._iso(now)
            cursor = await connection.execute(
                """UPDATE captcha_state
                   SET task_status = 'waiting', next_task_at = ?,
                       challenge_number = NULL, task_expires_at = NULL,
                       task_message_id = NULL, task_delivered_at = NULL,
                       delivery_state = 'pending', updated_at = ?
                   WHERE telegram_id = ? AND task_status = 'active'
                     AND delivery_state = 'sending' AND task_message_id IS NULL
                     AND challenge_number = ? AND task_expires_at = ?""",
                (self._iso(now + self._interval()), now_text, telegram_id,
                 challenge_number, task_expires_at),
            )
            changed = cursor.rowcount == 1
            await cursor.close()
            return changed

    async def mark_delivery_uncertain(
        self,
        telegram_id: int,
        *,
        challenge_number: int,
        task_expires_at: str,
    ) -> None:
        """Stop automatic retries when Telegram may already have accepted the send."""
        async with self._database.transaction() as connection:
            now = self._now()
            now_text = self._iso(now)
            cursor = await connection.execute(
                """UPDATE captcha_state
                   SET delivery_state = 'uncertain', task_expires_at = ?, updated_at = ?
                   WHERE telegram_id = ? AND task_status = 'active'
                     AND delivery_state = 'sending'
                     AND challenge_number = ? AND task_expires_at = ?
                     AND task_message_id IS NULL""",
                (
                    self._iso(now + timedelta(minutes=30)), now_text, telegram_id,
                    challenge_number, task_expires_at,
                ),
            )
            await cursor.close()

    async def recover_uncertain_deliveries(self) -> int:
        """Convert sends left in-flight by a previous process into non-retryable tasks."""
        async with self._database.transaction() as connection:
            now = self._now()
            now_text = self._iso(now)
            cursor = await connection.execute(
                """UPDATE captcha_state
                   SET delivery_state = 'uncertain', task_expires_at = ?, updated_at = ?
                   WHERE task_status = 'active' AND delivery_state = 'sending'
                     AND task_message_id IS NULL""",
                (self._iso(now + timedelta(minutes=30)), now_text),
            )
            changed = cursor.rowcount
            await cursor.close()
            return changed

    async def score(self, telegram_id: int) -> int:
        row = await self._database.fetch_one(
            "SELECT points FROM captcha_scores WHERE telegram_id = ?", (telegram_id,)
        )
        return int(row["points"]) if row else 0

    async def _close_task(
        self,
        connection,
        telegram_id: int,
        next_at: str,
        now: datetime,
        *,
        expected_expiry: str | None = None,
        expired_at: str | None = None,
    ) -> bool:
        query = """UPDATE captcha_state SET task_status = 'waiting', next_task_at = ?,
                   challenge_number = NULL, task_expires_at = NULL, task_message_id = NULL,
                   task_delivered_at = NULL, delivery_state = 'pending', updated_at = ?
                   WHERE telegram_id = ? AND task_status = 'active'"""
        parameters: tuple[object, ...] = (next_at, self._iso(now), telegram_id)
        if expected_expiry is not None:
            query += " AND task_expires_at = ? AND task_expires_at <= ?"
            parameters += (expected_expiry, expired_at)
        cursor = await connection.execute(query, parameters)
        changed = cursor.rowcount == 1
        await cursor.close()
        return changed

    def _interval(self) -> timedelta:
        return timedelta(seconds=self._randint(5 * 60 * 60, 8 * 60 * 60))

    @staticmethod
    def _iso(value: datetime) -> str:
        if value.tzinfo is None:
            raise ValueError("Captcha clock must return timezone-aware datetimes")
        return value.astimezone(UTC).isoformat()
