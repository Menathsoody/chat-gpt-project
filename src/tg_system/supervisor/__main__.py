"""Run the process supervisor as an independent application."""

import asyncio
import logging
import signal

from tg_system.core.config import get_settings
from tg_system.core.database import Database
from tg_system.core.logging import configure_logging
from tg_system.supervisor.lock import (
    SupervisorAlreadyRunningError,
    SupervisorInstanceLock,
)
from tg_system.supervisor.manager import ProcessManager
from tg_system.supervisor.registry import default_registry


async def _run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)

    instance_lock = SupervisorInstanceLock(settings.database_path)
    instance_lock.acquire()
    database = Database(settings.database_path, settings.sqlite_busy_timeout_ms)
    manager: ProcessManager | None = None
    try:
        await database.open()
        manager = ProcessManager(
            database,
            default_registry(),
            stop_timeout=settings.supervisor_stop_timeout_seconds,
            restart_limit=settings.supervisor_restart_limit,
            restart_window=settings.supervisor_restart_window_seconds,
            restart_delay=settings.supervisor_restart_delay_seconds,
            settings=settings,
        )
        # The previous Supervisor may have crashed after its model/helper process
        # detached from a bot. Recover persisted PID + creation-time identities
        # before accepting any new start commands.
        await manager.recover_orphans()
        monitor_task = asyncio.create_task(
            manager.run_monitor(settings.supervisor_poll_interval_seconds),
            name="process-supervisor",
        )
        loop = asyncio.get_running_loop()
        try:
            loop.add_signal_handler(signal.SIGTERM, monitor_task.cancel)
        except (NotImplementedError, RuntimeError):
            # Windows event loops may not support add_signal_handler.
            pass
        try:
            await monitor_task
        except asyncio.CancelledError:
            if not monitor_task.cancelled():
                raise
    finally:
        try:
            if manager is not None:
                await manager.close()
        finally:
            try:
                if database.is_open:
                    await database.close()
            finally:
                instance_lock.release()



def main() -> None:
    try:
        asyncio.run(_run())
    except SupervisorAlreadyRunningError as exc:
        logging.getLogger(__name__).warning("%s", exc)
    except KeyboardInterrupt:
        logging.getLogger(__name__).info("Supervisor interrupted")


if __name__ == "__main__":
    main()
