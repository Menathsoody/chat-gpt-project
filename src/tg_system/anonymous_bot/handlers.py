"""Telegram handlers for anonymous private-chat messaging."""

import logging

from aiogram import Bot, Router
from aiogram.filters import CommandStart
from aiogram.types import Message

from tg_system.anonymous_bot.service import AnonymousService
from tg_system.core.activity import ActivityTracker
from tg_system.core.database import Database

logger = logging.getLogger(__name__)


def build_router(
    database: Database,
    service: AnonymousService,
    activity: ActivityTracker,
) -> Router:
    router = Router(name="anonymous")

    @router.message(CommandStart())
    async def start(message: Message) -> None:
        if message.from_user is None or message.chat.type != "private":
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
        for recipient in result["recipients"]:
            recipient_id = int(recipient["telegram_id"])
            try:
                sent = await bot.send_message(
                    recipient_id,
                    str(result["text"]),
                    reply_to_message_id=recipient["reply_to_message_id"],
                    allow_sending_without_reply=True,
                )
                await service.record_delivery(message_id, recipient_id, sent.message_id)
                delivered += 1
            except Exception:
                failed += 1
                logger.exception(
                    "Anonymous delivery failed: internal_message_id=%s recipient_id=%s",
                    message_id,
                    recipient_id,
                    exc_info=True,
                )

        if failed:
            logger.info(
                "Anonymous message %s: delivered=%s failed=%s", message_id, delivered, failed
            )
        await message.answer(f"Сообщение обработано. Получателей: {delivered}.")

    return router
