"""Tests for database initialization and transaction behavior."""

import asyncio
import os
import sqlite3
import stat

import aiosqlite
import pytest

from tg_system.core.database import Database, _MIGRATIONS


@pytest.mark.asyncio
async def test_open_applies_initial_schema(database):
    row = await database.fetch_one(
        "SELECT version FROM schema_migrations WHERE version = ?",
        (1,),
    )
    assert row is not None
    assert row["version"] == 1

    rows = await database.fetch_all(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    )
    table_names = {row["name"] for row in rows}
    assert {"users", "whitelist_entries", "user_blocks", "bot_activity"} <= table_names


@pytest.mark.asyncio
async def test_transaction_rolls_back_on_error(database):
    with pytest.raises(RuntimeError, match="force rollback"):
        async with database.transaction() as connection:
            await connection.execute(
                """INSERT INTO users (telegram_id, created_at, updated_at)
                VALUES (?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')""",
                (123456,),
            )
            raise RuntimeError("force rollback")

    row = await database.fetch_one(
        "SELECT telegram_id FROM users WHERE telegram_id = ?",
        (123456,),
    )
    assert row is None


@pytest.mark.asyncio
async def test_execute_and_fetch(database):
    affected = await database.execute(
        """INSERT INTO users (telegram_id, created_at, updated_at)
        VALUES (?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')""",
        (987654,),
    )
    row = await database.fetch_one(
        "SELECT telegram_id FROM users WHERE telegram_id = ?",
        (987654,),
    )
    assert affected == 1
    assert row is not None
    assert row["telegram_id"] == 987654


@pytest.mark.asyncio
async def test_database_operation_waiting_for_close_does_not_use_closed_connection(database):
    await database._lock.acquire()
    close_task = asyncio.create_task(database.close())
    await asyncio.sleep(0)
    fetch_task = __import__("asyncio").create_task(
        database.fetch_one("SELECT 1 AS value")
    )
    await asyncio.sleep(0)
    database._lock.release()

    await close_task
    with pytest.raises(RuntimeError, match="Database is not open"):
        await fetch_task


@pytest.mark.asyncio
async def test_database_and_wal_files_are_owner_only_on_posix(database):
    if os.name == "nt":
        pytest.skip("POSIX permission bits are not portable to Windows")

    candidates = [
        database.path,
        database.path.with_name(database.path.name + "-wal"),
        database.path.with_name(database.path.name + "-shm"),
    ]
    for path in candidates:
        if path.exists():
            assert stat.S_IMODE(path.stat().st_mode) == 0o600



@pytest.mark.asyncio
async def test_execute_rolls_back_when_commit_fails(database):
    await database.execute(
        """CREATE TABLE deferred_children (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL
                REFERENCES users(telegram_id) DEFERRABLE INITIALLY DEFERRED
        )"""
    )

    with pytest.raises(sqlite3.IntegrityError):
        await database.execute(
            "INSERT INTO deferred_children (id, user_id) VALUES (1, 123456)"
        )

    assert not database._connection.in_transaction
    row = await database.fetch_one("SELECT id FROM deferred_children WHERE id = 1")
    assert row is None

    await database.execute(
        """INSERT INTO users (telegram_id, created_at, updated_at)
        VALUES (?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')""",
        (123456,),
    )


@pytest.mark.asyncio
async def test_transaction_rolls_back_when_commit_fails(database):
    await database.execute(
        """CREATE TABLE deferred_children (
            id INTEGER PRIMARY KEY,
            user_id INTEGER NOT NULL
                REFERENCES users(telegram_id) DEFERRABLE INITIALLY DEFERRED
        )"""
    )

    with pytest.raises(sqlite3.IntegrityError):
        async with database.transaction() as connection:
            await connection.execute(
                "INSERT INTO deferred_children (id, user_id) VALUES (1, 654321)"
            )

    assert not database._connection.in_transaction
    row = await database.fetch_one("SELECT id FROM deferred_children WHERE id = 1")
    assert row is None



@pytest.mark.asyncio
async def test_execute_rolls_back_when_statement_execution_fails(database):
    await database.execute(
        """INSERT INTO users (telegram_id, created_at, updated_at)
        VALUES (?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')""",
        (246810,),
    )

    with pytest.raises(sqlite3.IntegrityError):
        await database.execute(
            """INSERT INTO users (telegram_id, created_at, updated_at)
            VALUES (?, '2026-01-02T00:00:00Z', '2026-01-02T00:00:00Z')""",
            (246810,),
        )

    assert not database._connection.in_transaction
    row = await database.fetch_one(
        "SELECT created_at FROM users WHERE telegram_id = ?", (246810,)
    )
    assert row["created_at"] == "2026-01-01T00:00:00Z"



@pytest.mark.asyncio
async def test_database_open_rejects_directory_as_database_path(tmp_path) -> None:
    directory = tmp_path / "not-a-database"
    directory.mkdir()
    database = Database(directory)

    with pytest.raises(RuntimeError, match="must be a regular file"):
        await database.open()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink permissions vary on Windows")
async def test_database_open_rejects_symlink_path(database, tmp_path) -> None:
    link = tmp_path / "database-link.sqlite3"
    link.symlink_to(database.path)

    linked_database = Database(link)
    with pytest.raises(RuntimeError, match="must not be a symlink"):
        await linked_database.open()



@pytest.mark.asyncio
async def test_transaction_preserves_original_error_when_rollback_fails(
    database, monkeypatch
):
    async def fail_rollback(_self):
        raise RuntimeError("rollback failed")

    monkeypatch.setattr(aiosqlite.Connection, "rollback", fail_rollback)

    with pytest.raises(ValueError, match="original transaction failure"):
        async with database.transaction():
            raise ValueError("original transaction failure")


@pytest.mark.asyncio
async def test_execute_preserves_sql_error_when_rollback_fails(database, monkeypatch):
    await database.execute(
        """INSERT INTO users (telegram_id, created_at, updated_at)
           VALUES (?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')""",
        (13579,),
    )

    async def fail_rollback(_self):
        raise RuntimeError("rollback failed")

    monkeypatch.setattr(aiosqlite.Connection, "rollback", fail_rollback)

    with pytest.raises(sqlite3.IntegrityError):
        await database.execute(
            """INSERT INTO users (telegram_id, created_at, updated_at)
               VALUES (?, '2026-01-02T00:00:00Z', '2026-01-02T00:00:00Z')""",
            (13579,),
        )


@pytest.mark.asyncio
async def test_migration_preserves_original_error_when_rollback_fails(
    database, monkeypatch
):
    import tg_system.core.database as database_module

    async def fail_rollback(_self):
        raise RuntimeError("rollback failed")

    monkeypatch.setattr(aiosqlite.Connection, "rollback", fail_rollback)
    await database.execute("DELETE FROM schema_migrations")
    monkeypatch.setattr(
        database_module,
        "_MIGRATIONS",
        ((99, ("INVALID MIGRATION SQL",)),),
    )

    with pytest.raises(sqlite3.OperationalError, match="syntax error"):
        await database.apply_migrations()



@pytest.mark.asyncio
async def test_close_can_be_retried_after_connection_close_failure(database, monkeypatch):
    original_close = aiosqlite.Connection.close
    calls = 0

    async def flaky_close(connection):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("temporary close failure")
        await original_close(connection)

    monkeypatch.setattr(aiosqlite.Connection, "close", flaky_close)

    with pytest.raises(RuntimeError, match="temporary close failure"):
        await database.close()

    assert database.is_open
    await database.close()
    assert not database.is_open
    assert calls == 2



@pytest.mark.asyncio
async def test_open_preserves_original_error_when_connection_close_fails(
    tmp_path, monkeypatch
):
    database = Database(tmp_path / "open-failure.sqlite3")
    original_close = aiosqlite.Connection.close
    calls = 0

    async def flaky_close(connection):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("temporary close failure")
        await original_close(connection)

    async def fail_migrations(_self):
        raise ValueError("original migration failure")

    monkeypatch.setattr(aiosqlite.Connection, "close", flaky_close)
    monkeypatch.setattr(Database, "apply_migrations", fail_migrations)

    with pytest.raises(ValueError, match="original migration failure"):
        await database.open()

    assert database.is_open
    await database.close()
    assert not database.is_open
    assert calls == 2


@pytest.mark.asyncio
async def test_open_rejects_unknown_future_migration_version(tmp_path):
    path = tmp_path / "future-schema.sqlite3"
    initial = Database(path)
    await initial.open()
    await initial.close()
    with sqlite3.connect(path) as connection:
        connection.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (999, ?)",
            ("2026-12-07T00:00:00Z",),
        )

    reopened = Database(path)
    with pytest.raises(RuntimeError, match="unsupported or non-contiguous"):
        await reopened.open()

    assert not reopened.is_open


@pytest.mark.asyncio
async def test_open_rejects_gapped_migration_history(tmp_path):
    path = tmp_path / "gapped-schema.sqlite3"
    initial = Database(path)
    await initial.open()
    await initial.close()
    with sqlite3.connect(path) as connection:
        connection.execute("DELETE FROM schema_migrations WHERE version = 5")

    reopened = Database(path)
    with pytest.raises(RuntimeError, match="unsupported or non-contiguous"):
        await reopened.open()

    assert not reopened.is_open


@pytest.mark.asyncio
async def test_captcha_delivery_migration_backfills_deadline_from_message_delivery(
    tmp_path,
):
    path = tmp_path / "pre-delivery-timer.sqlite3"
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
                (version, "2026-12-07T00:00:00Z"),
            )
        connection.execute(
            """INSERT INTO users (telegram_id, created_at, updated_at)
               VALUES (123, '2026-12-07T10:00:00+00:00', '2026-12-07T10:00:00+00:00')"""
        )
        connection.execute(
            """INSERT INTO whitelist_entries (telegram_id, bot_name, created_at)
               VALUES (123, 'captcha', '2026-12-07T10:00:00+00:00')"""
        )
        connection.execute(
            """INSERT INTO captcha_state
               (telegram_id, next_task_at, task_status, challenge_number,
                task_expires_at, task_message_id, updated_at)
               VALUES (123, '2026-12-07T10:00:00+00:00', 'active', 42,
                       '2026-12-07T17:30:00+00:00', 456,
                       '2026-12-07T17:10:00+00:00')"""
        )
        connection.commit()
    finally:
        connection.close()

    database = Database(path)
    await database.open()
    try:
        row = await database.fetch_one(
            """SELECT task_delivered_at, task_expires_at FROM captcha_state
               WHERE telegram_id = 123"""
        )
        assert row["task_delivered_at"] == "2026-12-07T17:10:00+00:00"
        from datetime import datetime

        delivered = datetime.fromisoformat(row["task_delivered_at"])
        expires = datetime.fromisoformat(row["task_expires_at"])
        assert (expires - delivered) == __import__("datetime").timedelta(minutes=30)
    finally:
        await database.close()
