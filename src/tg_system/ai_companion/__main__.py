"""Run the AI Companion Telegram bot as an independent process."""

import asyncio
import logging
import signal

from aiogram import Bot, Dispatcher

from tg_system.ai_companion.client import LlamaCppClient
from tg_system.ai_companion.handlers import build_router
from tg_system.ai_companion.runtime import LlamaServerRuntime
from tg_system.ai_companion.service import CompanionService
from tg_system.ai_companion.status import run_status_reporter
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
from tg_system.core.spam_guard import SpamGuard


def _install_sigterm_handler(loop: asyncio.AbstractEventLoop, task: asyncio.Task) -> None:
    """Route SIGTERM into task cancellation, including during model startup."""
    try:
        loop.add_signal_handler(signal.SIGTERM, task.cancel)
    except (NotImplementedError, RuntimeError, ValueError):
        signal.signal(
            signal.SIGTERM,
            lambda *_: loop.call_soon_threadsafe(task.cancel),
        )


async def _close_resources(
    activity: ActivityTracker,
    service: CompanionService | None,
    client: LlamaCppClient | None,
    bot: Bot | None,
    runtime: LlamaServerRuntime | None,
    database: Database,
) -> None:
    """Attempt every cleanup step even when an earlier resource fails."""
    try:
        await activity.close()
    finally:
        try:
            if service is not None:
                await service.close()
        finally:
            try:
                if client is not None:
                    await client.close()
            finally:
                try:
                    if bot is not None:
                        await bot.session.close()
                finally:
                    try:
                        if runtime is not None:
                            await runtime.stop()
                    finally:
                        if database.is_open:
                            await database.close()


async def _run() -> None:
    loop = asyncio.get_running_loop()
    current_task = asyncio.current_task()
    if current_task is not None:
        _install_sigterm_handler(loop, current_task)

    settings = get_settings()
    if not settings.companion_bot_token:
        raise RuntimeError("TG_SYSTEM_COMPANION_BOT_TOKEN is required")

    configure_logging(settings.log_level)
    database = Database(settings.database_path, settings.sqlite_busy_timeout_ms)
    instance_lock = BotInstanceLock(settings.database_path, "companion")
    bot: Bot | None = None
    client: LlamaCppClient | None = None
    runtime: LlamaServerRuntime | None = None
    service: CompanionService | None = None
    status_task: asyncio.Task[None] | None = None
    activity = ActivityTracker(database, "companion")
    parent_guard_task = start_supervisor_parent_guard()
    try:
        await instance_lock.acquire(wait=parent_guard_task is not None)
        await database.open()
        await activity.recover_stale_sessions()
        if settings.companion_server_mode == "managed":
            runtime = LlamaServerRuntime(
                executable=settings.companion_server_executable,
                model_path=settings.companion_model_path,
                host=settings.companion_server_host,
                port=settings.companion_server_port,
                context_size=settings.companion_context_size,
                gpu_layers=settings.companion_server_gpu_layers,
                threads=settings.companion_server_threads,
                batch_size=settings.companion_server_batch_size,
                startup_timeout=settings.companion_server_startup_timeout_seconds,
                shutdown_timeout=settings.companion_server_shutdown_timeout_seconds,
                api_key=settings.companion_api_key,
            )
            await runtime.start()

        bot = Bot(token=settings.companion_bot_token)
        client = LlamaCppClient(
            settings.companion_api_base_url,
            timeout=settings.companion_request_timeout_seconds,
            api_key=settings.companion_api_key,
        )
        service = CompanionService(
            database,
            AccessService(database),
            client,
            system_prompt_path=settings.companion_system_prompt_path,
            model=settings.companion_model,
            context_size=settings.companion_context_size,
            max_output_tokens=settings.companion_max_tokens,
            temperature=settings.companion_temperature,
            top_p=settings.companion_top_p,
            queue_maxsize=settings.companion_queue_maxsize,
            history_scan_limit=settings.companion_history_scan_limit,
            worker_count=settings.companion_max_concurrent_requests,
        )
        dispatcher = Dispatcher()
        dispatcher.include_router(build_router(service, activity, SpamGuard(database)))
        await service.start()
        status_task = asyncio.create_task(
            run_status_reporter(
                database,
                client,
                mode=settings.companion_server_mode,
                model=settings.companion_model,
            ),
            name="llama-server-health-reporter",
        )
        await dispatcher.start_polling(
            bot,
            allowed_updates=dispatcher.resolve_used_update_types(),
        )
    finally:
        try:
            await stop_supervisor_parent_guard(parent_guard_task)
            if status_task is not None:
                status_task.cancel()
                await asyncio.gather(status_task, return_exceptions=True)
            await _close_resources(activity, service, client, bot, runtime, database)
        finally:
            instance_lock.release()


def main() -> None:
    try:
        asyncio.run(_run())
    except BotAlreadyRunningError as exc:
        logging.getLogger(__name__).warning("%s", exc)
    except (KeyboardInterrupt, asyncio.CancelledError):
        logging.getLogger(__name__).info("AI Companion stopped")


if __name__ == "__main__":
    main()
