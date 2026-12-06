"""Run the Anonymous Bot independently."""

import asyncio
import logging

from aiogram import Bot, Dispatcher

from tg_system.anonymous_bot.handlers import build_router
from tg_system.anonymous_bot.service import AnonymousService
from tg_system.core.activity import ActivityTracker
from tg_system.core.config import get_settings
from tg_system.core.database import Database
from tg_system.core.logging import configure_logging
from tg_system.core.parent_guard import (
    start_supervisor_parent_guard,
    stop_supervisor_parent_guard,
)


async def _run() -> None:
    parent_guard_task = start_supervisor_parent_guard()
    settings = get_settings()
    if not settings.anonymous_bot_token:
        raise RuntimeError("TG_SYSTEM_ANONYMOUS_BOT_TOKEN is required")

    configure_logging(settings.log_level)
    database = Database(settings.database_path, settings.sqlite_busy_timeout_ms)
    activity = ActivityTracker(database, "anonymous")
    bot: Bot | None = None
    try:
        await database.open()
        bot = Bot(token=settings.anonymous_bot_token)
        dispatcher = Dispatcher()
        dispatcher.include_router(build_router(database, AnonymousService(database), activity))
        await dispatcher.start_polling(
            bot,
            allowed_updates=dispatcher.resolve_used_update_types(),
        )
    finally:
        try:
            if database.is_open:
                await activity.close()
        finally:
            try:
                if bot is not None:
                    await bot.session.close()
            finally:
        await stop_supervisor_parent_guard(parent_guard_task)
                if database.is_open:
                    await database.close()


def main() -> None:
    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        logging.getLogger(__name__).info("Anonymous Bot stopped")


if __name__ == "__main__":
    main()
