"""Per-bot cross-platform singleton locks shared by manual and managed launches."""

from __future__ import annotations

import asyncio
import errno
import math
import os
import time
from pathlib import Path
from typing import BinaryIO


class BotAlreadyRunningError(RuntimeError):
    """Raised when another process already owns this bot's instance lock."""


class BotInstanceLock:
    """Hold an OS advisory lock for one bot and one canonical database path.

    The lock file is deliberately retained. Removing a locked file can split
    contenders across different inodes and defeat mutual exclusion.
    """

    def __init__(self, database_path: Path, bot_name: str) -> None:
        if not bot_name or any(
            character not in "abcdefghijklmnopqrstuvwxyz0123456789_"
            for character in bot_name
        ):
            raise ValueError("Bot name contains unsupported characters")
        resolved_database = database_path.expanduser().resolve()
        self.bot_name = bot_name
        self.path = resolved_database.with_name(
            f"{resolved_database.name}.{bot_name}.bot.lock"
        )
        self.owner_path = self.path.with_name(f"{self.path.name}.owner")
        self._file: BinaryIO | None = None

    def try_acquire(self) -> bool:
        """Attempt to acquire the lock without waiting."""
        if self._file is not None:
            return True
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        if os.name == "nt":
            lock_flags |= getattr(os, "O_BINARY", 0)
        descriptor = os.open(self.path, lock_flags, 0o600)
        handle = os.fdopen(descriptor, "r+b")
        try:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
        except OSError:
            handle.close()
            raise

        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            contention_errnos = {errno.EACCES, errno.EAGAIN, errno.EDEADLK}
            contention_winerrors = {33, 36}
            if (
                exc.errno in contention_errnos
                or getattr(exc, "winerror", None) in contention_winerrors
            ):
                return False
            raise
        self._file = handle
        try:
            metadata = f"{os.getpid()} {time.time():.6f}"
            owner_flags = (
                os.O_CREAT | os.O_TRUNC | os.O_WRONLY
                | getattr(os, "O_NOFOLLOW", 0)
            )
            descriptor = os.open(self.owner_path, owner_flags, 0o600)
            with os.fdopen(descriptor, "w", encoding="ascii") as owner_file:
                owner_file.write(metadata)
                owner_file.flush()
        except OSError:
            self.release()
            raise
        return True

    def read_owner_metadata(self) -> tuple[int, float] | None:
        """Read the PID and acquisition timestamp of the current lock owner."""
        try:
            fields = self.owner_path.read_text(encoding="ascii").split()
            if len(fields) != 2:
                return None
            pid = int(fields[0])
            started_at = float(fields[1])
        except (OSError, UnicodeError, ValueError):
            return None
        if (
            pid <= 0
            or not math.isfinite(started_at)
            or started_at <= 0
            or started_at > time.time() + 60
        ):
            return None
        return pid, started_at

    async def acquire(
        self, *, wait: bool = False, poll_interval: float = 0.5
    ) -> None:
        """Acquire the lock; managed children may wait for a manual instance.

        Waiting is asynchronous and cancellation-safe: no worker thread can
        acquire the lock after the caller has been cancelled.
        """
        if poll_interval <= 0:
            raise ValueError("Lock poll interval must be positive")
        while not self.try_acquire():
            if not wait:
                raise BotAlreadyRunningError(
                    f"Another {self.bot_name} bot instance "
                    "already holds the lock"
                )
            await asyncio.sleep(poll_interval)

    def release(self) -> None:
        handle = self._file
        self._file = None
        if handle is None:
            return
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()
