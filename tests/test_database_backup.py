"""Tests for online SQLite backup creation and integrity verification."""

import os
import sqlite3
import stat

import pytest


@pytest.mark.asyncio
async def test_backup_is_created_and_integrity_checked(database, tmp_path) -> None:
    await database.execute(
        "INSERT INTO users (telegram_id, created_at, updated_at) VALUES (?, ?, ?)",
        (123, "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
    )
    backup = await database.backup_to(tmp_path / "backups" / "test.sqlite3")
    if os.name != "nt":
        assert stat.S_IMODE(backup.stat().st_mode) == 0o600

    connection = sqlite3.connect(backup)
    try:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert connection.execute(
            "SELECT telegram_id FROM users"
        ).fetchone()[0] == 123
    finally:
        connection.close()


@pytest.mark.asyncio
async def test_concurrent_backups_use_independent_temporary_files(database, tmp_path) -> None:
    import asyncio

    destination = tmp_path / "backups" / "shared.sqlite3"
    results = await asyncio.gather(
        database.backup_to(destination),
        database.backup_to(destination),
    )

    assert results == [destination.resolve(), destination.resolve()]
    connection = sqlite3.connect(destination)
    try:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        connection.close()


@pytest.mark.asyncio
async def test_backup_rejects_active_database_path_without_damaging_connection(database) -> None:
    with pytest.raises(ValueError, match="active database file"):
        await database.backup_to(database.path)

    row = await database.fetch_one("SELECT 1 AS value")
    assert row["value"] == 1


@pytest.mark.asyncio
async def test_backup_verification_supports_uri_special_characters_in_path(
    database, tmp_path
) -> None:
    destination = tmp_path / "folder #1" / "backup-copy.sqlite3"
    backup = await database.backup_to(destination)

    assert backup == destination.resolve()
    with sqlite3.connect(backup) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"



@pytest.mark.asyncio
async def test_backup_rejects_foreign_key_violations(database, tmp_path) -> None:
    cursor = await database._connection.execute("PRAGMA foreign_keys = OFF")
    await cursor.close()
    await database.execute(
        """INSERT INTO whitelist_entries (telegram_id, bot_name, created_at)
           VALUES (?, 'captcha', '2026-01-01T00:00:00Z')""",
        (987654,),
    )

    destination = tmp_path / "invalid-backup.sqlite3"
    with pytest.raises(RuntimeError, match="foreign_key_check"):
        await database.backup_to(destination)

    assert not destination.exists()



@pytest.mark.asyncio
async def test_backup_rejects_active_database_sidecars(database) -> None:
    for suffix in ("-wal", "-shm"):
        destination = database.path.with_name(database.path.name + suffix)
        with pytest.raises(ValueError, match="active database file or its sidecars"):
            await database.backup_to(destination)

    row = await database.fetch_one("SELECT 1 AS value")
    assert row["value"] == 1



@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink permissions vary on Windows")
async def test_backup_rejects_symlink_destination(database, tmp_path) -> None:
    destination = tmp_path / "backup-link.sqlite3"
    destination.symlink_to(database.path)

    with pytest.raises(ValueError, match="must not be a symlink"):
        await database.backup_to(destination)

    row = await database.fetch_one("SELECT 1 AS value")
    assert row["value"] == 1
