"""Migration tests for durable CAPTCHA delivery state."""

import sqlite3

import pytest

from tg_system.core.database import _MIGRATIONS, Database


@pytest.mark.asyncio
async def test_migration_marks_legacy_active_deliveries_as_uncertain(tmp_path):
    path = tmp_path / "legacy-captcha.sqlite3"
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            """CREATE TABLE schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL
            )"""
        )
        for version, statements in _MIGRATIONS[:-1]:
            for statement in statements:
                connection.execute(statement)
            connection.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (version, "2026-01-01T00:00:00+00:00"),
            )

        connection.executemany(
            """INSERT INTO users (telegram_id, created_at, updated_at)
               VALUES (?, '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')""",
            [(101,), (102,), (103,)],
        )
        connection.executemany(
            """INSERT INTO captcha_state
               (telegram_id, next_task_at, task_status, challenge_number,
                task_expires_at, task_message_id, updated_at, task_delivered_at)
               VALUES (?, '2026-01-01T01:00:00+00:00', ?, ?, ?, ?, 
                       '2026-01-01T00:00:00+00:00', ?)""",
            [
                (101, "active", 42, "2026-01-01T00:30:00+00:00", None, None),
                (
                    102, "active", 17, "2026-01-01T00:30:00+00:00", 555,
                    "2026-01-01T00:00:00+00:00",
                ),
                (103, "waiting", None, None, None, None),
            ],
        )
        connection.commit()
    finally:
        connection.close()

    database = Database(path)
    await database.open()
    try:
        rows = await database.fetch_all(
            "SELECT telegram_id, delivery_state FROM captcha_state ORDER BY telegram_id"
        )
        assert [(row["telegram_id"], row["delivery_state"]) for row in rows] == [
            (101, "uncertain"),
            (102, "delivered"),
            (103, "pending"),
        ]
    finally:
        await database.close()
