"""Telegram handlers for the private AI Companion chat."""

import logging

from aiogram import Router
from aiogram.filters import CommandStart
from aiogram.types import Message, Update

from tg_system.ai_companion.service import CompanionService, QueueFullError
from tg_system.core.activity import ActivityTracker
from tg_system.core.spam_guard import SpamGuard, is_allowed_status
from tg_system.core.telegram_text import split_telegram_text

logger = logging.getLogger(__name__)


def build_router(
    service: CompanionService,
    activity: ActivityTracker,
    spam_guard: SpamGuard,
) -> Router:
    router = Router(name="ai_companion")

    async def enforce_spam_limit(message: Message) -> bool:
        if message.from_user is None:
            return False
        status = await spam_guard.check(message.from_user.id, "companion")
        if status == "newly_blocked":
            await message.answer(
                "Слишком много сообщений. Доступ к Companion и Anonymous "
                "заблокирован на 30 минут."
            )
            return False
        return is_allowed_status(status)

    @router.message(CommandStart())
    async def start(message: Message) -> None:
        if message.chat.type != "private" or message.from_user is None:
            return
        if not await enforce_spam_limit(message):
            return
        await message.answer(
            "Привет! Я готов общаться. Просто отправь мне сообщение. "
            "История диалога сохраняется отдельно для каждого пользователя."
        )

    @router.message()
    async def chat(message: Message, event_update: Update) -> None:
        if message.chat.type != "private" or message.from_user is None:
            return
        if not await enforce_spam_limit(message):
            return
        if message.text is None:
            await message.answer("Пока я принимаю только текстовые сообщения.")
            return
        update_id = event_update.update_id
        claimed = False
        try:
            claimed = await service.claim_update(update_id, message.from_user.id)
            if not claimed:
                logger.info("Ignoring duplicate Companion update_id=%s", update_id)
                return
            answer = await service.ask(message.from_user.id, message.text)
        except PermissionError:
            if claimed:
                await service.release_update(update_id)
            await message.answer("Доступ к боту временно ограничен. Обратись к владельцу.")
        except QueueFullError:
            if claimed:
                await service.release_update(update_id)
            await message.answer("Сейчас слишком много запросов. Попробуй немного позже.")
        except ValueError as exc:
            if claimed:
                await service.release_update(update_id)
            await message.answer(str(exc))
        except Exception:
            if claimed:
                await service.release_update(update_id)
            logger.exception("Companion request failed for telegram_id=%s", message.from_user.id)
            await message.answer("Не удалось получить ответ от модели. Попробуй позже.")
        else:
            try:
                await activity.touch(message.from_user.id)
            except Exception:
                logger.exception(
                    "Could not update Companion activity for telegram_id=%s",
                    message.from_user.id,
                )
            try:
                for chunk in split_telegram_text(answer):
                    await message.answer(chunk)
                await service.complete_update(update_id)
            except Exception:
                await service.release_update(update_id)
                raise

    return router
