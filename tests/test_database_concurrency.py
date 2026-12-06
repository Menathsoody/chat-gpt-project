"""Cross-connection tests for SQLite initialization."""
import asyncio

import pytest

from tg_system.core.database import Database


@pytest.mark.asyncio
async def test_two_process_connections_can_initialize_same_file(tmp_path):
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
        assert [row["version"] for row in first_versions] == [1]
        assert [row["version"] for row in second_versions] == [1]
    finally:
        await asyncio.gather(first.close(), second.close())
