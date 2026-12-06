"""Tests for debounced activity session tracking."""

from datetime import UTC, datetime, timedelta

import pytest

from tg_system.core.activity import ActivityTracker


@pytest.mark.asyncio
async def test_touch_creates_session_and_debounces_writes(database) -> None:
    tracker = ActivityTracker(database, "companion", heartbeat_seconds=300)
    await tracker.touch(123)
    await tracker.touch(123)

    rows = await database.fetch_all(
        "SELECT * FROM bot_activity WHERE telegram_id = ? AND bot_name = ?",
        (123, "companion"),
    )
    assert len(rows) == 1
    assert rows[0]["ended_at"] is None
    assert rows[0]["last_seen_at"] is not None
    await tracker.close()


@pytest.mark.asyncio
async def test_touch_after_heartbeat_updates_same_session(database) -> None:
    tracker = ActivityTracker(database, "anonymous", heartbeat_seconds=300)
    await tracker.touch(456)
    tracker._last_persisted[456] = datetime.now(UTC) - timedelta(minutes=10)
    await tracker.touch(456)

    rows = await database.fetch_all(
        "SELECT * FROM bot_activity WHERE telegram_id = ? AND bot_name = ?",
        (456, "anonymous"),
    )
    assert len(rows) == 1
    await tracker.close()


@pytest.mark.asyncio
async def test_close_marks_session_ended(database) -> None:
    tracker = ActivityTracker(database, "captcha")
    await tracker.touch(789)
    await tracker.close()

    row = await database.fetch_one(
        "SELECT ended_at, last_seen_at FROM bot_activity WHERE telegram_id = ?",
        (789,),
    )
    assert row is not None
    assert row["ended_at"] is not None
    assert row["last_seen_at"] == row["ended_at"]


@pytest.mark.asyncio
async def test_invalid_bot_rejected(database) -> None:
    with pytest.raises(ValueError, match="Unsupported"):
        ActivityTracker(database, "invalid")
