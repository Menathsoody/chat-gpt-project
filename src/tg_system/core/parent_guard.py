"""Detect loss of the parent Supervisor and stop managed bot lifecycles."""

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
            if not math.isclose(
                parent.create_time(), self.create_time, rel_tol=0.0, abs_tol=0.01
            ):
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


def start_supervisor_parent_guard() -> asyncio.Task[None] | None:
    """Watch the launching Supervisor for the complete bot lifecycle.

    The watcher cancels the bot's main task on parent loss. The bot's existing
    finally block then closes Telegram, database, scheduler, and model resources.
    """
    guard = SupervisorParentGuard.from_environment()
    if guard is None:
        return None

    owner = asyncio.current_task()
    if owner is None:
        raise RuntimeError("Parent guard must be started inside an asyncio task")

    async def watch_parent() -> None:
        await guard.wait_for_parent_exit()
        logger.error(
            "Supervisor process %s is no longer alive; stopping managed bot",
            guard.pid,
        )
        if not owner.done() and owner.cancelling() == 0:
            owner.cancel()

    return asyncio.create_task(watch_parent(), name="supervisor-parent-watch")


async def stop_supervisor_parent_guard(task: asyncio.Task[None] | None) -> None:
    """Stop the watcher before resource cleanup begins."""
    if task is None:
        return
    if not task.done():
        task.cancel()
    await asyncio.gather(task, return_exceptions=True)
