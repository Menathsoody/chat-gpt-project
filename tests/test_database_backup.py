"""Tests for online SQLite backup creation and integrity verification."""

import sqlite3

import pytest


@pytest.mark.asyncio
async def test_backup_is_created_and_integrity_checked(database, tmp_path) -> None:
    await database.execute(
        "INSERT INTO users (telegram_id, created_at, updated_at) VALUES (?, ?, ?)",
        (123, "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
    )
    backup = await database.backup_to(tmp_path / "backups" / "test.sqlite3")

    connection = sqlite3.connect(backup)
    try:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert connection.execute(
            "SELECT telegram_id FROM users"
        ).fetchone()[0] == 123
    finally:
        connection.close()
