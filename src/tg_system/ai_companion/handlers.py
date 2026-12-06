"""Telegram handlers for the private AI Companion chat."""

import logging

from aiogram import Router
from aiogram.filters import CommandStart
from aiogram.types import Message

from tg_system.ai_companion.service import CompanionService, QueueFullError
from tg_system.core.activity import ActivityTracker

logger = logging.getLogger(__name__)


def build_router(service: CompanionService, activity: ActivityTracker) -> Router:
    router = Router(name="ai_companion")

    @router.message(CommandStart())
    async def start(message: Message) -> None:
        if message.chat.type != "private":
            return
        await message.answer(
            "Привет! Я готов общаться. Просто отправь мне сообщение. "
            "История диалога сохраняется отдельно для каждого пользователя."
        )

    @router.message()
    async def chat(message: Message) -> None:
        if message.chat.type != "private" or message.from_user is None:
            return
        if message.text is None:
            await message.answer("Пока я принимаю только текстовые сообщения.")
            return
        try:
            await activity.touch(message.from_user.id)
            answer = await service.ask(message.from_user.id, message.text)
        except PermissionError:
            await message.answer("Доступ к боту временно ограничен. Обратись к владельцу.")
        except QueueFullError:
            await message.answer("Сейчас слишком много запросов. Попробуй немного позже.")
        except ValueError as exc:
            await message.answer(str(exc))
        except Exception:
            logger.exception("Companion request failed for telegram_id=%s", message.from_user.id)
            await message.answer("Не удалось получить ответ от модели. Попробуй позже.")
        else:
            # Telegram messages are limited to 4096 characters.
            for offset in range(0, len(answer), 4000):
                await message.answer(answer[offset:offset + 4000])

    return router
