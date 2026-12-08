"""Tests for CAPTCHA scheduling and idempotent scoring."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from tg_system.captcha_bot.service import CaptchaService
from tg_system.core.access import AccessService
from tg_system.core.database import Database


class Clock:
    def __init__(self) -> None:
        self.value = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.value

    def advance(self, **kwargs: int) -> None:
        self.value += timedelta(**kwargs)


@pytest.mark.asyncio
async def test_challenge_is_scheduled_and_score_is_awarded_once(database) -> None:
    clock = Clock()
    service = CaptchaService(database, randint=lambda low, high: low, now=clock)
    access = AccessService(database)
    await access.add_to_whitelist(12345, ("captcha",))

    assert await service.register(12345)
    assert await service.due_user_ids() == []
    clock.advance(hours=5)
    assert await service.due_user_ids() == [12345]

    challenge = await service.activate_due(12345)
    assert challenge is not None
    assert challenge[0] == 0
    await service.set_task_message_id(
        12345, 987, challenge_number=challenge[0], task_expires_at=challenge[1]
    )
    assert await service.set_task_message_id(
        12345, 987, challenge_number=challenge[0], task_expires_at=challenge[1]
    )
    assert await service.activate_due(12345) is None
    assert (await service.answer(12345, "wrong"))["status"] == "incorrect"
    result = await service.answer(12345, "0")
    assert result["status"] == "correct"
    assert result["points"] == 1
    assert result["message_id"] == 987
    assert (await service.answer(12345, "0"))["status"] == "inactive"
    assert await service.score(12345) == 1


@pytest.mark.asyncio
async def test_expired_challenge_does_not_award_points(database) -> None:
    clock = Clock()
    service = CaptchaService(database, randint=lambda low, high: low, now=clock)
    await AccessService(database).add_to_whitelist(22222, ("captcha",))
    assert await service.register(22222)
    clock.advance(hours=5)
    challenge = await service.activate_due(22222)
    assert challenge is not None
    await service.set_task_message_id(
        22222, 987, challenge_number=challenge[0], task_expires_at=challenge[1]
    )
    clock.advance(minutes=31)

    result = await service.answer(22222, "0")
    assert result["status"] == "expired"
    assert await service.score(22222) == 0
    assert await service.due_user_ids() == []


@pytest.mark.asyncio
async def test_non_whitelisted_user_cannot_register(database) -> None:
    service = CaptchaService(database)
    assert not await service.register(33333)



@pytest.mark.asyncio
async def test_answer_is_rejected_after_whitelist_revocation(database) -> None:
    clock = Clock()
    service = CaptchaService(database, randint=lambda low, high: low, now=clock)
    access = AccessService(database)
    await access.add_to_whitelist(55555, ("captcha",))
    assert await service.register(55555)
    clock.advance(hours=5)
    assert await service.activate_due(55555) is not None

    assert await access.remove_from_whitelist(55555, "captcha")
    result = await service.answer(55555, "0")

    assert result["status"] == "forbidden"
    assert await service.score(55555) == 0


@pytest.mark.asyncio
async def test_answer_is_rejected_while_user_is_blocked(database) -> None:
    clock = Clock()
    service = CaptchaService(database, randint=lambda low, high: low, now=clock)
    access = AccessService(database)
    await access.add_to_whitelist(66666, ("captcha",))
    assert await service.register(66666)
    clock.advance(hours=5)
    assert await service.activate_due(66666) is not None

    await access.set_block(66666, "captcha", "test block")
    result = await service.answer(66666, "0")

    assert result["status"] == "forbidden"
    assert await service.score(66666) == 0


@pytest.mark.asyncio
async def test_concurrent_correct_answers_award_exactly_one_point(database) -> None:
    clock = Clock()
    service = CaptchaService(database, randint=lambda low, high: low, now=clock)
    await AccessService(database).add_to_whitelist(44444, ("captcha",))
    assert await service.register(44444)
    clock.advance(hours=5)
    assert await service.activate_due(44444) is not None

    results = await asyncio.gather(
        service.answer(44444, "0"),
        service.answer(44444, "0"),
    )

    assert sorted(result["status"] for result in results) == ["correct", "inactive"]
    assert await service.score(44444) == 1



@pytest.mark.asyncio
async def test_inflight_challenge_becomes_uncertain_after_restart(database) -> None:
    clock = Clock()
    access = AccessService(database)
    await access.add_to_whitelist(77777, ("captcha",))
    first_service = CaptchaService(database, randint=lambda low, high: 42, now=clock)
    assert await first_service.register(77777)
    clock.advance(hours=5)

    original = await first_service.activate_due(77777)
    assert original is not None
    # Simulate a process crash after activation but before Telegram delivery/ID save.
    restarted_service = CaptchaService(
        database, randint=lambda low, high: 99, now=clock
    )

    assert await restarted_service.recover_uncertain_deliveries() == 1
    assert await restarted_service.due_user_ids() == []
    assert await restarted_service.activate_due(77777) is None
    state = await database.fetch_one(
        "SELECT delivery_state FROM captcha_state WHERE telegram_id = ?", (77777,)
    )
    assert state["delivery_state"] == "uncertain"
    assert await restarted_service.score(77777) == 0


@pytest.mark.asyncio
async def test_due_user_batch_limit_is_validated(database):
    service = CaptchaService(database)
    with pytest.raises(ValueError, match="batch limit"):
        await service.due_user_ids(0)
    with pytest.raises(ValueError, match="batch limit"):
        await service.due_user_ids(1001)


@pytest.mark.asyncio
async def test_undelivered_challenge_does_not_start_response_timer(database):
    clock = Clock()
    service = CaptchaService(database, randint=lambda low, high: 7, now=clock)
    await AccessService(database).add_to_whitelist(88888, ("captcha",))
    assert await service.register(88888)
    clock.advance(hours=5)
    challenge = await service.activate_due(88888)
    assert challenge is not None
    clock.advance(hours=2)

    assert await service.expire_due() == []
    state = await database.fetch_one(
        """SELECT task_status, task_message_id, task_delivered_at, delivery_state
           FROM captcha_state WHERE telegram_id = ?""",
        (88888,),
    )
    assert state["task_status"] == "active"
    assert state["task_message_id"] is None
    assert state["task_delivered_at"] is None
    assert state["delivery_state"] == "sending"
    assert await service.due_user_ids() == []
    assert await service.activate_due(88888) is None

    await service.set_task_message_id(
        88888, 123, challenge_number=challenge[0], task_expires_at=challenge[1]
    )
    clock.advance(minutes=29)
    assert await service.expire_due() == []
    clock.advance(minutes=1)
    assert await service.expire_due() == [
        {"telegram_id": 88888, "message_id": 123}
    ]


@pytest.mark.asyncio
async def test_stale_delivery_result_cannot_modify_newer_challenge(database):
    clock = Clock()
    service = CaptchaService(database, randint=lambda low, high: low, now=clock)
    await AccessService(database).add_to_whitelist(99999, ("captcha",))
    assert await service.register(99999)
    clock.advance(hours=5)
    first = await service.activate_due(99999)
    assert first is not None
    await service.set_task_message_id(
        99999, 100, challenge_number=first[0], task_expires_at=first[1]
    )
    assert (await service.answer(99999, "0"))["status"] == "correct"

    clock.advance(hours=5)
    second = await service.activate_due(99999)
    assert second is not None
    await service.set_task_message_id(
        99999, 200, challenge_number=first[0], task_expires_at=first[1]
    )
    await service.defer_failed_delivery(
        99999, challenge_number=first[0], task_expires_at=first[1]
    )

    state = await database.fetch_one(
        """SELECT task_status, task_message_id, task_expires_at
           FROM captcha_state WHERE telegram_id = ?""",
        (99999,),
    )
    assert state["task_status"] == "active"
    assert state["task_message_id"] is None
    assert state["task_expires_at"] == second[1]


@pytest.mark.asyncio
async def test_expired_challenge_does_not_notify_blocked_user(database):
    clock = Clock()
    access = AccessService(database)
    service = CaptchaService(database, randint=lambda low, high: low, now=clock)
    await access.add_to_whitelist(88889, ("captcha",))
    assert await service.register(88889)
    clock.advance(hours=5)
    challenge = await service.activate_due(88889)
    assert challenge is not None
    await service.set_task_message_id(
        88889, 12345, challenge_number=challenge[0], task_expires_at=challenge[1]
    )
    await access.set_block(88889, "captcha", "blocked before expiry")
    clock.advance(minutes=31)

    assert await service.expire_due() == []
    state = await database.fetch_one(
        "SELECT task_status FROM captcha_state WHERE telegram_id = ?", (88889,)
    )
    assert state["task_status"] == "waiting"


@pytest.mark.asyncio
async def test_expired_challenge_does_not_notify_removed_user(database):
    clock = Clock()
    access = AccessService(database)
    service = CaptchaService(database, randint=lambda low, high: low, now=clock)
    await access.add_to_whitelist(88890, ("captcha",))
    assert await service.register(88890)
    clock.advance(hours=5)
    challenge = await service.activate_due(88890)
    assert challenge is not None
    await service.set_task_message_id(
        88890, 12346, challenge_number=challenge[0], task_expires_at=challenge[1]
    )
    await access.remove_from_whitelist(88890, "captcha")
    clock.advance(minutes=31)

    assert await service.expire_due() == []


@pytest.mark.asyncio
async def test_expire_due_does_not_close_replacement_challenge(database, monkeypatch) -> None:
    clock = Clock()
    service = CaptchaService(database, randint=lambda low, high: low, now=clock)
    await AccessService(database).add_to_whitelist(77777, ("captcha",))
    assert await service.register(77777)
    clock.advance(hours=5)
    old_challenge = await service.activate_due(77777)
    assert old_challenge is not None
    await service.set_task_message_id(
        77777, 777, challenge_number=old_challenge[0],
        task_expires_at=old_challenge[1],
    )
    clock.advance(minutes=31)

    original_close = service._close_task
    replaced = False

    async def replace_then_close(
        connection,
        telegram_id,
        next_at,
        now,
        *,
        expected_expiry=None,
        expired_at=None,
    ):
        nonlocal replaced
        if not replaced:
            replaced = True
            future_expiry = (clock() + timedelta(minutes=30)).isoformat()
            await connection.execute(
                """UPDATE captcha_state SET challenge_number = 42,
                   task_expires_at = ?, task_message_id = NULL, task_delivered_at = ?
                   WHERE telegram_id = ? AND task_status = 'active'""",
                (future_expiry, clock().isoformat(), 77777),
            )
        return await original_close(
            connection,
            telegram_id,
            next_at,
            now,
            expected_expiry=expected_expiry,
            expired_at=expired_at,
        )

    monkeypatch.setattr(service, "_close_task", replace_then_close)
    assert await service.expire_due() == []

    row = await database.fetch_one(
        "SELECT task_status, challenge_number, task_expires_at FROM captcha_state "
        "WHERE telegram_id = ?",
        (77777,),
    )
    assert row["task_status"] == "active"
    assert row["challenge_number"] == 42


@pytest.mark.asyncio
async def test_expire_due_validates_and_bounds_batch_size(database):
    clock = Clock()
    access = AccessService(database)
    service = CaptchaService(database, randint=lambda low, high: low, now=clock)
    with pytest.raises(ValueError, match="expiry batch limit"):
        await service.expire_due(0)
    with pytest.raises(ValueError, match="expiry batch limit"):
        await service.expire_due(1001)

    for telegram_id in (81001, 81002, 81003):
        await access.add_to_whitelist(telegram_id, ("captcha",))
        assert await service.register(telegram_id)
    clock.advance(hours=5)
    for index, telegram_id in enumerate((81001, 81002, 81003), start=1):
        challenge = await service.activate_due(telegram_id)
        assert challenge is not None
        await service.set_task_message_id(
            telegram_id,
            91000 + index,
            challenge_number=challenge[0],
            task_expires_at=challenge[1],
        )
    clock.advance(minutes=31)

    first_batch = await service.expire_due(limit=1)
    assert len(first_batch) == 1
    active = await database.fetch_one(
        "SELECT COUNT(*) AS total FROM captcha_state WHERE task_status = 'active'"
    )
    assert active["total"] == 2

    second_batch = await service.expire_due(limit=1)
    third_batch = await service.expire_due(limit=1)
    assert len(second_batch) == 1
    assert len(third_batch) == 1



@pytest.mark.asyncio
async def test_active_captcha_allows_unlimited_incorrect_attempts(database) -> None:
    clock = Clock()
    service = CaptchaService(database, randint=lambda low, high: 42, now=clock)
    await AccessService(database).add_to_whitelist(90909, ("captcha",))
    assert await service.register(90909)
    clock.advance(hours=5)
    challenge = await service.activate_due(90909)
    assert challenge is not None
    assert challenge[0] == 42

    for _ in range(25):
        assert (await service.answer(90909, "41"))["status"] == "incorrect"

    result = await service.answer(90909, "42")
    assert result["status"] == "correct"
    assert result["points"] == 1



@pytest.mark.asyncio
async def test_retryable_failed_delivery_keeps_same_active_challenge(database):
    clock = Clock()
    service = CaptchaService(database, randint=lambda low, high: 42, now=clock)
    await AccessService(database).add_to_whitelist(91919, ("captcha",))
    assert await service.register(91919)
    clock.advance(hours=5)

    challenge = await service.activate_due(91919)
    assert challenge == (42, "2026-12-06T17:30:00+00:00")
    await service.defer_failed_delivery(
        91919,
        challenge_number=challenge[0],
        task_expires_at=challenge[1],
    )

    state = await database.fetch_one(
        """SELECT task_status, challenge_number, task_expires_at, task_message_id,
                  next_task_at
           FROM captcha_state WHERE telegram_id = ?""",
        (91919,),
    )
    assert state["task_status"] == "active"
    assert state["challenge_number"] == 42
    assert state["task_expires_at"] == challenge[1]
    assert state["task_message_id"] is None
    assert state["next_task_at"] == "2026-12-06T17:01:00+00:00"

    # A retryable failed send is not a delivered challenge and cannot be answered.
    result = await service.answer(91919, "42")
    assert result == {"status": "not_delivered", "message_id": None}
    assert await service.score(91919) == 0


@pytest.mark.asyncio
async def test_failed_delivery_retries_same_challenge_after_delay(database):
    clock = Clock()
    random_calls = 0

    def choose_number(_low: int, _high: int) -> int:
        nonlocal random_calls
        random_calls += 1
        return 42

    service = CaptchaService(database, randint=choose_number, now=clock)
    await AccessService(database).add_to_whitelist(92929, ("captcha",))
    assert await service.register(92929)
    clock.advance(hours=5)

    challenge = await service.activate_due(92929)
    assert challenge is not None
    await service.defer_failed_delivery(
        92929,
        challenge_number=challenge[0],
        task_expires_at=challenge[1],
        retry_delay=timedelta(seconds=17),
    )

    assert await service.due_user_ids() == []
    clock.advance(seconds=16)
    assert await service.due_user_ids() == []
    clock.advance(seconds=1)
    assert await service.due_user_ids() == [92929]
    assert await service.activate_due(92929) == challenge
    assert random_calls == 2  # initial schedule and first activation only


@pytest.mark.asyncio
async def test_permanent_delivery_rejection_can_retry_after_30_minutes(database):
    clock = Clock()
    service = CaptchaService(database, randint=lambda low, high: 42, now=clock)
    await AccessService(database).add_to_whitelist(92930, ("captcha",))
    assert await service.register(92930)
    clock.advance(hours=5)

    challenge = await service.activate_due(92930)
    assert challenge is not None
    await service.defer_failed_delivery(
        92930,
        challenge_number=challenge[0],
        task_expires_at=challenge[1],
        retry_delay=timedelta(minutes=30),
    )

    state = await database.fetch_one(
        """SELECT delivery_state, next_task_at, task_expires_at
           FROM captcha_state WHERE telegram_id = ?""",
        (92930,),
    )
    assert state["delivery_state"] == "pending"
    assert state["next_task_at"] == "2026-12-06T18:00:00+00:00"
    assert state["task_expires_at"] == "2026-12-06T18:00:00+00:00"

    assert await service.due_user_ids() == []
    clock.advance(minutes=30)
    assert await service.due_user_ids() == [92930]
    assert await service.activate_due(92930) == (
        challenge[0], "2026-12-06T18:00:00+00:00"
    )


@pytest.mark.asyncio
async def test_uncertain_delivery_is_not_retried_but_can_be_answered(database):
    clock = Clock()
    service = CaptchaService(database, randint=lambda low, high: 42, now=clock)
    await AccessService(database).add_to_whitelist(93939, ("captcha",))
    assert await service.register(93939)
    clock.advance(hours=5)

    challenge = await service.activate_due(93939)
    assert challenge is not None
    await service.mark_delivery_uncertain(
        93939,
        challenge_number=challenge[0],
        task_expires_at=challenge[1],
    )

    assert await service.due_user_ids() == []
    state = await database.fetch_one(
        "SELECT delivery_state, task_delivered_at FROM captcha_state WHERE telegram_id = ?",
        (93939,),
    )
    assert state["delivery_state"] == "uncertain"
    assert state["task_delivered_at"] is None
    assert (await service.answer(93939, "42"))["status"] == "correct"
    assert await service.score(93939) == 1


@pytest.mark.asyncio
async def test_answer_checks_expiry_after_waiting_for_sqlite_lock(database, monkeypatch):
    second = Database(database.path, busy_timeout_ms=5000)
    await second.open()
    clock = Clock()
    first_transaction = None
    transaction_open = False
    try:
        access = AccessService(second)
        await access.add_to_whitelist(95959, ("captcha",))
        service = CaptchaService(second, randint=lambda low, high: 42, now=clock)
        assert await service.register(95959)
        clock.advance(hours=5)
        challenge = await service.activate_due(95959)
        assert challenge is not None
        assert await service.set_task_message_id(
            95959, 100, challenge_number=challenge[0], task_expires_at=challenge[1]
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
        task = asyncio.create_task(service.answer(95959, "42"))
        await asyncio.wait_for(begin_started.wait(), timeout=1)
        clock.advance(minutes=31)
        await first_transaction.__aexit__(None, None, None)
        transaction_open = False

        result = await asyncio.wait_for(task, timeout=2)
        assert result["status"] == "expired"
        assert await service.score(95959) == 0
    finally:
        if transaction_open and first_transaction is not None:
            await first_transaction.__aexit__(None, None, None)
        await second.close()


@pytest.mark.asyncio
async def test_expire_due_checks_clock_after_waiting_for_sqlite_lock(database, monkeypatch):
    second = Database(database.path, busy_timeout_ms=5000)
    await second.open()
    clock = Clock()
    first_transaction = None
    transaction_open = False
    try:
        access = AccessService(second)
        await access.add_to_whitelist(96969, ("captcha",))
        service = CaptchaService(second, randint=lambda low, high: 42, now=clock)
        assert await service.register(96969)
        clock.advance(hours=5)
        challenge = await service.activate_due(96969)
        assert challenge is not None
        assert await service.set_task_message_id(
            96969, 101, challenge_number=challenge[0], task_expires_at=challenge[1]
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
        task = asyncio.create_task(service.expire_due())
        await asyncio.wait_for(begin_started.wait(), timeout=1)
        clock.advance(minutes=31)
        await first_transaction.__aexit__(None, None, None)
        transaction_open = False

        expired = await asyncio.wait_for(task, timeout=2)
        assert expired == [{"telegram_id": 96969, "message_id": 101}]
        state = await second.fetch_one(
            "SELECT task_status FROM captcha_state WHERE telegram_id = ?", (96969,)
        )
        assert state["task_status"] == "waiting"
    finally:
        if transaction_open and first_transaction is not None:
            await first_transaction.__aexit__(None, None, None)
        await second.close()



@pytest.mark.asyncio
async def test_pending_delivery_survives_downtime_past_provisional_expiry(database):
    """The 30-minute answer timer must not expire before Telegram delivery."""
    clock = Clock()
    service = CaptchaService(database, randint=lambda low, high: 42, now=clock)
    await AccessService(database).add_to_whitelist(97979, ("captcha",))
    assert await service.register(97979)
    clock.advance(hours=5)

    challenge = await service.activate_due(97979)
    assert challenge is not None
    await service.defer_failed_delivery(
        97979,
        challenge_number=challenge[0],
        task_expires_at=challenge[1],
        retry_delay=timedelta(minutes=1),
    )

    # The process is offline long enough for the provisional expiry to pass.
    clock.advance(hours=24)
    assert await service.expire_due() == []
    assert await service.due_user_ids() == [97979]

    retried = await service.activate_due(97979)
    assert retried == challenge
    # The answer timer still has not started while Telegram delivery is in flight.
    assert (await service.answer(97979, "42"))["status"] == "not_delivered"
    assert await service.score(97979) == 0
    assert await service.set_task_message_id(
        97979,
        123456,
        challenge_number=retried[0],
        task_expires_at=retried[1],
    )
    state = await database.fetch_one(
        """SELECT task_status, delivery_state, task_message_id, task_expires_at
           FROM captcha_state WHERE telegram_id = ?""",
        (97979,),
    )
    assert state["task_status"] == "active"
    assert state["delivery_state"] == "delivered"
    assert state["task_message_id"] == 123456
    assert state["task_expires_at"] == (clock() + timedelta(minutes=30)).isoformat()
    assert (await service.answer(97979, "42"))["status"] == "correct"
    assert await service.score(97979) == 1
