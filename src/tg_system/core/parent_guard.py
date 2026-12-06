"""Detect loss of the parent Supervisor and stop managed bot polling."""

from __future__ import annotations

import asyncio
import logging
import math
import os
from dataclasses import dataclass

import psutil

logger = logging.getLogger(__name__)

_PARENT_PID_ENV = "TG_SYSTEM_SUPERVISOR_PID"
_PARENT_CREATE_TIME_ENV = "TG_SYSTEM_SUPERVISOR_CREATE_TIME"


@dataclass(frozen=True, slots=True)
class SupervisorParentGuard:
    """Identify a Supervisor by PID and creation time, not by PID alone."""

    pid: int
    create_time: float
    poll_interval: float = 1.0

    def __post_init__(self) -> None:
        if self.pid <= 0 or not math.isfinite(self.create_time) or self.create_time <= 0:
            raise ValueError("Supervisor parent identity is invalid")
        if self.poll_interval <= 0:
            raise ValueError("Parent guard poll interval must be positive")

    @classmethod
    def from_environment(cls) -> SupervisorParentGuard | None:
        """Return a guard for Supervisor-launched children, or None for manual runs."""
        raw_pid = os.getenv(_PARENT_PID_ENV)
        raw_create_time = os.getenv(_PARENT_CREATE_TIME_ENV)
        if raw_pid is None and raw_create_time is None:
            return None
        if raw_pid is None or raw_create_time is None:
            raise RuntimeError("Supervisor parent identity environment is incomplete")
        try:
            return cls(pid=int(raw_pid), create_time=float(raw_create_time))
        except (TypeError, ValueError) as exc:
            raise RuntimeError("Supervisor parent identity environment is invalid") from exc

    def _parent_is_alive(self) -> bool:
        try:
            parent = psutil.Process(self.pid)
            if not math.isclose(parent.create_time(), self.create_time, abs_tol=0.01):
                return False
            return parent.status() != psutil.STATUS_ZOMBIE
        except (psutil.NoSuchProcess, psutil.ZombieProcess, psutil.AccessDenied):
            # If identity cannot be verified, fail closed rather than leave an
            # unsupervised Telegram polling process running indefinitely.
            return False

    async def wait_for_parent_exit(self) -> None:
        """Return when the original Supervisor exits or its PID is reused."""
        while await asyncio.to_thread(self._parent_is_alive):
            await asyncio.sleep(self.poll_interval)


async def run_polling_with_parent_guard(
    dispatcher,
    bot,
    **polling_kwargs,
) -> None:
    """Run aiogram polling until it exits or its launching Supervisor disappears.

    Direct/manual bot launches have no parent identity and retain normal polling
    behavior. Supervisor-managed children cancel polling and enter their ordinary
    cleanup path when the exact parent process is no longer verifiably alive.
    """
    guard = SupervisorParentGuard.from_environment()
    if guard is None:
        await dispatcher.start_polling(bot, **polling_kwargs)
        return

    polling_task = asyncio.create_task(
        dispatcher.start_polling(bot, **polling_kwargs),
        name="telegram-polling",
    )
    parent_task = asyncio.create_task(
        guard.wait_for_parent_exit(),
        name="supervisor-parent-watch",
    )
    try:
        done, _ = await asyncio.wait(
            (polling_task, parent_task),
            return_when=asyncio.FIRST_COMPLETED,
        )
        if parent_task in done:
            await parent_task
            logger.error(
                "Supervisor process %s is no longer alive; stopping managed bot",
                guard.pid,
            )
            return
        await polling_task
    finally:
        for task in (polling_task, parent_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(polling_task, parent_task, return_exceptions=True)
