"""Run the Anonymous Bot independently."""

import asyncio
import logging

from aiogram import Bot, Dispatcher

from tg_system.anonymous_bot.handlers import (
    _SendPacer,
    build_router,
    recover_pending_deliveries,
)
from tg_system.anonymous_bot.service import AnonymousService
from tg_system.core.activity import ActivityTracker
from tg_system.core.bot_lock import BotAlreadyRunningError, BotInstanceLock
from tg_system.core.config import get_settings
from tg_system.core.database import Database
from tg_system.core.logging import configure_logging
from tg_system.core.telegram import create_telegram_bot
from tg_system.core.parent_guard import (
    start_supervisor_parent_guard,
    stop_supervisor_parent_guard,
)


async def _run() -> None:
    settings = get_settings()
    if not settings.anonymous_bot_token:
        raise RuntimeError("TG_SYSTEM_ANONYMOUS_BOT_TOKEN is required")

    configure_logging(settings.log_level)
    database = Database(settings.database_path, settings.sqlite_busy_timeout_ms)
    instance_lock = BotInstanceLock(settings.database_path, "anonymous")
    activity = ActivityTracker(database, "anonymous")
    bot: Bot | None = None
    parent_guard_task = start_supervisor_parent_guard()
    try:
        await instance_lock.acquire(wait=parent_guard_task is not None)
        await database.open()
        await activity.recover_stale_sessions()
        bot = create_telegram_bot(settings.anonymous_bot_token, settings.telegram_proxy)
        anonymous_service = AnonymousService(database)
        send_pacer = _SendPacer()
        dispatcher = Dispatcher()
        dispatcher.include_router(
            build_router(database, anonymous_service, activity, send_pacer)
        )
        recovery_task = asyncio.create_task(
            recover_pending_deliveries(bot, anonymous_service, send_pacer),
            name="anonymous-outbox-recovery",
        )
        try:
            await dispatcher.start_polling(
                bot,
                allowed_updates=dispatcher.resolve_used_update_types(),
            )
        finally:
            if not recovery_task.done():
                recovery_task.cancel()
            recovery = await asyncio.gather(recovery_task, return_exceptions=True)
            if recovery and isinstance(recovery[0], dict):
                logging.getLogger(__name__).info(
                    "Anonymous delivery recovery completed: %s", recovery[0]
                )
            elif recovery and isinstance(recovery[0], BaseException) and not isinstance(
                recovery[0], asyncio.CancelledError
            ):
                logging.getLogger(__name__).error(
                    "Anonymous delivery recovery failed",
                    exc_info=(type(recovery[0]), recovery[0], recovery[0].__traceback__),
                )
    finally:
        try:
            await stop_supervisor_parent_guard(parent_guard_task)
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
        logging.getLogger(__name__).info("Anonymous Bot stopped")


if __name__ == "__main__":
    main()
