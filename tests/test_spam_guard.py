"""Tests for the shared anti-spam guard and its CAPTCHA exception."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from tg_system.core.access import AccessService
from tg_system.core.database import Database
from tg_system.core.spam_guard import (
    SPAM_BLOCK_REASON,
    SpamGuard,
    is_allowed_status,
)


class Clock:
    def __init__(self) -> None:
        self.value = datetime.now(UTC)

    def __call__(self) -> datetime:
        return self.value

    def advance(self, **kwargs: float) -> None:
        self.value += timedelta(**kwargs)


@pytest.mark.asyncio
async def test_ten_messages_across_bots_block_companion_anonymous_and_blackjack_not_captcha(
    database,
    monkeypatch,
) -> None:
    clock = Clock()
    monkeypatch.setattr(
        AccessService, "_now", staticmethod(lambda: clock().isoformat())
    )
    guard = SpamGuard(database, now=clock)
    access = AccessService(database)
    await access.add_to_whitelist(10101, ("anonymous", "captcha"))

    for index in range(9):
        bot_name = "companion" if index % 2 == 0 else "anonymous"
        assert await guard.check(10101, bot_name) == "allowed"

    assert await guard.check(10101, "companion") == "newly_blocked"
    assert await guard.check(10101, "anonymous") == "blocked"
    assert not await access.can_use(10101, "companion")
    assert not await access.can_use(10101, "anonymous")
    assert not await access.can_use(10101, "blackjack")
    assert await access.can_use(10101, "captcha")

    blocks = await database.fetch_all(
        """SELECT bot_name, reason, expires_at FROM user_blocks
           WHERE telegram_id = ? ORDER BY bot_name""",
        (10101,),
    )
    assert [row["bot_name"] for row in blocks] == ["anonymous", "blackjack", "companion"]
    assert all(row["reason"] == SPAM_BLOCK_REASON for row in blocks)
    assert all(row["expires_at"] == (clock() + timedelta(minutes=30)).isoformat()
               for row in blocks)

    clock.advance(minutes=31)
    assert await guard.check(10101, "companion") == "allowed"
    assert await access.can_use(10101, "companion")


@pytest.mark.asyncio
async def test_spam_window_expires_old_events(database) -> None:
    clock = Clock()
    guard = SpamGuard(database, now=clock)
    for _ in range(9):
        assert await guard.check(20202, "companion") == "allowed"

    clock.advance(seconds=2.1)
    assert await guard.check(20202, "companion") == "allowed"

    row = await database.fetch_one(
        "SELECT COUNT(*) AS total FROM spam_events WHERE telegram_id = ?",
        (20202,),
    )
    assert row["total"] == 1


@pytest.mark.asyncio
async def test_concurrent_checks_across_connections_create_one_block(tmp_path, database) -> None:
    second_database = Database(database.path)
    await second_database.open()
    try:
        await AccessService(database).add_to_whitelist(30303, ("anonymous",))
        first_guard = SpamGuard(database)
        second_guard = SpamGuard(second_database)
        guards = [first_guard, second_guard] * 10

        results = await asyncio.gather(*(
            guard.check(30303, "companion" if index % 2 == 0 else "anonymous")
            for index, guard in enumerate(guards)
        ))

        assert results.count("newly_blocked") == 1
        assert results.count("allowed") == 9
        assert results.count("blocked") == 10
        rows = await database.fetch_all(
            "SELECT bot_name FROM user_blocks WHERE telegram_id = ?",
            (30303,),
        )
        assert {row["bot_name"] for row in rows} == {"companion", "anonymous", "blackjack"}
    finally:
        await second_database.close()


@pytest.mark.asyncio
async def test_manually_blocked_user_does_not_accumulate_spam_events(database) -> None:
    access = AccessService(database)
    await access.set_block(40404, "companion", "manual block")
    guard = SpamGuard(database)

    assert await guard.check(40404, "companion") == "forbidden"
    row = await database.fetch_one(
        "SELECT COUNT(*) AS total FROM spam_events WHERE telegram_id = ?",
        (40404,),
    )
    assert row["total"] == 0


@pytest.mark.asyncio
async def test_spam_guard_explicitly_rejects_captcha(database) -> None:
    guard = SpamGuard(database)

    with pytest.raises(ValueError, match="Spam guard is not enabled for this bot"):
        await guard.check(50505, "captcha")



@pytest.mark.asyncio
async def test_unauthorized_anonymous_sender_is_still_rate_limited(database) -> None:
    guard = SpamGuard(database)

    assert await guard.check(60606, "anonymous") == "allowed"

    row = await database.fetch_one(
        "SELECT COUNT(*) AS total FROM spam_events WHERE telegram_id = ?",
        (60606,),
    )
    assert row["total"] == 1



@pytest.mark.asyncio
async def test_future_dated_events_do_not_trigger_spam_block(database) -> None:
    clock = Clock()
    await AccessService(database).ensure_user(70707)
    await database.execute(
        """INSERT INTO spam_events (telegram_id, bot_name, received_at)
           VALUES (?, 'companion', ?)""",
        (70707, (clock() + timedelta(seconds=1)).isoformat()),
    )
    guard = SpamGuard(database, now=clock, message_limit=2)

    assert await guard.check(70707, "companion") == "allowed"


@pytest.mark.parametrize(
    ("status", "allowed"),
    [
        ("allowed", True),
        ("forbidden", False),
        ("blocked", False),
        ("newly_blocked", False),
    ],
)
def test_only_explicitly_allowed_spam_status_passes_to_handlers(status, allowed):
    assert is_allowed_status(status) is allowed


@pytest.mark.asyncio
async def test_shared_spam_block_survives_clearing_only_one_bot(database):
    access = AccessService(database)
    guard = SpamGuard(database)
    await access.add_to_whitelist(80808, ("anonymous",))

    for _ in range(9):
        assert await guard.check(80808, "anonymous") == "allowed"
    assert await guard.check(80808, "anonymous") == "newly_blocked"

    assert await access.clear_blocks(80808, "anonymous") == 1
    assert await guard.check(80808, "anonymous") == "blocked"
