"""Shared test fixtures."""
from collections.abc import AsyncIterator

import pytest_asyncio

from tg_system.core.database import Database


@pytest_asyncio.fixture
async def database(tmp_path) -> AsyncIterator[Database]:
    db = Database(tmp_path / "test.sqlite3")
    await db.open()
    try:
        yield db
    finally:
        await db.close()
