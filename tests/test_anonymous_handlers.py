"""Tests for Anonymous Bot delivery mapping recovery."""

import pytest

from tg_system.anonymous_bot.handlers import _record_delivery_with_retry


class FlakyAnonymousService:
    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.calls: list[tuple[int, int, int]] = []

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
