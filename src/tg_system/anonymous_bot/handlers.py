"""Telegram handlers for anonymous private-chat messaging."""

import asyncio
import logging

from aiogram import Bot, Router
from aiogram.exceptions import TelegramRetryAfter
from aiogram.filters import CommandStart
from aiogram.types import Message

from tg_system.anonymous_bot.service import AnonymousService
from tg_system.core.activity import ActivityTracker
from tg_system.core.database import Database
from tg_system.core.spam_guard import SpamGuard
from tg_system.core.telegram_text import telegram_text_length

logger = logging.getLogger(__name__)


class _SendPacer:
    """Bounded global and per-chat pacing for outgoing Telegram messages."""

    def __init__(
        self,
        interval_seconds: float = 0.05,
        per_chat_interval_seconds: float = 1.05,
    ) -> None:
        if interval_seconds < 0 or per_chat_interval_seconds < 0:
            raise ValueError("Send intervals must not be negative")
        self._interval = interval_seconds
        self._per_chat_interval = per_chat_interval_seconds
        self._lock = asyncio.Lock()
        self._next_send_at = 0.0
        self._next_chat_send_at: dict[int, float] = {}
        self._calls = 0

    async def wait_turn(self, chat_id: int | None = None) -> None:
        loop = asyncio.get_running_loop()
        while True:
            async with self._lock:
                now = loop.time()
                chat_deadline = (
                    self._next_chat_send_at.get(chat_id, 0.0)
                    if chat_id is not None else 0.0
                )
                delay = max(self._next_send_at, chat_deadline) - now
                if delay <= 0:
                    now = loop.time()
                    self._next_send_at = now + self._interval
                    if chat_id is not None:
                        self._next_chat_send_at[chat_id] = (
                            now + self._per_chat_interval
                        )
                    self._calls += 1
                    if self._calls % 256 == 0:
                        self._next_chat_send_at = {
                            key: deadline
                            for key, deadline in self._next_chat_send_at.items()
                            if deadline > now
                        }
                    return
            # Never hold the global lock while waiting for one recipient's delay.
            await asyncio.sleep(delay)


async def _send_message_with_rate_limit_retry(
    bot: Bot,
    recipient_id: int,
    text: str,
    reply_to_message_id: int | None,
    pacer: _SendPacer,
) -> Message:
    """Retry an explicit Telegram 429 once; never retry ambiguous network failures."""
    await pacer.wait_turn(recipient_id)
    try:
        return await bot.send_message(
            recipient_id,
            text,
            reply_to_message_id=reply_to_message_id,
            allow_sending_without_reply=True,
        )
    except TelegramRetryAfter as exc:
        logger.warning(
            "Telegram rate limit for anonymous recipient %s; retrying after %s seconds",
            recipient_id,
            exc.retry_after,
        )
        await asyncio.sleep(exc.retry_after)
        await pacer.wait_turn(recipient_id)
        return await bot.send_message(
            recipient_id,
            text,
            reply_to_message_id=reply_to_message_id,
            allow_sending_without_reply=True,
        )


async def _record_delivery_with_retry(
    service: AnonymousService,
    message_id: int,
    recipient_id: int,
    telegram_message_id: int,
) -> bool:
    """Retry only the database mapping after Telegram has already delivered a copy."""
    for attempt in range(3):
        try:
            await service.record_delivery(message_id, recipient_id, telegram_message_id)
            return True
        except Exception:
            if attempt == 2:
                logger.exception(
                    "Anonymous copy was delivered but its reply mapping could not be saved: "
                    "internal_message_id=%s recipient_id=%s telegram_message_id=%s",
                    message_id,
                    recipient_id,
                    telegram_message_id,
                )
                return False
            logger.warning(
                "Retrying anonymous reply mapping persistence "
                "(attempt=%s/3, internal_message_id=%s, recipient_id=%s)",
                attempt + 2,
                message_id,
                recipient_id,
            )
            await asyncio.sleep(0.1 * (attempt + 1))
    return False


async def _deliver_to_recipient(
    bot: Bot,
    service: AnonymousService,
    message_id: int,
    recipient_id: int,
    text: str,
    reply_to_message_id: int | None,
    pacer: _SendPacer,
) -> tuple[bool, bool]:
    """Send one copy and persist its reply mapping before reporting completion."""
    try:
        sent = await _send_message_with_rate_limit_retry(
            bot, recipient_id, text, reply_to_message_id, pacer
        )
    except Exception:
        logger.exception(
            "Anonymous Telegram delivery failed: internal_message_id=%s recipient_id=%s",
            message_id,
            recipient_id,
        )
        return False, False
    saved = await _record_delivery_with_retry(
        service, message_id, recipient_id, sent.message_id
    )
    return True, not saved


async def _deliver_to_recipient_cancellation_safe(
    bot: Bot,
    service: AnonymousService,
    message_id: int,
    recipient_id: int,
    text: str,
    reply_to_message_id: int | None,
    pacer: _SendPacer,
) -> tuple[bool, bool]:
    """Finish an in-flight send and its reply mapping before handler shutdown."""
    task = asyncio.create_task(
        _deliver_to_recipient(
            bot,
            service,
            message_id,
            recipient_id,
            text,
            reply_to_message_id,
            pacer,
        )
    )
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        try:
            await asyncio.shield(task)
        except Exception:
            logger.exception(
                "Could not finish anonymous delivery during shutdown for recipient %s",
                recipient_id,
            )
        raise


def build_router(
    database: Database,
    service: AnonymousService,
    activity: ActivityTracker,
) -> Router:
    router = Router(name="anonymous")
    spam_guard = SpamGuard(database)
    send_pacer = _SendPacer()

    async def enforce_spam_limit(message: Message) -> bool:
        if message.from_user is None:
            return False
        status = await spam_guard.check(message.from_user.id, "anonymous")
        if status == "newly_blocked":
            await message.answer(
                "Слишком много сообщений. Доступ к Companion и Anonymous "
                "заблокирован на 30 минут."
            )
            return False
        return status != "blocked"

    @router.message(CommandStart())
    async def start(message: Message) -> None:
        if message.from_user is None or message.chat.type != "private":
            return
        if not await enforce_spam_limit(message):
            return
        if not await service.register(message.from_user.id):
            await message.answer("Доступ к анонимному обмену не разрешён. Обратись к владельцу.")
            return
        await activity.touch(message.from_user.id)
        await message.answer(
            "Ты подключён к анонимному обмену сообщениями. Отправляй обычный текст — "
            "его получат остальные активные участники. Твой аккаунт им не показывается. "
            "Ограничение: одно сообщение в минуту."
        )

    @router.message()
    async def relay(message: Message, bot: Bot) -> None:
        if message.from_user is None or message.chat.type != "private":
            return
        if not await enforce_spam_limit(message):
            return
        if message.text is None:
            await message.answer("Пока поддерживаются только текстовые сообщения.")
            return

        reply_id = message.reply_to_message.message_id if message.reply_to_message else None
        result = await service.prepare_message(
            message.from_user.id,
            message.text,
            reply_to_telegram_message_id=reply_id,
        )
        status = result["status"]
        if status not in {"forbidden", "empty", "too_long", "unknown_reply", "rate_limited"}:
            await activity.touch(message.from_user.id)
        if status == "forbidden":
            await message.answer(
                "Нет доступа. Проверь, что ты запускал бота и добавлен в whitelist."
            )
            return
        if status == "empty":
            await message.answer("Пустое сообщение отправить нельзя.")
            return
        if status == "too_long":
            await message.answer("Сообщение слишком длинное. Максимум — 4096 символов.")
            return
        if status == "unknown_reply":
            await message.answer(
                "Не удалось определить исходное сообщение. Ответь через Reply на копию, "
                "которую прислал этот бот."
            )
            return
        if status == "rate_limited":
            await message.answer(
                f"Подожди ещё {result['retry_after']} сек. перед следующим сообщением."
            )
            return

        message_id = int(result["message_id"])
        delivered = 0
        failed = 0
        mapping_failed = 0
        for recipient in result["recipients"]:
            recipient_id = int(recipient["telegram_id"])
            was_delivered, mapping_not_saved = (
                await _deliver_to_recipient_cancellation_safe(
                    bot,
                    service,
                    message_id,
                    recipient_id,
                    str(result["text"]),
                    recipient["reply_to_message_id"],
                    send_pacer,
                )
            )
            if not was_delivered:
                failed += 1
                continue
            delivered += 1
            if mapping_not_saved:
                mapping_failed += 1

        if failed or mapping_failed:
            logger.info(
                "Anonymous message %s: delivered=%s delivery_failed=%s mapping_failed=%s",
                message_id,
                delivered,
                failed,
                mapping_failed,
            )
        response = f"Сообщение обработано. Получателей: {delivered}."
        if mapping_failed:
            response += (
                f" Для {mapping_failed} получателей не удалось сохранить связь для Reply; "
                "ответ на их копии может не распознаться."
            )
        await message.answer(response)

    return router
