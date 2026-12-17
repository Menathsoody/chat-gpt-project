"""Persistence boundary for active Blackjack games."""
from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from tg_system.blackjack_bot.domain import Card, Game, Player
from tg_system.core.database import Database


def _encode(game: Game) -> str:
    return json.dumps(asdict(game), ensure_ascii=False, separators=(",", ":"))


def _decode(raw: str) -> Game:
    data: dict[str, Any] = json.loads(raw)
    players = [
        Player(
            name=player["name"],
            chips=int(player["chips"]),
            cards=[Card(**card) for card in player["cards"]],
            active=bool(player["active"]),
            is_human=bool(player["is_human"]),
            inventory=list(player["inventory"]),
            bust_limit=int(player.get("bust_limit", 25)),
        )
        for player in data["players"]
    ]
    return Game(
        telegram_id=int(data["telegram_id"]),
        round_number=int(data["round_number"]),
        players=players,
        deck=[Card(**card) for card in data["deck"]],
        turn_index=int(data["turn_index"]),
        phase=data["phase"],
        pending_items=list(data["pending_items"]),
        pending_choice=data["pending_choice"],
        pending_cards=[Card(**card) for card in data["pending_cards"]],
        event_name=data.get("event_name"),
        revealed=bool(data.get("revealed", False)),
        revision=int(data.get("revision", 0)),
        session_id=str(data.get("session_id") or "legacy"),
    )


class BlackjackService:
    """Serialize in-process game updates and persist each player's state."""

    def __init__(self, database: Database) -> None:
        self._database = database
        self.lock = asyncio.Lock()

    async def get(self, telegram_id: int) -> Game | None:
        row = await self._database.fetch_one(
            "SELECT state_json FROM blackjack_sessions WHERE telegram_id = ?",
            (telegram_id,),
        )
        return _decode(str(row["state_json"])) if row else None

    async def save(self, game: Game) -> None:
        await self._database.execute(
            """INSERT INTO blackjack_sessions (telegram_id, state_json, updated_at)
               VALUES (?, ?, ?)
               ON CONFLICT(telegram_id) DO UPDATE SET
                   state_json = excluded.state_json,
                   updated_at = excluded.updated_at""",
            (game.telegram_id, _encode(game), datetime.now(UTC).isoformat()),
        )

    async def delete(self, telegram_id: int) -> None:
        await self._database.execute(
            "DELETE FROM blackjack_sessions WHERE telegram_id = ?",
            (telegram_id,),
        )
