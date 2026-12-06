"""Telegram handlers for the private AI Companion chat."""

import logging

from aiogram import Router
from aiogram.filters import CommandStart
from aiogram.types import Message

from tg_system.ai_companion.service import CompanionService, QueueFullError
from tg_system.core.activity import ActivityTracker
from tg_system.core.spam_guard import SpamGuard

logger = logging.getLogger(__name__)


def split_telegram_text(text: str, *, limit: int = 4000) -> list[str]:
    """Split text by Telegram's UTF-16 code-unit limit without cutting code points."""
    if limit <= 0:
        raise ValueError("limit must be positive")
    chunks: list[str] = []
    current: list[str] = []
    current_units = 0
    for character in text:
        units = 2 if ord(character) > 0xFFFF else 1
        if current and current_units + units > limit:
            chunks.append("".join(current))
            current = []
            current_units = 0
        current.append(character)
        current_units += units
    if current:
        chunks.append("".join(current))
    return chunks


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
        return status != "blocked"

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
    async def chat(message: Message) -> None:
        if message.chat.type != "private" or message.from_user is None:
            return
        if not await enforce_spam_limit(message):
            return
        if message.text is None:
            await message.answer("Пока я принимаю только текстовые сообщения.")
            return
        try:
            answer = await service.ask(message.from_user.id, message.text)
            await activity.touch(message.from_user.id)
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
            for chunk in split_telegram_text(answer):
                await message.answer(chunk)

    return router
