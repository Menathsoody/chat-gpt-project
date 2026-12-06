"""Cross-platform exclusive lock preventing duplicate Supervisor instances."""

from __future__ import annotations

import errno
import os
from pathlib import Path
from typing import BinaryIO


class SupervisorAlreadyRunningError(RuntimeError):
    """Raised when another Supervisor owns the database-scoped lock."""


class SupervisorInstanceLock:
    """Hold an OS advisory lock beside the shared database for this process lifetime.

    The lock is released automatically by the operating system after a crash. The
    lock file itself is intentionally retained: unlinking it can split concurrent
    contenders across different inodes.
    """

    def __init__(self, database_path: Path) -> None:
        resolved_database = database_path.expanduser().resolve()
        self.path = resolved_database.with_name(resolved_database.name + ".supervisor.lock")
        self._file: BinaryIO | None = None

    def acquire(self) -> None:
        if self._file is not None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+b")
        try:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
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
                raise SupervisorAlreadyRunningError(
                    "Another Supervisor instance already owns this database"
                ) from exc
            raise
        self._file = handle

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

    def __enter__(self) -> SupervisorInstanceLock:
        self.acquire()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.release()
