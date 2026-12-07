"""Tests for Anonymous Bot rate limiting and reply mapping."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from tg_system.anonymous_bot.service import AnonymousService
from tg_system.core.access import AccessService
from tg_system.core.database import Database


class Clock:
    def __init__(self) -> None:
        self.value = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.value

    def advance(self, **kwargs: int) -> None:
        self.value += timedelta(**kwargs)


async def add_participants(database, *telegram_ids: int) -> AnonymousService:
    access = AccessService(database)
    service = AnonymousService(database)
    for telegram_id in telegram_ids:
        await access.add_to_whitelist(telegram_id, ("anonymous",))
        assert await service.register(telegram_id)
    return service


@pytest.mark.asyncio
async def test_message_is_sent_to_other_active_participants_only(database) -> None:
    service = await add_participants(database, 101, 202, 303)

    result = await service.prepare_message(101, "  Привет!  ")

    assert result["status"] == "accepted"
    assert result["text"] == "Привет!"
    assert [item["telegram_id"] for item in result["recipients"]] == [202, 303]
    assert all(item["reply_to_message_id"] is None for item in result["recipients"])
    logs = await service.admin_logs()
    assert logs[0]["author_telegram_id"] == 101
    assert logs[0]["text"] == "Привет!"


@pytest.mark.asyncio
async def test_server_side_rate_limit_is_exactly_one_minute(database) -> None:
    clock = Clock()
    service = await add_participants(database, 101, 202)
    service = AnonymousService(database, now=clock)

    first = await service.prepare_message(101, "first")
    assert first["status"] == "accepted"
    limited = await service.prepare_message(101, "too soon")
    assert limited == {"status": "rate_limited", "retry_after": 60}

    clock.advance(seconds=60)
    second = await service.prepare_message(101, "allowed")
    assert second["status"] == "accepted"


@pytest.mark.asyncio
async def test_reply_uses_recipient_specific_parent_copy(database) -> None:
    service = await add_participants(database, 101, 202, 303)
    original = await service.prepare_message(101, "original")
    original_id = int(original["message_id"])
    await service.record_delivery(original_id, 202, 7002)
    await service.record_delivery(original_id, 303, 7003)

    reply = await service.prepare_message(
        202, "answer", reply_to_telegram_message_id=7002
    )

    assert reply["status"] == "accepted"
    recipients = {item["telegram_id"]: item for item in reply["recipients"]}
    assert recipients[101]["reply_to_message_id"] is None
    assert recipients[303]["reply_to_message_id"] == 7003
    logs = await service.admin_logs()
    assert logs[0]["reply_to_message_id"] == original_id


@pytest.mark.asyncio
async def test_reply_without_known_copy_is_rejected(database) -> None:
    service = await add_participants(database, 101, 202)
    result = await service.prepare_message(
        202, "answer", reply_to_telegram_message_id=99999
    )
    assert result["status"] == "unknown_reply"
    assert await service.admin_logs() == []


@pytest.mark.asyncio
async def test_unregistered_or_blocked_user_cannot_send(database) -> None:
    service = await add_participants(database, 101)
    assert (await service.prepare_message(999, "no access"))["status"] == "forbidden"
    await AccessService(database).set_block(101, "anonymous", "test")
    assert (await service.prepare_message(101, "blocked"))["status"] == "forbidden"


@pytest.mark.asyncio
async def test_empty_and_overlong_messages_are_rejected(database) -> None:
    service = await add_participants(database, 101)
    assert (await service.prepare_message(101, "   "))["status"] == "empty"
    assert (await service.prepare_message(101, "x" * 4097))["status"] == "too_long"


@pytest.mark.asyncio
async def test_concurrent_messages_cannot_bypass_rate_limit(database) -> None:
    clock = Clock()
    await add_participants(database, 101, 202)
    service = AnonymousService(database, now=clock)

    results = await asyncio.gather(
        service.prepare_message(101, "first"),
        service.prepare_message(101, "second"),
    )

    assert sorted(result["status"] for result in results) == [
        "accepted",
        "rate_limited",
    ]



@pytest.mark.asyncio
async def test_anonymous_rejects_text_over_telegram_utf16_limit(database):
    service = AnonymousService(database)
    await AccessService(database).add_to_whitelist(101, ("anonymous",))
    await service.register(101)

    assert (await service.prepare_message(101, "😀" * 2049))["status"] == "too_long"


@pytest.mark.asyncio
async def test_prepare_message_creates_durable_pending_delivery_jobs(database):
    service = await add_participants(database, 101, 202, 303)

    result = await service.prepare_message(101, "queued")

    jobs = await service.pending_deliveries()
    assert result["status"] == "accepted"
    assert [job["recipient_telegram_id"] for job in jobs] == [202, 303]
    assert all(job["message_id"] == result["message_id"] for job in jobs)
    assert all(job["text"] == "queued" for job in jobs)


@pytest.mark.asyncio
async def test_interrupted_sending_job_becomes_uncertain_and_is_not_replayed(database):
    service = await add_participants(database, 101, 202)
    result = await service.prepare_message(101, "do not duplicate")
    message_id = int(result["message_id"])

    assert await service.mark_delivery_sending(message_id, 202)
    assert not await service.mark_delivery_sending(message_id, 202)

    changed = await service.recover_interrupted_deliveries()

    assert changed == 1
    assert await service.pending_deliveries() == []
    row = await database.fetch_one(
        """SELECT status, last_error FROM anonymous_delivery_outbox
           WHERE message_id = ? AND recipient_telegram_id = ?""",
        (message_id, 202),
    )
    assert row["status"] == "uncertain"
    assert "stopped" in row["last_error"]


@pytest.mark.asyncio
async def test_record_delivery_atomically_saves_reply_mapping_and_sent_state(database):
    service = await add_participants(database, 101, 202)
    result = await service.prepare_message(101, "delivered")
    message_id = int(result["message_id"])
    assert await service.mark_delivery_sending(message_id, 202)

    await service.record_delivery(message_id, 202, 8802)

    mapping = await database.fetch_one(
        """SELECT telegram_message_id FROM anonymous_deliveries
           WHERE message_id = ? AND recipient_telegram_id = ?""",
        (message_id, 202),
    )
    job = await database.fetch_one(
        """SELECT status, telegram_message_id FROM anonymous_delivery_outbox
           WHERE message_id = ? AND recipient_telegram_id = ?""",
        (message_id, 202),
    )
    assert mapping["telegram_message_id"] == 8802
    assert job["status"] == "sent"
    assert job["telegram_message_id"] == 8802


@pytest.mark.asyncio
async def test_recover_known_telegram_id_completes_reply_mapping_without_resend(database):
    service = await add_participants(database, 101, 202)
    result = await service.prepare_message(101, "known Telegram result")
    message_id = int(result["message_id"])
    assert await service.mark_delivery_sending(message_id, 202)
    await service.mark_delivery_uncertain(
        message_id, 202, "database unavailable after Telegram response",
        telegram_message_id=9902,
    )

    recovered = await service.recover_known_deliveries()

    assert recovered == 1
    assert await service.pending_deliveries() == []
    mapping = await database.fetch_one(
        """SELECT telegram_message_id FROM anonymous_deliveries
           WHERE message_id = ? AND recipient_telegram_id = ?""",
        (message_id, 202),
    )
    assert mapping["telegram_message_id"] == 9902


@pytest.mark.asyncio
async def test_definitive_telegram_rejection_closes_outbox_job_as_failed(database):
    service = await add_participants(database, 101, 202)
    result = await service.prepare_message(101, "rejected")
    message_id = int(result["message_id"])
    assert await service.mark_delivery_sending(message_id, 202)

    await service.mark_delivery_failed(message_id, 202, "TelegramForbiddenError")

    row = await database.fetch_one(
        """SELECT status, last_error FROM anonymous_delivery_outbox
           WHERE message_id = ? AND recipient_telegram_id = ?""",
        (message_id, 202),
    )
    assert row["status"] == "failed"
    assert row["last_error"] == "TelegramForbiddenError"
    assert await service.pending_deliveries() == []


@pytest.mark.asyncio
async def test_pending_delivery_is_cancelled_after_recipient_is_removed_from_whitelist(
    database,
):
    service = await add_participants(database, 101, 202)
    result = await service.prepare_message(101, "must not reach removed user")
    message_id = int(result["message_id"])
    access = AccessService(database)
    assert await access.remove_from_whitelist(202, "anonymous")

    assert not await service.mark_delivery_sending(message_id, 202)

    row = await database.fetch_one(
        """SELECT status, last_error FROM anonymous_delivery_outbox
           WHERE message_id = ? AND recipient_telegram_id = ?""",
        (message_id, 202),
    )
    assert row["status"] == "failed"
    assert row["last_error"] == "Recipient is no longer eligible"
    assert await service.pending_deliveries() == []


@pytest.mark.asyncio
async def test_pending_delivery_is_cancelled_after_recipient_is_blocked(database):
    service = await add_participants(database, 101, 202)
    result = await service.prepare_message(101, "must not reach blocked user")
    message_id = int(result["message_id"])
    await AccessService(database).set_block(202, "anonymous", "admin block")

    assert not await service.mark_delivery_sending(message_id, 202)

    row = await database.fetch_one(
        """SELECT status FROM anonymous_delivery_outbox
           WHERE message_id = ? AND recipient_telegram_id = ?""",
        (message_id, 202),
    )
    assert row["status"] == "failed"


@pytest.mark.asyncio
async def test_rate_limit_clock_is_read_after_waiting_for_sqlite_lock(
    database, monkeypatch
):
    second = Database(database.path, busy_timeout_ms=5000)
    await second.open()
    clock = Clock()
    first_transaction = None
    transaction_open = False
    try:
        access = AccessService(second)
        await access.add_to_whitelist(90909, ("anonymous",))
        service = AnonymousService(second, now=clock)
        assert await service.register(90909)
        await second.execute(
            """INSERT INTO anonymous_rate_limits (telegram_id, last_message_at)
               VALUES (?, ?)""",
            (90909, (clock() - timedelta(seconds=59)).isoformat()),
        )

        first_transaction = database.transaction()
        await first_transaction.__aenter__()
        transaction_open = True
        begin_started = asyncio.Event()
        original_execute = second._connection.execute

        async def tracked_execute(query, parameters=()):
            if query == "BEGIN IMMEDIATE":
                begin_started.set()
            return await original_execute(query, parameters)

        monkeypatch.setattr(second._connection, "execute", tracked_execute)
        task = asyncio.create_task(service.prepare_message(90909, "after waiting"))
        await asyncio.wait_for(begin_started.wait(), timeout=1)
        clock.advance(minutes=2)
        await first_transaction.__aexit__(None, None, None)
        transaction_open = False

        result = await asyncio.wait_for(task, timeout=2)
        assert result["status"] == "accepted"
    finally:
        if transaction_open and first_transaction is not None:
            await first_transaction.__aexit__(None, None, None)
        await second.close()


@pytest.mark.asyncio
async def test_rate_limit_clock_is_read_after_waiting_for_sqlite_lock(
    database, monkeypatch
):
    second = Database(database.path, busy_timeout_ms=5000)
    await second.open()
    clock = Clock()
    first_transaction = None
    transaction_open = False
    try:
        access = AccessService(second)
        await access.add_to_whitelist(90909, ("anonymous",))
        service = AnonymousService(second, now=clock)
        assert await service.register(90909)
        await second.execute(
            """INSERT INTO anonymous_rate_limits (telegram_id, last_message_at)
               VALUES (?, ?)""",
            (90909, (clock() - timedelta(seconds=59)).isoformat()),
        )

        first_transaction = database.transaction()
        await first_transaction.__aenter__()
        transaction_open = True
        begin_started = asyncio.Event()
        original_execute = second._connection.execute

        async def tracked_execute(query, parameters=()):
            if query == "BEGIN IMMEDIATE":
                begin_started.set()
            return await original_execute(query, parameters)

        monkeypatch.setattr(second._connection, "execute", tracked_execute)
        task = asyncio.create_task(service.prepare_message(90909, "after waiting"))
        await asyncio.wait_for(begin_started.wait(), timeout=1)
        clock.advance(minutes=2)
        await first_transaction.__aexit__(None, None, None)
        transaction_open = False

        result = await asyncio.wait_for(task, timeout=2)
        assert result["status"] == "accepted"
    finally:
        if transaction_open and first_transaction is not None:
            await first_transaction.__aexit__(None, None, None)
        await second.close()



@pytest.mark.asyncio
async def test_anonymous_rejects_message_when_outbox_capacity_would_be_exceeded(database):
    await add_participants(database, 101, 202, 303)
    bounded = AnonymousService(database, outbox_max_pending=1, max_recipients=10)

    result = await bounded.prepare_message(101, "must not enter a full queue")

    assert result["status"] == "overloaded"
    assert result["queue_capacity"] == 1
    assert result["recipient_count"] == 2
    assert await bounded.admin_logs() == []
    assert await bounded.pending_deliveries() == []
    rate_limit = await database.fetch_one(
        "SELECT last_message_at FROM anonymous_rate_limits WHERE telegram_id = ?",
        (101,),
    )
    assert rate_limit is None


@pytest.mark.asyncio
async def test_anonymous_rejects_when_existing_backlog_would_exceed_capacity(database):
    service = await add_participants(database, 101, 202, 303)
    first = await service.prepare_message(101, "first message")
    assert first["status"] == "accepted"

    bounded = AnonymousService(database, outbox_max_pending=3, max_recipients=10)
    result = await bounded.prepare_message(202, "second message")

    assert result["status"] == "overloaded"
    assert result["queue_depth"] == 2
    assert result["queue_capacity"] == 3
    logs = await bounded.admin_logs()
    assert len(logs) == 1
    assert logs[0]["text"] == "first message"


@pytest.mark.asyncio
async def test_anonymous_rejects_fanout_above_recipient_limit_without_persisting(database):
    await add_participants(database, 101, 202, 303)
    bounded = AnonymousService(database, outbox_max_pending=10, max_recipients=1)

    result = await bounded.prepare_message(101, "too many recipients")

    assert result["status"] == "overloaded"
    assert result["max_recipients"] == 1
    assert result["recipient_count"] == 2
    assert await bounded.admin_logs() == []
