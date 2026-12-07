"""Start the owner-only Admin Bot as an independent process."""

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand

from tg_system.admin_bot.handlers import build_router
from tg_system.admin_bot.monitor import SystemMonitor
from tg_system.admin_bot.monitor_alerts import run_monitor_alerts
from tg_system.core.bot_lock import BotAlreadyRunningError, BotInstanceLock
from tg_system.core.config import get_settings
from tg_system.core.database import Database
from tg_system.core.logging import configure_logging
from tg_system.supervisor.command_queue import SupervisorCommandQueue
from tg_system.supervisor.registry import default_registry


async def _run() -> None:
    settings = get_settings()
    if not settings.admin_bot_token:
        raise RuntimeError("TG_SYSTEM_ADMIN_BOT_TOKEN is required")
    if settings.owner_telegram_id is None:
        raise RuntimeError("TG_SYSTEM_OWNER_TELEGRAM_ID is required")

    configure_logging(settings.log_level)
    database = Database(settings.database_path, settings.sqlite_busy_timeout_ms)
    instance_lock = BotInstanceLock(settings.database_path, "admin")
    bot: Bot | None = None
    try:
        await instance_lock.acquire()
        await database.open()
        bot = Bot(token=settings.admin_bot_token)
        dispatcher = Dispatcher()
        registry = default_registry()
        queue = SupervisorCommandQueue(database, registry)
        dispatcher.include_router(
            build_router(
                database,
                settings.owner_telegram_id,
                queue,
                settings.backup_directory,
                backup_retention_days=settings.backup_retention_days,
                backup_max_count=settings.backup_max_count,
            )
        )
        commands = [
            BotCommand(command="start", description="Открыть панель управления"),
            BotCommand(command="help", description="Список команд"),
            BotCommand(command="bots", description="Состояние всех ботов"),
            BotCommand(command="startbot", description="Запустить бота"),
            BotCommand(command="stopbot", description="Остановить бота"),
            BotCommand(command="restartbot", description="Перезапустить бота"),
            BotCommand(command="add", description="Добавить в whitelist"),
            BotCommand(command="remove", description="Удалить из whitelist"),
            BotCommand(command="check", description="Проверить пользователя"),
            BotCommand(command="list", description="Список whitelist"),
            BotCommand(command="block", description="Заблокировать пользователя"),
            BotCommand(command="unblock", description="Снять блокировку"),
            BotCommand(command="blocks", description="Посмотреть блокировки"),
            BotCommand(command="scores", description="Результаты CAPTCHA"),
            BotCommand(command="anonymous_logs", description="Журнал анонимных сообщений"),
            BotCommand(command="stats", description="Общая статистика активности"),
            BotCommand(command="activity", description="Кто, когда и сколько пользовался ботами"),
            BotCommand(command="backup", description="Создать резервную копию"),
            BotCommand(command="pc", description="Мониторинг компьютера"),
        ]
        await bot.set_my_commands(commands)
        alert_task = (
            asyncio.create_task(
                run_monitor_alerts(
                    bot,
                    settings.owner_telegram_id,
                    SystemMonitor(),
                    settings,
                ),
                name="system-monitor-alerts",
            )
            if settings.monitor_alerts_enabled
            else None
        )
        try:
            await dispatcher.start_polling(
                bot,
                allowed_updates=dispatcher.resolve_used_update_types(),
            )
        finally:
            if alert_task is not None:
                alert_task.cancel()
                try:
                    await alert_task
                except asyncio.CancelledError:
                    pass
    finally:
        try:
            if bot is not None:
                await bot.session.close()
        finally:
            try:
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
        logging.getLogger(__name__).info("Admin Bot stopped")


if __name__ == "__main__":
    main()
