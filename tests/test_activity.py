"""Tests for debounced activity session tracking."""

import time
from datetime import UTC, datetime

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
    tracker._last_persisted[456] = time.monotonic() - 600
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



@pytest.mark.asyncio
async def test_activity_cache_has_a_fixed_memory_bound(database, monkeypatch) -> None:
    monkeypatch.setattr("tg_system.core.activity._MAX_ACTIVITY_CACHE_ENTRIES", 2)
    tracker = ActivityTracker(database, "companion")
    await tracker.touch(101)
    await tracker.touch(102)
    await tracker.touch(103)

    assert len(tracker._last_persisted) == 2
    await tracker.close()


@pytest.mark.asyncio
async def test_close_ends_all_sessions_for_its_bot_only(database) -> None:
    first_companion = ActivityTracker(database, "companion")
    second_companion = ActivityTracker(database, "companion")
    anonymous = ActivityTracker(database, "anonymous")

    await first_companion.touch(201)
    await second_companion.touch(202)
    await anonymous.touch(203)

    await first_companion.close()

    rows = await database.fetch_all(
        "SELECT telegram_id, ended_at FROM bot_activity ORDER BY telegram_id"
    )
    states = {row["telegram_id"]: row["ended_at"] for row in rows}
    assert states[201] is not None
    assert states[202] is not None
    assert states[203] is None

    await anonymous.close()


@pytest.mark.asyncio
async def test_recover_stale_sessions_closes_previous_process_sessions_only(database):
    previous_companion = ActivityTracker(database, "companion")
    anonymous = ActivityTracker(database, "anonymous")
    await previous_companion.touch(301)
    await anonymous.touch(302)

    recovery = ActivityTracker(database, "companion")
    assert await recovery.recover_stale_sessions() == 1

    old_session = await database.fetch_one(
        """SELECT started_at, last_seen_at, ended_at FROM bot_activity
           WHERE telegram_id = 301 AND bot_name = 'companion'"""
    )
    other_session = await database.fetch_one(
        """SELECT ended_at FROM bot_activity
           WHERE telegram_id = 302 AND bot_name = 'anonymous'"""
    )
    assert old_session["ended_at"] == old_session["last_seen_at"]
    assert other_session["ended_at"] is None

    await recovery.touch(301)
    sessions = await database.fetch_all(
        """SELECT ended_at FROM bot_activity
           WHERE telegram_id = 301 AND bot_name = 'companion' ORDER BY id"""
    )
    assert len(sessions) == 2
    assert sessions[0]["ended_at"] is not None
    assert sessions[1]["ended_at"] is None

    await recovery.close()
    await anonymous.close()



@pytest.mark.asyncio
async def test_close_handles_clock_rollback_without_invalid_end_time(database) -> None:
    tracker = ActivityTracker(database, "companion")
    await tracker.touch(909)

    await database.execute(
        """UPDATE bot_activity
           SET last_seen_at = '2000-01-01T00:00:00+00:00'
           WHERE telegram_id = ? AND bot_name = ?""",
        (909, "companion"),
    )

    await tracker.close()

    row = await database.fetch_one(
        """SELECT started_at, ended_at FROM bot_activity
           WHERE telegram_id = ? AND bot_name = ?""",
        (909, "companion"),
    )
    assert row is not None
    assert row["ended_at"] == row["started_at"]



@pytest.mark.asyncio
async def test_activity_debounce_uses_monotonic_clock_not_wall_clock(
    database, monkeypatch
) -> None:
    wall_times = [
        datetime(2026, 12, 6, 12, 0, tzinfo=UTC),
        datetime(2026, 12, 6, 11, 0, tzinfo=UTC),
    ]

    class FakeDateTime:
        @staticmethod
        def now(_tz):
            return wall_times.pop(0)

    monotonic_values = iter((100.0, 401.0))
    monkeypatch.setattr("tg_system.core.activity.datetime", FakeDateTime)
    tracker = ActivityTracker(
        database,
        "companion",
        heartbeat_seconds=300,
        monotonic=lambda: next(monotonic_values),
    )

    await tracker.touch(910)
    await tracker.touch(910)

    assert tracker._last_persisted[910] == 401.0
    rows = await database.fetch_all(
        """SELECT started_at, last_seen_at FROM bot_activity
           WHERE telegram_id = ? AND bot_name = 'companion'""",
        (910,),
    )
    assert len(rows) == 1
    assert rows[0]["started_at"] == "2026-12-06T12:00:00+00:00"
    # Wall-clock rollback cannot move the persisted activity timestamp backwards.
    assert rows[0]["last_seen_at"] == "2026-12-06T12:00:00+00:00"
    await tracker.close()
\n\n@pytest.mark.asyncio
async def test_blackjack_activity_is_supported(database):
    tracker = ActivityTracker(database, "blackjack")
    await tracker.touch(707)
    row = await database.fetch_one(
        "SELECT bot_name FROM bot_activity WHERE telegram_id = ?",
        (707,),
    )
    assert row["bot_name"] == "blackjack"
    await tracker.close()
