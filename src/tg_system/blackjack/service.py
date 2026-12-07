"""Persistence and invitation access for Blackjack sessions."""

import json
from datetime import UTC, datetime

from tg_system.blackjack.game import new_game
from tg_system.core.access import AccessService
from tg_system.core.database import Database


class BlackjackService:
    """Manage owner-issued invitations and one persistent solo game per player."""

    def __init__(self, database: Database, access: AccessService) -> None:
        self._database = database
        self._access = access

    async def invite(self, telegram_id: int, owner_id: int) -> None:
        if isinstance(telegram_id, bool) or not 0 < telegram_id <= 9_223_372_036_854_775_807:
            raise ValueError("Telegram ID must be a positive 64-bit integer")
        now = datetime.now(UTC).isoformat()
        async with self._database.transaction() as connection:
            await connection.execute(
                """INSERT INTO users (telegram_id, created_at, updated_at)
                   VALUES (?, ?, ?) ON CONFLICT(telegram_id) DO NOTHING""",
                (telegram_id, now, now),
            )
            await connection.execute(
                """INSERT INTO blackjack_invites
                   (telegram_id, invited_by, created_at, accepted_at)
                   VALUES (?, ?, ?, NULL)
                   ON CONFLICT(telegram_id) DO UPDATE SET
                       invited_by = excluded.invited_by,
                       created_at = excluded.created_at,
                       accepted_at = NULL""",
                (telegram_id, owner_id, now),
            )

    async def accept_invite(self, telegram_id: int) -> bool:
        now = datetime.now(UTC).isoformat()
        changed = await self._database.execute(
            """UPDATE blackjack_invites SET accepted_at = ?
               WHERE telegram_id = ? AND accepted_at IS NULL""",
            (now, telegram_id),
        )
        return changed > 0 or await self.has_access(telegram_id)

    async def has_access(self, telegram_id: int) -> bool:
        row = await self._database.fetch_one(
            "SELECT 1 FROM blackjack_invites WHERE telegram_id = ? AND accepted_at IS NOT NULL",
            (telegram_id,),
        )
        return row is not None and await self._access.can_use(telegram_id, "blackjack")

    async def start_game(self, telegram_id: int) -> dict:
        if not await self.has_access(telegram_id):
            raise PermissionError("Доступ выдаётся только по приглашению владельца.")
        state = new_game(telegram_id)
        now = datetime.now(UTC).isoformat()
        await self._database.execute(
            """INSERT INTO blackjack_sessions
               (telegram_id, state_json, status, created_at, updated_at)
               VALUES (?, ?, 'active', ?, ?)
               ON CONFLICT(telegram_id) DO UPDATE SET
                   state_json = excluded.state_json,
                   status = 'active',
                   created_at = excluded.created_at,
                   updated_at = excluded.updated_at""",
            (telegram_id, json.dumps(state, ensure_ascii=False), now, now),
        )
        return state

    async def get_game(self, telegram_id: int) -> dict | None:
        row = await self._database.fetch_one(
            "SELECT state_json FROM blackjack_sessions WHERE telegram_id = ? AND status = 'active'",
            (telegram_id,),
        )
        return json.loads(row["state_json"]) if row is not None else None

    async def save_game(self, telegram_id: int, state: dict) -> None:
        now = datetime.now(UTC).isoformat()
        status = "finished" if state.get("finished") else "active"
        await self._database.execute(
            """INSERT INTO blackjack_sessions
               (telegram_id, state_json, status, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(telegram_id) DO UPDATE SET
                   state_json = excluded.state_json,
                   status = excluded.status,
                   updated_at = excluded.updated_at""",
            (telegram_id, json.dumps(state, ensure_ascii=False), status, now, now),
        )
