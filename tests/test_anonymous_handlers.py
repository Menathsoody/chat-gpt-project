"""Tests for Anonymous Bot delivery mapping recovery."""

import asyncio

import pytest
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.methods import SendMessage

from tg_system.anonymous_bot.handlers import (
    _deliver_to_recipient,
    _deliver_to_recipient_cancellation_safe,
    _record_delivery_with_retry,
    _send_message_with_rate_limit_retry,
    _SendPacer,
)


class FlakyAnonymousService:
    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.calls: list[tuple[int, int, int]] = []
        self.uncertain: list[tuple[int, int, str, int | None]] = []
        self.failed: list[tuple[int, int, str]] = []

    async def mark_delivery_sending(self, message_id: int, recipient_id: int) -> bool:
        return True

    async def mark_delivery_uncertain(
        self, message_id: int, recipient_id: int, error: str,
        *, telegram_message_id: int | None = None
    ) -> None:
        self.uncertain.append((message_id, recipient_id, error, telegram_message_id))

    async def mark_delivery_failed(
        self, message_id: int, recipient_id: int, error: str
    ) -> None:
        self.failed.append((message_id, recipient_id, error))

    async def record_delivery(
        self, message_id: int, recipient_id: int, telegram_message_id: int
    ) -> None:
        self.calls.append((message_id, recipient_id, telegram_message_id))
        if self.failures:
            self.failures -= 1
            raise RuntimeError("database temporarily unavailable")


@pytest.mark.asyncio
async def test_reply_mapping_retries_without_resending_telegram_message(monkeypatch) -> None:
    service = FlakyAnonymousService(failures=2)

    async def no_wait(_delay: float) -> None:
        return None

    monkeypatch.setattr("tg_system.anonymous_bot.handlers.asyncio.sleep", no_wait)

    saved = await _record_delivery_with_retry(service, 10, 20, 30)

    assert saved
    assert service.calls == [(10, 20, 30)] * 3


@pytest.mark.asyncio
async def test_reply_mapping_reports_persistent_database_failure(monkeypatch) -> None:
    service = FlakyAnonymousService(failures=3)

    async def no_wait(_delay: float) -> None:
        return None

    monkeypatch.setattr("tg_system.anonymous_bot.handlers.asyncio.sleep", no_wait)

    saved = await _record_delivery_with_retry(service, 11, 21, 31)

    assert not saved
    assert service.calls == [(11, 21, 31)] * 3



@pytest.mark.asyncio
async def test_anonymous_send_retries_explicit_telegram_rate_limit(monkeypatch) -> None:
    class RetryBot:
        def __init__(self) -> None:
            self.calls = 0

        async def send_message(
            self,
            recipient_id: int,
            text: str,
            *,
            reply_to_message_id: int | None,
            allow_sending_without_reply: bool,
        ):
            self.calls += 1
            if self.calls == 1:
                raise TelegramRetryAfter(
                    method=SendMessage(chat_id=recipient_id, text=text),
                    message="Too Many Requests",
                    retry_after=2,
                )
            return type(
                "SentMessage",
                (),
                {"message_id": 321},
            )()

    async def no_wait(delay: float) -> None:
        assert delay == 2

    monkeypatch.setattr("tg_system.anonymous_bot.handlers.asyncio.sleep", no_wait)
    bot = RetryBot()

    sent = await _send_message_with_rate_limit_retry(
        bot, 456, "hello", reply_to_message_id=None, pacer=_SendPacer(0, 0)
    )

    assert bot.calls == 2
    assert sent.message_id == 321


@pytest.mark.asyncio
async def test_anonymous_send_does_not_retry_ambiguous_failures() -> None:
    class FailingBot:
        calls = 0

        async def send_message(self, *_args, **_kwargs):
            self.calls += 1
            raise RuntimeError("network outcome is ambiguous")

    bot = FailingBot()
    with pytest.raises(RuntimeError, match="ambiguous"):
        await _send_message_with_rate_limit_retry(
            bot, 456, "hello", None, _SendPacer(0, 0)
        )

    assert bot.calls == 1



@pytest.mark.asyncio
async def test_anonymous_send_and_mapping_finish_before_handler_cancellation() -> None:
    service = FlakyAnonymousService(failures=0)
    started = asyncio.Event()
    release = asyncio.Event()

    class DelayedBot:
        async def send_message(self, *_args, **_kwargs):
            started.set()
            await release.wait()
            return type("SentMessage", (), {"message_id": 321})()

    task = asyncio.create_task(
        _deliver_to_recipient_cancellation_safe(
            DelayedBot(),
            service,
            12,
            22,
            "hello",
            None,
            _SendPacer(0, 0),
        )
    )
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()
    release.set()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=1)

    assert service.calls == [(12, 22, 321)]



@pytest.mark.asyncio
async def test_anonymous_send_pacer_spaces_concurrent_requests() -> None:
    pacer = _SendPacer(interval_seconds=0.1)
    loop = asyncio.get_running_loop()
    started: list[float] = []

    async def acquire() -> None:
        await pacer.wait_turn()
        started.append(loop.time())

    await asyncio.gather(acquire(), acquire(), acquire())

    assert len(started) == 3
    assert started[1] - started[0] >= 0.08
    assert started[2] - started[1] >= 0.08



@pytest.mark.asyncio
async def test_anonymous_send_pacer_respects_per_chat_limit() -> None:
    pacer = _SendPacer(interval_seconds=0, per_chat_interval_seconds=0.1)
    loop = asyncio.get_running_loop()
    started: list[float] = []

    await pacer.wait_turn(12345)
    started.append(loop.time())
    await pacer.wait_turn(12345)
    started.append(loop.time())

    assert started[1] - started[0] >= 0.08



@pytest.mark.asyncio
async def test_anonymous_per_chat_wait_does_not_block_other_chats() -> None:
    pacer = _SendPacer(interval_seconds=0, per_chat_interval_seconds=0.3)
    await pacer.wait_turn(12345)
    same_chat = asyncio.create_task(pacer.wait_turn(12345))
    await asyncio.sleep(0)

    started = asyncio.get_running_loop().time()
    await asyncio.wait_for(pacer.wait_turn(54321), timeout=0.1)
    elapsed = asyncio.get_running_loop().time() - started

    same_chat.cancel()
    with pytest.raises(asyncio.CancelledError):
        await same_chat
    assert elapsed < 0.1


@pytest.mark.asyncio
async def test_delivery_marks_network_failure_uncertain_without_retry():
    service = FlakyAnonymousService(failures=0)

    class AmbiguousBot:
        calls = 0

        async def send_message(self, *_args, **_kwargs):
            self.calls += 1
            raise RuntimeError("connection dropped after request write")

    bot = AmbiguousBot()
    delivered, mapping_failed = await _deliver_to_recipient(
        bot, service, 41, 42, "hello", None, _SendPacer(0, 0)
    )

    assert not delivered
    assert not mapping_failed
    assert bot.calls == 1
    assert len(service.uncertain) == 1
    assert service.uncertain[0][0:2] == (41, 42)


@pytest.mark.asyncio
async def test_delivery_saves_known_message_id_as_uncertain_if_mapping_retries_fail(
    monkeypatch,
):
    service = FlakyAnonymousService(failures=3)

    async def no_wait(_delay: float) -> None:
        return None

    monkeypatch.setattr("tg_system.anonymous_bot.handlers.asyncio.sleep", no_wait)

    class SuccessfulBot:
        async def send_message(self, *_args, **_kwargs):
            return type("SentMessage", (), {"message_id": 4321})()

    delivered, mapping_failed = await _deliver_to_recipient(
        SuccessfulBot(), service, 51, 52, "hello", None, _SendPacer(0, 0)
    )

    assert delivered
    assert mapping_failed
    assert service.uncertain[0][0:2] == (51, 52)
    assert service.uncertain[0][3] == 4321


@pytest.mark.asyncio
async def test_definitive_telegram_rejection_is_marked_failed_not_uncertain():
    service = FlakyAnonymousService(failures=0)
    method = SendMessage(chat_id=42, text="hello")
    error = TelegramForbiddenError(method=method, message="bot was blocked by the user")

    class ForbiddenBot:
        async def send_message(self, *_args, **_kwargs):
            raise error

    delivered, mapping_failed = await _deliver_to_recipient(
        ForbiddenBot(), service, 61, 42, "hello", None, _SendPacer(0, 0)
    )

    assert not delivered
    assert not mapping_failed
    assert len(service.failed) == 1
    assert service.failed[0][0:2] == (61, 42)
    assert service.uncertain == []


@pytest.mark.asyncio
async def test_anonymous_send_pacer_prunes_expired_chat_metadata() -> None:
    pacer = _SendPacer(interval_seconds=0, per_chat_interval_seconds=10)
    now = asyncio.get_running_loop().time()
    pacer._next_chat_send_at = {chat_id: now - 1 for chat_id in range(300)}
    pacer._calls = 255

    await pacer.wait_turn(99999)

    assert len(pacer._next_chat_send_at) == 1
    assert 99999 in pacer._next_chat_send_at
