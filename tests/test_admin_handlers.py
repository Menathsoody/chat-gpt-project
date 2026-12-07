"""Tests for Admin Bot status reporting helpers."""

import os

import pytest

from tg_system.admin_bot.handlers import (
    _load_activity_page,
    _load_anonymous_logs,
    _load_scores_page,
    _parse_anonymous_log_limit,
    _parse_page_number,
    _parse_telegram_id,
    process_status_lines,
)
from tg_system.core.bot_lock import BotInstanceLock


@pytest.mark.asyncio
async def test_process_status_uses_live_lock_and_bounded_latest_event_history(database):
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

    lock = BotInstanceLock(database.path, "companion")
    assert lock.try_acquire()
    try:
        lines = await process_status_lines(database)
    finally:
        lock.release()

    assert lines[1].startswith(
        f"• companion: работает (блокировка активна); PID: {os.getpid()};"
    )
    assert "запуск: —;" not in lines[1]
    assert "последняя авария: 2026-12-06T11:00:00+00:00" in lines[1]
    assert lines[2:] == [
        "• anonymous: ещё не запускался; PID: —; запуск: —; последняя авария: не было",
        "• captcha: ещё не запускался; PID: —; запуск: —; последняя авария: не было",
        "• blackjack: ещё не запускался; PID: —; запуск: —; последняя авария: не было",
    ]


@pytest.mark.asyncio
async def test_stale_start_event_is_not_reported_as_running(database):
    await database.execute(
        """INSERT INTO process_events
           (process_name, event_type, pid, occurred_at)
           VALUES ('captcha', 'started', 1234, '2026-12-06T10:00:00+00:00')"""
    )

    lines = await process_status_lines(database)

    assert lines[3].startswith(
        "• captcha: не работает (блокировка свободна; событие запуска устарело); PID: —;"
    )


@pytest.mark.asyncio
async def test_manually_started_bot_is_visible_without_supervisor_event(database):
    lock = BotInstanceLock(database.path, "anonymous")
    assert lock.try_acquire()
    try:
        lines = await process_status_lines(database)
    finally:
        lock.release()

    assert lines[2].startswith(
        f"• anonymous: работает (блокировка активна); PID: {os.getpid()};"
    )
    assert "запуск: —;" not in lines[2]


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

def test_admin_numeric_parsers_accept_ascii_digits_and_reject_unicode_digits():
    assert _parse_telegram_id("123456789") == 123456789
    assert _parse_telegram_id("0") is None
    assert _parse_telegram_id("9223372036854775808") is None
    assert _parse_telegram_id("²") is None
    assert _parse_telegram_id("１２３") is None
    assert _parse_telegram_id("9" * 5000) is None

    assert _parse_anonymous_log_limit("20") == 20
    assert _parse_anonymous_log_limit("1") == 1
    assert _parse_anonymous_log_limit("100") == 100
    assert _parse_anonymous_log_limit("0") is None
    assert _parse_anonymous_log_limit("101") is None
    assert _parse_anonymous_log_limit("²") is None
    assert _parse_anonymous_log_limit("9" * 5000) is None



def test_scores_page_parser_accepts_only_positive_ascii_page_numbers():
    assert _parse_page_number(None) == 1
    assert _parse_page_number("") == 1
    assert _parse_page_number("1") == 1
    assert _parse_page_number("25") == 25
    assert _parse_page_number("0") is None
    assert _parse_page_number("-1") is None
    assert _parse_page_number("1.5") is None
    assert _parse_page_number("²") is None
    assert _parse_page_number("１２") is None
    assert _parse_page_number("9223372036854775808") is None
    assert _parse_page_number("9" * 5000) is None


@pytest.mark.asyncio
async def test_scores_page_query_is_bounded_and_preserves_global_ranking(database):
    async with database.transaction() as connection:
        for index in range(55):
            telegram_id = 20000 + index
            await connection.execute(
                """INSERT INTO users (telegram_id, created_at, updated_at)
                   VALUES (?, '2026-12-06T00:00:00+00:00', '2026-12-06T00:00:00+00:00')""",
                (telegram_id,),
            )
            await connection.execute(
                """INSERT INTO captcha_scores (telegram_id, points, updated_at)
                   VALUES (?, ?, '2026-12-06T00:00:00+00:00')""",
                (telegram_id, 55 - index),
            )

    total, page_count, first_page = await _load_scores_page(database, 1)
    assert total == 55
    assert page_count == 2
    assert len(first_page) == 50
    assert first_page[0] == {"telegram_id": 20000, "points": 55}
    assert first_page[-1] == {"telegram_id": 20049, "points": 6}

    total, page_count, second_page = await _load_scores_page(database, 2)
    assert total == 55
    assert page_count == 2
    assert len(second_page) == 5
    assert second_page[0] == {"telegram_id": 20050, "points": 5}
    assert second_page[-1] == {"telegram_id": 20054, "points": 1}

    total, page_count, missing_page = await _load_scores_page(database, 3)
    assert total == 55
    assert page_count == 2
    assert missing_page == []


@pytest.mark.asyncio
async def test_anonymous_admin_logs_include_durable_delivery_state_totals(database):
    from tg_system.core.access import AccessService

    access = AccessService(database)
    for telegram_id in (70001, 70002, 70003, 70004):
        await access.ensure_user(telegram_id)
    message_cursor = await database._connection.execute(
        """INSERT INTO anonymous_messages
           (author_telegram_id, text, created_at)
           VALUES (?, ?, ?)""",
        (70001, "hello", "2026-12-07T10:00:00+00:00"),
    )
    message_id = message_cursor.lastrowid
    await message_cursor.close()
    for recipient_id, status in (
        (70002, "sent"),
        (70003, "pending"),
        (70004, "uncertain"),
    ):
        await database.execute(
            """INSERT INTO anonymous_delivery_outbox
               (message_id, recipient_telegram_id, status, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?)""",
            (
                message_id,
                recipient_id,
                status,
                "2026-12-07T10:00:00+00:00",
                "2026-12-07T10:00:00+00:00",
            ),
        )

    rows = await _load_anonymous_logs(database, 20)

    assert rows[0]["author_telegram_id"] == 70001
    assert rows[0]["recipient_count"] == 3
    assert rows[0]["sent_count"] == 1
    assert rows[0]["pending_count"] == 1
    assert rows[0]["uncertain_count"] == 1
    assert rows[0]["failed_count"] == 0


@pytest.mark.asyncio
async def test_admin_activity_history_shows_user_bot_time_and_duration(database):
    from tg_system.core.access import AccessService

    access = AccessService(database)
    await access.ensure_user(71001)
    await access.ensure_user(71002)
    await database.execute(
        """INSERT INTO bot_activity
           (telegram_id, bot_name, started_at, ended_at, last_seen_at)
           VALUES (?, 'companion', ?, NULL, ?)""",
        (
            71001,
            "2026-12-07T10:00:00+00:00",
            "2026-12-07T10:10:00+00:00",
        ),
    )
    await database.execute(
        """INSERT INTO bot_activity
           (telegram_id, bot_name, started_at, ended_at, last_seen_at)
           VALUES (?, 'anonymous', ?, ?, ?)""",
        (
            71002,
            "2026-12-07T09:00:00+00:00",
            "2026-12-07T09:05:00+00:00",
            "2026-12-07T09:05:00+00:00",
        ),
    )

    all_rows = await _load_activity_page(database, None, 10)
    companion_rows = await _load_activity_page(database, "companion", 10)

    assert all_rows[0]["telegram_id"] == 71001
    assert all_rows[0]["bot_name"] == "companion"
    assert all_rows[0]["ended_at"] is None
    assert abs(all_rows[0]["duration_seconds"] - 600) <= 1
    assert all_rows[1]["telegram_id"] == 71002
    assert all_rows[1]["ended_at"] == "2026-12-07T09:05:00+00:00"
    assert companion_rows == [all_rows[0]]


@pytest.mark.asyncio
async def test_admin_activity_history_validates_bot_and_limit(database):
    assert await _load_activity_page(database, "blackjack", 10) == []
    with pytest.raises(ValueError, match="Activity limit"):
        await _load_activity_page(database, None, 0)
