"""Tests for Admin Bot status reporting helpers."""

import os

import pytest

from tg_system.admin_bot.handlers import (
    _load_scores_page,
    _parse_anonymous_log_limit,
    _parse_page_number,
    _parse_telegram_id,
    model_status_line,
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

    assert lines[1] == (
        f"• companion: работает (блокировка активна); PID: {os.getpid()}; "
        f"запуск: {lines[1].split('запуск: ', 1)[1].split(';', 1)[0]}; "
        "последняя авария: 2026-12-06T11:00:00+00:00"
    )
    assert lines[2:] == [
        "• anonymous: ещё не запускался; PID: —; запуск: —; последняя авария: не было",
        "• captcha: ещё не запускался; PID: —; запуск: —; последняя авария: не было",
        "• blackjack: ещё не запускался; PID: —; запуск: —; последняя авария: не было",
        "llama.cpp: состояние пока неизвестно (Companion ещё не передал проверку).",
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
async def test_admin_can_read_latest_llama_cpp_health_status(database):
    await database.execute(
        """INSERT INTO companion_server_status
           (id, mode, model, status, checked_at, detail)
           VALUES (1, 'managed', 'local-model', 'available',
                   '2026-12-07T10:00:00+00:00', NULL)"""
    )
    assert await model_status_line(database) == (
        "llama.cpp: available | режим: managed | модель: local-model | "
        "проверено: 2026-12-07T10:00:00+00:00"
    )
