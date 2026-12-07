"""Cross-connection tests for SQLite initialization."""
import asyncio

import pytest

from tg_system.core.database import Database


@pytest.mark.asyncio
async def test_two_connections_can_initialize_same_file(tmp_path):
    database_path = tmp_path / "shared.sqlite3"
    first = Database(database_path)
    second = Database(database_path)

    await asyncio.gather(first.open(), second.open())
    try:
        first_versions = await first.fetch_all(
            "SELECT version FROM schema_migrations ORDER BY version"
        )
        second_versions = await second.fetch_all(
            "SELECT version FROM schema_migrations ORDER BY version"
        )

        expected_versions = [1, 2, 3, 4, 5, 6, 7, 8, 9]
        assert [row["version"] for row in first_versions] == expected_versions
        assert [row["version"] for row in second_versions] == expected_versions
    finally:
        await asyncio.gather(first.close(), second.close())



@pytest.mark.asyncio
async def test_two_connections_serialize_concurrent_writes_without_lost_updates(tmp_path):
    database_path = tmp_path / "concurrent-writes.sqlite3"
    first = Database(database_path)
    second = Database(database_path)
    await asyncio.gather(first.open(), second.open())
    try:
        await first.execute("CREATE TABLE counter (value INTEGER NOT NULL)")
        await first.execute("INSERT INTO counter (value) VALUES (0)")

        async def increment(database: Database) -> None:
            async with database.transaction() as connection:
                cursor = await connection.execute(
                    "UPDATE counter SET value = value + 1"
                )
                await cursor.close()

        await asyncio.gather(
            *(increment(first) for _ in range(50)),
            *(increment(second) for _ in range(50)),
        )

        row = await first.fetch_one("SELECT value FROM counter")
        assert row is not None
        assert row["value"] == 100
    finally:
        await asyncio.gather(first.close(), second.close())


@pytest.mark.asyncio
async def test_cancelled_begin_immediate_rolls_back_after_lock_release(
    tmp_path, monkeypatch
):
    database_path = tmp_path / "cancelled-begin.sqlite3"
    first = Database(database_path, busy_timeout_ms=5000)
    second = Database(database_path, busy_timeout_ms=5000)
    await asyncio.gather(first.open(), second.open())
    try:
        first_transaction = first.transaction()
        await first_transaction.__aenter__()

        begin_started = asyncio.Event()
        original_execute = second._connection.execute

        async def tracked_execute(query, parameters=()):
            if query == "BEGIN IMMEDIATE":
                begin_started.set()
            return await original_execute(query, parameters)

        monkeypatch.setattr(second._connection, "execute", tracked_execute)

        async def use_second_connection():
            async with second.transaction():
                pass

        task = asyncio.create_task(use_second_connection())
        await asyncio.wait_for(begin_started.wait(), timeout=1)
        task.cancel()

        # Release the first connection so the queued BEGIN can finish and the
        # cancellation cleanup can roll it back on the second connection.
        await first_transaction.__aexit__(None, None, None)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2)

        assert not second._connection.in_transaction
        row = await second.fetch_one("SELECT 1 AS value")
        assert row["value"] == 1
    finally:
        if first._connection is not None and first._connection.in_transaction:
            await first._connection.rollback()
        await asyncio.gather(first.close(), second.close())
