"""Run the process supervisor as an independent application."""

import asyncio
import logging

from tg_system.core.config import get_settings
from tg_system.core.database import Database
from tg_system.core.logging import configure_logging
from tg_system.supervisor.manager import ProcessManager
from tg_system.supervisor.registry import default_registry


async def _run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    database = Database(settings.database_path, settings.sqlite_busy_timeout_ms)
    await database.open()
    manager = ProcessManager(
        database,
        default_registry(),
        stop_timeout=settings.supervisor_stop_timeout_seconds,
        restart_limit=settings.supervisor_restart_limit,
        restart_window=settings.supervisor_restart_window_seconds,
        restart_delay=settings.supervisor_restart_delay_seconds,
    )
    try:
        await manager.run_monitor(settings.supervisor_poll_interval_seconds)
    finally:
        await manager.close()
        await database.close()


def main() -> None:
    try:
        asyncio.run(_run())
    except KeyboardInterrupt:
        logging.getLogger(__name__).info("Supervisor interrupted")


if __name__ == "__main__":
    main()
