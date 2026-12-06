"""Run the Blackjack bot as an independent process."""

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand

from tg_system.blackjack.handlers import build_router
from tg_system.blackjack.service import BlackjackService
from tg_system.core.access import AccessService
from tg_system.core.activity import ActivityTracker
from tg_system.core.bot_lock import BotAlreadyRunningError, BotInstanceLock
from tg_system.core.config import get_settings
from tg_system.core.database import Database
from tg_system.core.logging import configure_logging
from tg_system.core.parent_guard import (
    start_supervisor_parent_guard,
    stop_supervisor_parent_guard,
)


async def _run() -> None:
    settings = get_settings()
    if not settings.blackjack_bot_token:
        raise RuntimeError("TG_SYSTEM_BLACKJACK_BOT_TOKEN is required")
    if settings.owner_telegram_id is None:
        raise RuntimeError("TG_SYSTEM_OWNER_TELEGRAM_ID is required")

    configure_logging(settings.log_level)
    database = Database(settings.database_path, settings.sqlite_busy_timeout_ms)
    instance_lock = BotInstanceLock(settings.database_path, "blackjack")
    activity = ActivityTracker(database, "blackjack")
    bot: Bot | None = None
    parent_guard_task = start_supervisor_parent_guard()
    try:
        await instance_lock.acquire(wait=parent_guard_task is not None)
        await database.open()
        await activity.recover_stale_sessions()
        bot = Bot(token=settings.blackjack_bot_token)
        dispatcher = Dispatcher()
        service = BlackjackService(database, AccessService(database))
        dispatcher.include_router(
            build_router(service, activity, settings.owner_telegram_id)
        )
        await bot.set_my_commands([
            BotCommand(command="start", description="Открыть бота"),
            BotCommand(command="join", description="Присоединиться к приглашённому лобби"),
            BotCommand(command="create_lobby", description="Создать игровое лобби для игрока"),
            BotCommand(command="play", description="Начать или продолжить игру"),
            BotCommand(command="hit", description="Взять карту"),
            BotCommand(command="stand", description="Завершить ход"),
            BotCommand(command="use", description="Использовать предмет"),
            BotCommand(command="take", description="Выбрать предмет"),
            BotCommand(command="dice", description="Выбрать карту из двух"),
        ])
        await dispatcher.start_polling(
            bot,
            allowed_updates=dispatcher.resolve_used_update_types(),
        )
    finally:
        try:
            await stop_supervisor_parent_guard(parent_guard_task)
        finally:
            try:
                if database.is_open:
                    await activity.close()
            finally:
                try:
                    if bot is not None:
                        await bot.session.close()
                finally:
                    if database.is_open:
                        await database.close()
                    instance_lock.release()


def main() -> None:
    try:
        asyncio.run(_run())
    except BotAlreadyRunningError as exc:
        logging.getLogger(__name__).warning("%s", exc)
    except KeyboardInterrupt:
        logging.getLogger(__name__).info("Blackjack Bot stopped")


if __name__ == "__main__":
    main()
