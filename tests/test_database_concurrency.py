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

        expected_versions = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]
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
