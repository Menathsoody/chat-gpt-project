"""Tests for Anonymous Bot rate limiting and reply mapping."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from tg_system.anonymous_bot.service import AnonymousService
from tg_system.core.access import AccessService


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
async def test_message_limit_uses_telegram_utf16_units(database) -> None:
    service = await add_participants(database, 101)
    accepted = await service.prepare_message(101, "😀" * 2048)
    assert accepted["status"] == "accepted"

    service = await add_participants(database, 202)
    rejected = await service.prepare_message(202, "😀" * 2049)
    assert rejected["status"] == "too_long"
