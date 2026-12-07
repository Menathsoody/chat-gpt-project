"""Tests for CAPTCHA scheduler delivery failure handling."""

import asyncio
from datetime import timedelta

import pytest
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.methods import SendMessage

from tg_system.captcha_bot.scheduler import run_scheduler


class FakeService:
    def __init__(self, *, save_failures: int = 0) -> None:
        self.save_failures = save_failures
        self.deferred: list[tuple[int, int, str]] = []
        self.retry_delays = []
        self.saved: list[tuple[int, int, str]] = []
        self.due = True
        self.uncertain: list[tuple[int, int, str]] = []

    async def expire_due(self):
        return []

    async def due_user_ids(self):
        return [12345] if self.due else []

    async def activate_due(self, telegram_id: int):
        self.due = False
        return (42, "2026-12-06T13:00:00+00:00")

    async def set_task_message_id(
        self, telegram_id: int, message_id: int, *,
        challenge_number: int, task_expires_at: str
    ) -> bool:
        if self.save_failures:
            self.save_failures -= 1
            raise RuntimeError("database unavailable")
        self.saved.append((telegram_id, message_id, task_expires_at))
        return True

    async def defer_failed_delivery(
        self,
        telegram_id: int,
        *,
        challenge_number: int,
        task_expires_at: str,
        retry_delay=None,
    ) -> None:
        self.deferred.append((telegram_id, challenge_number, task_expires_at))
        self.retry_delays.append(retry_delay)
        self.due = True

    async def mark_delivery_uncertain(
        self, telegram_id: int, *, challenge_number: int, task_expires_at: str
    ) -> None:
        self.uncertain.append((telegram_id, challenge_number, task_expires_at))


class FakeBot:
    def __init__(self, *, send_error: bool = False, send_exception=None) -> None:
        self.send_error = send_error
        self.send_exception = send_exception
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str):
        if self.send_exception is not None:
            raise self.send_exception
        if self.send_error:
            raise RuntimeError("Telegram unavailable")
        self.sent.append((chat_id, text))
        return type("SentMessage", (), {"message_id": 987})()


@pytest.mark.asyncio
async def test_database_failure_after_send_does_not_invalidate_delivered_challenge(
    monkeypatch,
) -> None:
    service = FakeService(save_failures=1)
    bot = FakeBot()

    async def stop_after_iteration(_delay: float) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", stop_after_iteration)

    with pytest.raises(asyncio.CancelledError):
        await run_scheduler(bot, service, interval=1)

    assert len(bot.sent) == 1
    assert service.deferred == []


@pytest.mark.asyncio
async def test_ambiguous_telegram_send_failure_is_not_retried(monkeypatch) -> None:
    service = FakeService()
    bot = FakeBot(send_error=True)

    async def stop_after_iteration(_delay: float) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", stop_after_iteration)

    with pytest.raises(asyncio.CancelledError):
        await run_scheduler(bot, service, interval=1)

    assert bot.sent == []
    assert service.deferred == []
    assert service.uncertain == [
        (12345, 42, "2026-12-06T13:00:00+00:00")
    ]



@pytest.mark.asyncio
async def test_message_id_persistence_retries_without_resending_message(monkeypatch) -> None:
    service = FakeService(save_failures=1)
    bot = FakeBot()
    sleep_calls = 0

    async def stop_after_second_iteration(_delay: float) -> None:
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", stop_after_second_iteration)

    with pytest.raises(asyncio.CancelledError):
        await run_scheduler(bot, service, interval=1)

    assert len(bot.sent) == 1
    assert service.saved == [
        (12345, 987, "2026-12-06T13:00:00+00:00")
    ]
    assert service.deferred == []



@pytest.mark.asyncio
async def test_expiry_notice_sent_when_message_id_save_failed_but_send_succeeded(
    monkeypatch,
) -> None:
    service = FakeService(save_failures=1)
    bot = FakeBot()
    expire_calls = 0
    due_calls = 0
    sleep_calls = 0

    async def expire_due():
        nonlocal expire_calls
        expire_calls += 1
        if expire_calls == 2:
            return [{"telegram_id": 12345, "message_id": None}]
        return []

    async def due_user_ids():
        nonlocal due_calls
        due_calls += 1
        return [12345] if due_calls == 1 else []

    async def stop_after_second_iteration(_delay: float) -> None:
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls == 2:
            raise asyncio.CancelledError

    service.expire_due = expire_due
    service.due_user_ids = due_user_ids
    monkeypatch.setattr(asyncio, "sleep", stop_after_second_iteration)

    with pytest.raises(asyncio.CancelledError):
        await run_scheduler(bot, service, interval=1)

    assert len(bot.sent) == 2
    assert "CAPTCHA-задание" in bot.sent[0][1]
    assert "Время задания истекло" in bot.sent[1][1]


@pytest.mark.asyncio
async def test_no_expiry_notice_for_challenge_that_was_never_sent(monkeypatch) -> None:
    service = FakeService()
    bot = FakeBot()
    sleep_calls = 0

    async def expire_due():
        return [{"telegram_id": 12345, "message_id": None}]

    async def no_due_users():
        return []

    async def stop_after_iteration(_delay: float) -> None:
        nonlocal sleep_calls
        sleep_calls += 1
        raise asyncio.CancelledError

    service.expire_due = expire_due
    service.due_user_ids = no_due_users
    monkeypatch.setattr(asyncio, "sleep", stop_after_iteration)

    with pytest.raises(asyncio.CancelledError):
        await run_scheduler(bot, service, interval=1)

    assert bot.sent == []



@pytest.mark.asyncio
async def test_message_id_persistence_finishes_before_scheduler_cancellation(
    monkeypatch,
) -> None:
    service = FakeService()
    bot = FakeBot()
    persistence_started = asyncio.Event()
    release_persistence = asyncio.Event()
    saved: list[tuple[int, int, str]] = []

    async def delayed_persist(
        telegram_id: int,
        message_id: int,
        *,
        challenge_number: int,
        task_expires_at: str,
    ) -> bool:
        persistence_started.set()
        await release_persistence.wait()
        saved.append((telegram_id, message_id, task_expires_at))
        return True

    service.set_task_message_id = delayed_persist

    async def never_sleep(_delay: float) -> None:
        await asyncio.Future()

    monkeypatch.setattr(asyncio, "sleep", never_sleep)
    scheduler = asyncio.create_task(run_scheduler(bot, service, interval=1))
    await asyncio.wait_for(persistence_started.wait(), timeout=1)
    scheduler.cancel()
    release_persistence.set()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(scheduler, timeout=1)

    assert len(bot.sent) == 1
    assert saved == [(12345, 987, "2026-12-06T13:00:00+00:00")]



@pytest.mark.asyncio
async def test_permanent_telegram_delivery_error_waits_until_challenge_expiry(
    monkeypatch,
) -> None:
    service = FakeService()
    method = SendMessage(chat_id=12345, text="CAPTCHA")
    bot = FakeBot(
        send_exception=TelegramForbiddenError(
            method=method, message="bot was blocked by the user"
        )
    )

    async def stop_after_iteration(_delay: float) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", stop_after_iteration)

    with pytest.raises(asyncio.CancelledError):
        await run_scheduler(bot, service, interval=1)

    assert service.retry_delays == [timedelta(minutes=30)]


@pytest.mark.asyncio
async def test_telegram_retry_after_is_respected_for_captcha_delivery(
    monkeypatch,
) -> None:
    service = FakeService()
    method = SendMessage(chat_id=12345, text="CAPTCHA")
    bot = FakeBot(
        send_exception=TelegramRetryAfter(
            method=method, message="Too Many Requests", retry_after=17
        )
    )

    async def stop_after_iteration(_delay: float) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", stop_after_iteration)

    with pytest.raises(asyncio.CancelledError):
        await run_scheduler(bot, service, interval=1)

    assert service.retry_delays == [timedelta(seconds=17)]
