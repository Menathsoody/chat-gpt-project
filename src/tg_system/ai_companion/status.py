"""Periodic llama.cpp health reporting for the Admin Bot."""

import asyncio
from datetime import UTC, datetime

from tg_system.ai_companion.client import LlamaCppClient
from tg_system.core.database import Database


async def run_status_reporter(
    database: Database,
    client: LlamaCppClient,
    *,
    mode: str,
    model: str,
    interval: float = 30.0,
) -> None:
    """Persist the latest API health result until the Companion process stops."""
    if interval <= 0:
        raise ValueError("Health reporting interval must be positive")
    while True:
        try:
            await client.health()
        except Exception as exc:
            status = "unavailable"
            detail = type(exc).__name__
        else:
            status = "available"
            detail = None

        await database.execute(
            """INSERT INTO companion_server_status
               (id, mode, model, status, checked_at, detail)
               VALUES (1, ?, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET
                   mode = excluded.mode,
                   model = excluded.model,
                   status = excluded.status,
                   checked_at = excluded.checked_at,
                   detail = excluded.detail""",
            (mode, model, status, datetime.now(UTC).isoformat(), detail),
        )
        await asyncio.sleep(interval)
