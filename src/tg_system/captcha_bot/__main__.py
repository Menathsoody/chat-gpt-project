"""Run the CAPTCHA Challenge bot independently."""

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand

from tg_system.captcha_bot.handlers import build_router
from tg_system.captcha_bot.scheduler import run_scheduler
from tg_system.captcha_bot.service import CaptchaService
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
    if not settings.captcha_bot_token:
        raise RuntimeError("TG_SYSTEM_CAPTCHA_BOT_TOKEN is required")

    configure_logging(settings.log_level)
    database = Database(settings.database_path, settings.sqlite_busy_timeout_ms)
    instance_lock = BotInstanceLock(settings.database_path, "captcha")
    activity = ActivityTracker(database, "captcha")
    bot: Bot | None = None
    scheduler: asyncio.Task[None] | None = None
    parent_guard_task = start_supervisor_parent_guard()
    try:
        await instance_lock.acquire(wait=parent_guard_task is not None)
        await database.open()
        await activity.recover_stale_sessions()
        bot = Bot(token=settings.captcha_bot_token)
        dispatcher = Dispatcher()
        service = CaptchaService(database)
        dispatcher.include_router(build_router(database, service, activity))
        await bot.set_my_commands([
            BotCommand(command="start", description="Подключиться к CAPTCHA"),
            BotCommand(command="help", description="Правила и порядок заданий"),
        ])
        scheduler = asyncio.create_task(
            run_scheduler(bot, service),
            name="captcha-scheduler",
        )
        await dispatcher.start_polling(
            bot,
            allowed_updates=dispatcher.resolve_used_update_types(),
        )
    finally:
        try:
            await stop_supervisor_parent_guard(parent_guard_task)
            try:
                if scheduler is not None:
                    scheduler.cancel()
                    try:
                        await scheduler
                    except asyncio.CancelledError:
                        pass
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
        finally:
            instance_lock.release()


def main() -> None:
    try:
        asyncio.run(_run())
    except BotAlreadyRunningError as exc:
        logging.getLogger(__name__).warning("%s", exc)
    except KeyboardInterrupt:
        logging.getLogger(__name__).info("CAPTCHA Bot stopped")


if __name__ == "__main__":
    main()
