"""Tests for Admin Bot status reporting helpers."""

import pytest

from tg_system.admin_bot.handlers import process_status_lines


@pytest.mark.asyncio
async def test_process_status_uses_latest_events_without_loading_history(database):
    for index in range(25):
        await database.execute(
            """INSERT INTO process_events
               (process_name, event_type, pid, occurred_at)
               VALUES (?, 'stopped', NULL, ?)""",
            ("companion", f"2026-12-01T00:00:{index:02d}+00:00"),
        )
    await database.execute(
        """INSERT INTO process_events
           (process_name, event_type, pid, occurred_at)
           VALUES ('companion', 'started', 4321, '2026-12-06T10:00:00+00:00')"""
    )
    await database.execute(
        """INSERT INTO process_events
           (process_name, event_type, pid, occurred_at)
           VALUES ('companion', 'crashed', 4321, '2026-12-06T11:00:00+00:00')"""
    )
    await database.execute(
        """INSERT INTO process_events
           (process_name, event_type, pid, occurred_at)
           VALUES ('companion', 'restarted', 8765, '2026-12-06T11:01:00+00:00')"""
    )

    lines = await process_status_lines(database)

    assert lines[1] == (
        "• companion: работает (по последнему событию); PID: 8765; "
        "запуск: 2026-12-06T11:01:00+00:00; "
        "последняя авария: 2026-12-06T11:00:00+00:00"
    )
    assert lines[2:] == [
        "• anonymous: ещё не запускался",
        "• captcha: ещё не запускался",
    ]


@pytest.mark.asyncio
async def test_stopped_process_does_not_report_stale_pid(database):
    await database.execute(
        """INSERT INTO process_events
           (process_name, event_type, pid, occurred_at)
           VALUES ('captcha', 'started', 1234, '2026-12-06T10:00:00+00:00')"""
    )
    await database.execute(
        """INSERT INTO process_events
           (process_name, event_type, pid, occurred_at)
           VALUES ('captcha', 'stopped', 1234, '2026-12-06T11:00:00+00:00')"""
    )

    lines = await process_status_lines(database)

    assert lines[3].startswith("• captcha: остановлен; PID: —;")
