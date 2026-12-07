"""Telegram handlers for the CAPTCHA Challenge bot."""

from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message, ReplyParameters

from tg_system.captcha_bot.service import CaptchaService
from tg_system.core.access import AccessService
from tg_system.core.activity import ActivityTracker
from tg_system.core.database import Database


def _is_private_user_message(message: Message) -> bool:
    """CAPTCHA tasks are delivered to users in private chats only."""
    return message.from_user is not None and message.chat.type == "private"


def _reply_parameters(message_id: int | None) -> ReplyParameters | None:
    """Send the response even if the original task message was deleted."""
    if message_id is None:
        return None
    return ReplyParameters(
        message_id=int(message_id),
        allow_sending_without_reply=True,
    )


def build_router(database: Database, service: CaptchaService, activity: ActivityTracker) -> Router:
    router = Router(name="captcha")
    access = AccessService(database)

    @router.message(CommandStart())
    async def start(message: Message) -> None:
        if not _is_private_user_message(message):
            return
        if not await service.register(message.from_user.id):
            await message.answer("Доступ к боту не разрешён. Обратись к владельцу.")
            return
        await activity.touch(message.from_user.id)
        await message.answer(
            "Ты подключён к CAPTCHA Challenge. Первое задание придёт автоматически "
            "через случайный интервал от 5 до 8 часов. На каждое задание даётся 30 минут."
        )

    @router.message(Command("help"))
    async def help_command(message: Message) -> None:
        if message.chat.type == "private":
            await message.answer(
                "После /start задания приходят автоматически через случайные 5–8 часов. "
                "На ответ даётся 30 минут; попытки не ограничены. За правильный ответ "
                "начисляется 1 балл. Команды: /start, /help."
            )

    @router.message()
    async def handle_answer(message: Message) -> None:
        if not _is_private_user_message(message):
            return
        if not await access.can_use(message.from_user.id, "captcha"):
            return
        await activity.touch(message.from_user.id)
        result = await service.answer(message.from_user.id, message.text or "")
        status = result["status"]
        task_message_id = result.get("message_id")
        reply = _reply_parameters(task_message_id)
        if status == "correct":
            await message.answer(
                f"Верно! Начислен 1 балл. Всего баллов: {result['points']}.",
                reply_parameters=reply,
            )
        elif status == "incorrect":
            await message.answer("Неверно. Попробуй ещё раз.", reply_parameters=reply)
        elif status == "expired":
            await message.answer("Время задания истекло. Следующее появится через 5–8 часов.")

    return router
