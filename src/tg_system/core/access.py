"""Shared access-control queries for bots using the common SQLite database."""

from datetime import UTC, datetime

from tg_system.core.database import Database

WHITELISTED_BOTS = frozenset({"anonymous", "captcha"})
BLOCKABLE_BOTS = frozenset({"admin", "blackjack", "companion", "anonymous", "captcha"})


class AccessService:
    """Keep whitelist and block rules centralized in the shared database."""

    def __init__(self, database: Database) -> None:
        self._database = database

    async def ensure_user(self, telegram_id: int) -> None:
        self._validate_id(telegram_id)
        now = self._now()
        await self._database.execute(
            """INSERT INTO users (telegram_id, created_at, updated_at)
               VALUES (?, ?, ?)
               ON CONFLICT(telegram_id) DO UPDATE SET updated_at = excluded.updated_at""",
            (telegram_id, now, now),
        )

    async def add_to_whitelist(self, telegram_id: int, bot_names: tuple[str, ...]) -> int:
        self._validate_id(telegram_id)
        if not bot_names or any(name not in WHITELISTED_BOTS for name in bot_names):
            raise ValueError("Whitelist is available only for anonymous and captcha")
        await self.ensure_user(telegram_id)
        inserted = 0
        async with self._database.transaction() as connection:
            for bot_name in dict.fromkeys(bot_names):
                cursor = await connection.execute(
                    """INSERT OR IGNORE INTO whitelist_entries
                       (telegram_id, bot_name, created_at) VALUES (?, ?, ?)""",
                    (telegram_id, bot_name, self._now()),
                )
                inserted += max(cursor.rowcount, 0)
                await cursor.close()
        return inserted

    async def remove_from_whitelist(self, telegram_id: int, bot_name: str) -> bool:
        self._validate_id(telegram_id)
        if bot_name not in WHITELISTED_BOTS:
            raise ValueError("Whitelist is available only for anonymous and captcha")
        return await self._database.execute(
            "DELETE FROM whitelist_entries WHERE telegram_id = ? AND bot_name = ?",
            (telegram_id, bot_name),
        ) > 0

    async def list_whitelist(self, bot_name: str | None = None) -> list[dict[str, int | str]]:
        if bot_name is not None and bot_name not in WHITELISTED_BOTS:
            raise ValueError("Whitelist is available only for anonymous and captcha")
        if bot_name is None:
            rows = await self._database.fetch_all(
                """SELECT telegram_id, bot_name, created_at
                   FROM whitelist_entries ORDER BY bot_name, telegram_id"""
            )
        else:
            rows = await self._database.fetch_all(
                """SELECT telegram_id, bot_name, created_at
                   FROM whitelist_entries WHERE bot_name = ? ORDER BY telegram_id""",
                (bot_name,),
            )
        return [
            {"telegram_id": int(row["telegram_id"]), "bot_name": str(row["bot_name"]),
             "created_at": str(row["created_at"])}
            for row in rows
        ]

    async def whitelist_status(self, telegram_id: int) -> list[str]:
        self._validate_id(telegram_id)
        rows = await self._database.fetch_all(
            "SELECT bot_name FROM whitelist_entries WHERE telegram_id = ? ORDER BY bot_name",
            (telegram_id,),
        )
        return [str(row["bot_name"]) for row in rows]

    async def set_block(
        self,
        telegram_id: int,
        bot_name: str | None,
        reason: str | None = None,
        expires_at: str | None = None,
    ) -> int:
        self._validate_id(telegram_id)
        if bot_name is not None and bot_name not in BLOCKABLE_BOTS:
            raise ValueError("Unknown bot name")
        await self.ensure_user(telegram_id)
        return await self._database.execute(
            """INSERT INTO user_blocks
               (telegram_id, bot_name, reason, created_at, expires_at)
               VALUES (?, ?, ?, ?, ?)""",
            (telegram_id, bot_name, (reason or "")[:500] or None, self._now(), expires_at),
        )

    async def clear_blocks(self, telegram_id: int, bot_name: str | None = None) -> int:
        self._validate_id(telegram_id)
        if bot_name is not None and bot_name not in BLOCKABLE_BOTS:
            raise ValueError("Unknown bot name")
        if bot_name is None:
            return await self._database.execute(
                "DELETE FROM user_blocks WHERE telegram_id = ?", (telegram_id,)
            )
        return await self._database.execute(
            """DELETE FROM user_blocks
               WHERE telegram_id = ? AND bot_name = ?""",
            (telegram_id, bot_name),
        )

    async def can_use(self, telegram_id: int, bot_name: str) -> bool:
        """Check current block and, where required, whitelist state from SQLite."""
        if await self.is_blocked(telegram_id, bot_name):
            return False
        if bot_name not in WHITELISTED_BOTS:
            return True
        row = await self._database.fetch_one(
            """SELECT 1 FROM whitelist_entries
               WHERE telegram_id = ? AND bot_name = ? LIMIT 1""",
            (telegram_id, bot_name),
        )
        return row is not None

    async def is_blocked(self, telegram_id: int, bot_name: str) -> bool:
        self._validate_id(telegram_id)
        if bot_name not in BLOCKABLE_BOTS:
            raise ValueError("Unknown bot name")
        now = self._now()
        row = await self._database.fetch_one(
            """SELECT 1 FROM user_blocks
               WHERE telegram_id = ?
                 AND (bot_name IS NULL OR bot_name = ?)
                 AND (expires_at IS NULL OR expires_at > ?)
               LIMIT 1""",
            (telegram_id, bot_name, now),
        )
        return row is not None

    async def block_status(self, telegram_id: int) -> list[dict[str, str | None]]:
        self._validate_id(telegram_id)
        rows = await self._database.fetch_all(
            """SELECT bot_name, reason, created_at, expires_at
               FROM user_blocks WHERE telegram_id = ?
                 AND (expires_at IS NULL OR expires_at > ?)
               ORDER BY created_at DESC""",
            (telegram_id, self._now()),
        )
        return [
            {"bot_name": row["bot_name"], "reason": row["reason"],
             "created_at": row["created_at"], "expires_at": row["expires_at"]}
            for row in rows
        ]

    @staticmethod
    def _validate_id(telegram_id: int) -> None:
        if isinstance(telegram_id, bool) or not 0 < telegram_id <= 9_223_372_036_854_775_807:
            raise ValueError("Telegram ID must be a positive 64-bit integer")

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat()
