"""Cross-platform lifecycle manager for allow-listed child processes."""

import asyncio
import logging
import math
import os
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import psutil

from tg_system.core.config import Settings
from tg_system.core.database import Database
from tg_system.supervisor.command_queue import SupervisorCommandQueue
from tg_system.supervisor.registry import ProcessDefinition

logger = logging.getLogger(__name__)

_CHILD_ENV_ALLOWLIST = frozenset({
    "ALL_PROXY",
    "APPDATA",
    "COMSPEC",
    "CUDA_HOME",
    "CUDA_PATH",
    "DYLD_LIBRARY_PATH",
    "HOMEDRIVE",
    "HOMEPATH",
    "HOME",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "LANG",
    "LANGUAGE",
    "LD_LIBRARY_PATH",
    "LOCALAPPDATA",
    "NO_PROXY",
    "PATH",
    "PATHEXT",
    "PROGRAMDATA",
    "PUBLIC",
    "PYTHONDONTWRITEBYTECODE",
    "PYTHONIOENCODING",
    "PYTHONUNBUFFERED",
    "PYTHONUTF8",
    "SSL_CERT_DIR",
    "SSL_CERT_FILE",
    "SYSTEMROOT",
    "TEMP",
    "TMP",
    "TMPDIR",
    "TZ",
    "USERPROFILE",
    "WINDIR",
})

_CHILD_ENV_ALLOW_PREFIXES = (
    "CUDA_",
    "HIP_",
    "HSA_",
    "KMP_",
    "LC_",
    "NVIDIA_",
    "OMP_",
    "ROCR_",
    "VK_",
)

ProcessState = Literal["stopped", "running", "restarting", "failed"]


@dataclass(frozen=True, slots=True)
class ProcessSnapshot:
    """Read-only process state suitable for an administrative status screen."""

    name: str
    state: ProcessState
    pid: int | None
    started_at: str | None
    last_crash_at: str | None
    restart_count: int
    last_error: str | None


@dataclass(slots=True)
class _ManagedProcess:
    definition: ProcessDefinition
    process: asyncio.subprocess.Process | None = None
    state: ProcessState = "stopped"
    started_at: str | None = None
    last_crash_at: str | None = None
    last_error: str | None = None
    restart_times: deque[float] = field(default_factory=deque)
    expected_stop: bool = False
    descendants: dict[int, float] = field(default_factory=dict)
    persisted_descendants: dict[int, float] = field(default_factory=dict)


def _terminate_tracked_descendants(descendants: dict[int, float]) -> bool:
    """Terminate only previously observed child PIDs whose creation time still matches."""
    active: list[psutil.Process] = []
    for pid, expected_create_time in descendants.items():
        try:
            process = psutil.Process(pid)
        except psutil.NoSuchProcess:
            continue
        except psutil.Error:
            logger.exception("Could not inspect tracked subprocess PID %s", pid)
            return False
        try:
            created_at = process.create_time()
        except psutil.NoSuchProcess:
            continue
        except psutil.Error:
            logger.exception("Could not verify creation time for subprocess PID %s", pid)
            return False
        if math.isclose(
            created_at, expected_create_time, rel_tol=0.0, abs_tol=0.01
        ):
            active.append(process)

    for process in active:
        try:
            process.terminate()
        except psutil.Error:
            continue

    _gone, alive = psutil.wait_procs(active, timeout=1.0)
    for process in alive:
        try:
            process.kill()
        except psutil.Error:
            continue
    if alive:
        _gone, still_alive = psutil.wait_procs(alive, timeout=1.0)
        if still_alive:
            logger.error(
                "Could not terminate tracked subprocesses: %s",
                [process.pid for process in still_alive],
            )
            return False
    return True


class ProcessManager:
    """Start, stop, inspect, and recover only registered application processes.

    The manager never invokes a shell. Each child is launched with a fixed
    interpreter, module name, and argument list using create_subprocess_exec.
    """

    def __init__(
        self,
        database: Database,
        registry: dict[str, ProcessDefinition],
        *,
        project_root: Path | None = None,
        stop_timeout: float = 10.0,
        restart_limit: int = 3,
        restart_window: float = 300.0,
        restart_delay: float = 2.0,
        settings: Settings | None = None,
    ) -> None:
        if stop_timeout <= 0 or restart_window <= 0 or restart_delay < 0:
            raise ValueError("Process timing settings are invalid")
        if restart_limit < 0:
            raise ValueError("restart_limit cannot be negative")
        if any(name != definition.name for name, definition in registry.items()):
            raise ValueError("Registry keys must match process definition names")

        self._database = database
        self._registry = dict(registry)
        self._commands = SupervisorCommandQueue(database, registry)
        self._project_root = (project_root or Path.cwd()).resolve()
        self._stop_timeout = stop_timeout
        self._restart_limit = restart_limit
        self._restart_window = restart_window
        self._restart_delay = restart_delay
        self._settings_environment = (
            {
                f"TG_SYSTEM_{name.upper()}": str(value)
                for name, value in settings.model_dump().items()
                if value is not None
            }
            if settings is not None
            else {}
        )
        self._items = {
            name: _ManagedProcess(definition)
            for name, definition in self._registry.items()
        }
        self._lock = asyncio.Lock()
        self._closing = False

    async def recover_orphans(self) -> None:
        """Terminate persisted model/helper processes left by a previous Supervisor."""
        for item in self._items.values():
            rows = await self._database.fetch_all(
                """SELECT pid, create_time FROM supervisor_child_processes
                   WHERE process_name = ?""",
                (item.definition.name,),
            )
            item.descendants = {
                int(row["pid"]): float(row["create_time"]) for row in rows
            }
            item.persisted_descendants = dict(item.descendants)
            if not await self._terminate_descendants(item):
                item.state = "failed"
                item.last_error = "Could not recover previous child processes"
                raise RuntimeError(
                    f"Could not safely recover child processes for {item.definition.name}"
                )
            if rows:
                logger.warning(
                    "Recovered %s orphaned subprocess record(s) for %s",
                    len(rows),
                    item.definition.name,
                )

    async def start(self, name: str) -> ProcessSnapshot:
        """Start a registered process; repeated start requests are idempotent."""
        item = self._get_item(name)
        async with self._lock:
            return await self._start_locked(item)

    async def stop(self, name: str) -> ProcessSnapshot:
        """Stop a process gracefully, escalating to kill after the timeout."""
        item = self._get_item(name)
        async with self._lock:
            return await self._stop_locked(item)

    async def restart(self, name: str) -> ProcessSnapshot:
        """Stop and start a process as one serialized manager operation."""
        item = self._get_item(name)
        async with self._lock:
            await self._stop_locked(item)
            item.restart_times.clear()
            return await self._start_locked(item)

    async def _start_locked(self, item: _ManagedProcess) -> ProcessSnapshot:
        """Start a process while the manager lock is held."""
        if item.process is not None and item.process.returncode is None:
            return self._snapshot(item)
        item.process = None
        if not await self._terminate_descendants(item):
            item.state = "failed"
            item.last_error = "Could not terminate previous child processes"
            return self._snapshot(item)
        item.restart_times.clear()
        await self._spawn(item, is_restart=False)
        return self._snapshot(item)

    async def _stop_locked(self, item: _ManagedProcess) -> ProcessSnapshot:
        """Stop a process while the manager lock is held."""
        process = item.process
        if process is None or process.returncode is not None:
            item.process = None
            cleaned = await self._terminate_descendants(item)
            item.expected_stop = False
            item.state = "stopped" if cleaned else "failed"
            if not cleaned:
                item.last_error = "Could not terminate previous child processes"
            return self._snapshot(item)

        await self._capture_descendants(item)
        item.expected_stop = True
        item.state = "stopped"
        try:
            process.terminate()
        except ProcessLookupError:
            pass
        except OSError as exc:
            item.state = "failed"
            item.last_error = f"Could not terminate process: {exc}"
            return self._snapshot(item)
        try:
            await asyncio.wait_for(process.wait(), timeout=self._stop_timeout)
        except TimeoutError:
            logger.warning(
                "Process %s did not stop in time; killing it", item.definition.name
            )
            try:
                process.kill()
            except ProcessLookupError:
                pass
            except OSError as exc:
                item.state = "failed"
                item.last_error = f"Could not kill process: {exc}"
                return self._snapshot(item)
            try:
                await process.wait()
            except OSError as exc:
                item.state = "failed"
                item.last_error = f"Could not wait for process termination: {exc}"
                return self._snapshot(item)
        except OSError as exc:
            item.state = "failed"
            item.last_error = f"Could not wait for process termination: {exc}"
            return self._snapshot(item)
        except asyncio.CancelledError:
            # Do not abandon a live child when shutdown is interrupted.
            try:
                process.kill()
            except ProcessLookupError:
                pass
            try:
                await asyncio.shield(process.wait())
            finally:
                cleaned = await asyncio.shield(self._terminate_descendants(item))
                item.process = None
                item.expected_stop = False
                item.state = "stopped" if cleaned else "failed"
                if not cleaned:
                    item.last_error = "Could not terminate previous child processes"
            raise
        cleaned = await self._terminate_descendants(item)
        item.process = None
        item.expected_stop = False
        if not cleaned:
            item.state = "failed"
            item.last_error = "Could not terminate previous child processes"
            return self._snapshot(item)
        await self._record_event(item.definition.name, "stopped", process.pid, None)
        return self._snapshot(item)

    async def status(self, name: str) -> ProcessSnapshot:
        """Return the latest state for one registered process."""
        item = self._get_item(name)
        async with self._lock:
            process = item.process
            if process is not None and process.returncode is not None:
                # Keep the handle until monitor_once() can clean up any tracked
                # descendants before deciding whether to restart the bot.
                if item.state == "running":
                    item.state = "stopped"
            return self._snapshot(item)

    async def status_all(self) -> list[ProcessSnapshot]:
        """Return snapshots for all managed processes in registry order."""
        return [await self.status(name) for name in self._registry]

    async def close(self) -> None:
        """Stop all managed children; one failure does not prevent other stops."""
        self._closing = True
        for name in self._registry:
            try:
                await self.stop(name)
            except Exception:
                # A database/logging failure must not prevent cleanup of later children.
                logger.exception("Could not stop managed process %s", name)

    async def monitor_once(self) -> None:
        """Inspect children and recover unexpected exits, if restart budget allows."""
        if self._closing:
            return
        try:
            # Recover commands left in "processing" after a transient database
            # failure, not only after a full Supervisor restart.
            await self._commands.recover_inflight()
            await self._process_one_command()
        except Exception:
            logger.exception("Could not read or process a supervisor command")
        for item in self._items.values():
            should_restart = False
            async with self._lock:
                process = item.process
                if process is None:
                    if item.descendants and not await self._terminate_descendants(item):
                        item.state = "failed"
                        item.last_error = "Could not terminate previous child processes"
                    continue
                if process.returncode is None:
                    await self._capture_descendants(item)
                    continue
                item.process = None
                if not await self._terminate_descendants(item):
                    item.state = "failed"
                    item.last_error = "Could not terminate previous child processes"
                    continue
                if item.expected_stop or self._closing:
                    item.state = "stopped"
                    continue

                item.last_crash_at = self._now()
                item.last_error = f"Process exited with code {process.returncode}"
                item.state = "restarting"
                await self._record_event(
                    item.definition.name, "crashed", process.pid, item.last_error
                )
                now = time.monotonic()
                while item.restart_times and now - item.restart_times[0] > self._restart_window:
                    item.restart_times.popleft()

                if len(item.restart_times) >= self._restart_limit:
                    item.state = "failed"
                    logger.error(
                        "Restart limit reached for %s; automatic recovery paused",
                        item.definition.name,
                    )
                    continue

                item.restart_times.append(now)
                should_restart = True

            # Do not hold the manager lock during backoff: Admin stop/start commands
            # must remain responsive while a crashed child waits for auto-restart.
            if should_restart and self._restart_delay:
                await asyncio.sleep(self._restart_delay)

            if should_restart:
                async with self._lock:
                    # An explicit Admin action may have stopped or restarted this bot
                    # while the monitor was waiting through the backoff period.
                    if (
                        self._closing
                        or item.state != "restarting"
                        or item.process is not None
                    ):
                        continue
                    try:
                        await self._spawn(item, is_restart=True)
                    except (OSError, RuntimeError) as exc:
                        item.state = "failed"
                        item.last_error = str(exc)
                        logger.exception(
                            "Could not restart process %s", item.definition.name
                        )

    async def run_monitor(self, interval: float = 1.0) -> None:
        """Run the monitor until cancelled or close() is called."""
        if interval <= 0:
            raise ValueError("Monitor interval must be positive")
        try:
            while not self._closing:
                await self.monitor_once()
                await asyncio.sleep(interval)
        except asyncio.CancelledError:
            raise
        finally:
            await self.close()

    async def _process_one_command(self) -> None:
        command = await self._commands.claim_next()
        if command is None:
            return

        command_id = command["id"]
        try:
            action = command["action"]
            process_name = command["process_name"]
            if action == "start":
                result = await self.start(process_name)
            elif action == "stop":
                result = await self.stop(process_name)
            elif action == "restart":
                result = await self.restart(process_name)
            else:
                raise ValueError(f"Unsupported queued action: {action}")
            if result.state == "failed":
                raise RuntimeError(
                    result.last_error or f"Process action {action!r} failed"
                )
        except Exception as exc:
            logger.exception("Supervisor command %s failed", command_id)
            await self._commands.finish(command_id, error=str(exc))
        else:
            await self._commands.finish(command_id)

    @staticmethod
    def _child_environment(
        definition: ProcessDefinition,
        configured_environment: dict[str, str] | None = None,
    ) -> dict[str, str]:
        """Pass shared settings and only the selected bot's configuration to a child."""
        bot_prefix = f"TG_SYSTEM_{definition.name.upper()}_"
        source_environment = dict(os.environ)
        if configured_environment:
            source_environment.update(configured_environment)
        environment = {
            key: value
            for key, value in source_environment.items()
            if (
                key.upper() in _CHILD_ENV_ALLOWLIST
                or key.upper().startswith(_CHILD_ENV_ALLOW_PREFIXES)
                or key in {
                    "TG_SYSTEM_DATABASE_PATH",
                    "TG_SYSTEM_SQLITE_BUSY_TIMEOUT_MS",
                    "TG_SYSTEM_LOG_LEVEL",
                    "TG_SYSTEM_TELEGRAM_PROXY",
                }
                or key.startswith(bot_prefix)
            )
        }
        environment["TG_SYSTEM_DISABLE_DOTENV"] = "1"
        # Include process creation time so children can detect PID reuse safely.
        parent = psutil.Process()
        environment["TG_SYSTEM_SUPERVISOR_PID"] = str(parent.pid)
        environment["TG_SYSTEM_SUPERVISOR_CREATE_TIME"] = repr(parent.create_time())
        return environment

    async def _capture_descendants(self, item: _ManagedProcess) -> None:
        """Persist descendant identities while their bot parent is alive."""
        process = item.process
        if process is None or process.returncode is not None:
            return
        try:
            children = psutil.Process(process.pid).children(recursive=True)
        except psutil.NoSuchProcess:
            return
        except psutil.Error:
            logger.exception(
                "Could not inspect descendant tree for %s",
                item.definition.name,
            )
            return

        for child in children:
            try:
                create_time = child.create_time()
            except psutil.NoSuchProcess:
                continue
            except psutil.Error:
                logger.exception(
                    "Could not record descendant PID %s for %s",
                    child.pid,
                    item.definition.name,
                )
                continue

            item.descendants[child.pid] = create_time
            previous_persisted = item.persisted_descendants.get(child.pid)
            if previous_persisted is not None and math.isclose(
                previous_persisted, create_time, rel_tol=0.0, abs_tol=0.01
            ):
                continue
            try:
                await self._database.execute(
                    """INSERT INTO supervisor_child_processes
                       (process_name, pid, create_time, updated_at)
                       VALUES (?, ?, ?, ?)
                       ON CONFLICT(process_name, pid) DO UPDATE SET
                           create_time = excluded.create_time,
                           updated_at = excluded.updated_at""",
                    (
                        item.definition.name,
                        child.pid,
                        create_time,
                        self._now(),
                    ),
                )
            except Exception:
                # The in-memory identity is still available for graceful cleanup.
                # If persistence is unavailable, the bot's parent guard remains a
                # second cleanup path when Supervisor exits unexpectedly.
                logger.exception(
                    "Could not persist descendant identity PID %s for %s",
                    child.pid,
                    item.definition.name,
                )
            else:
                item.persisted_descendants[child.pid] = create_time

    async def _terminate_descendants(self, item: _ManagedProcess) -> bool:
        try:
            rows = await self._database.fetch_all(
                """SELECT pid, create_time FROM supervisor_child_processes
                   WHERE process_name = ?""",
                (item.definition.name,),
            )
        except Exception:
            logger.exception(
                "Could not load persisted subprocess identities for %s",
                item.definition.name,
            )
            return False

        descendants = {
            int(row["pid"]): float(row["create_time"]) for row in rows
        }
        descendants.update(item.descendants)
        if not descendants:
            return True
        try:
            cleaned = await asyncio.to_thread(
                _terminate_tracked_descendants, descendants
            )
        except Exception:
            logger.exception(
                "Could not clean tracked subprocesses for %s",
                item.definition.name,
            )
            return False
        if not cleaned:
            return False

        item.descendants = {}
        item.persisted_descendants = {}
        try:
            await self._database.execute(
                "DELETE FROM supervisor_child_processes WHERE process_name = ?",
                (item.definition.name,),
            )
        except Exception:
            # All recorded identities have already been checked and terminated.
            # Stale rows are safe: creation-time checks prevent PID-reuse kills.
            logger.exception(
                "Could not clear recovered subprocess records for %s",
                item.definition.name,
            )
        return True

    async def _spawn(self, item: _ManagedProcess, *, is_restart: bool) -> None:
        process = item.process
        if process is not None and process.returncode is None:
            return

        if item.descendants:
            raise RuntimeError("Cannot spawn while tracked subprocesses remain")
        definition = item.definition
        argv = [sys.executable, "-m", definition.module, *definition.args]
        child = await asyncio.create_subprocess_exec(
            *argv,
            cwd=os.fspath(self._project_root),
            env=self._child_environment(definition, self._settings_environment),
            stdin=asyncio.subprocess.DEVNULL,
            # Inherit the supervisor's streams so container logs include child logs.
        )
        item.process = child
        item.state = "running"
        item.started_at = self._now()
        item.last_error = None
        item.expected_stop = False
        await self._record_event(
            definition.name,
            "restarted" if is_restart else "started",
            child.pid,
            None,
        )
        logger.info("Started %s (pid=%s)", definition.name, child.pid)

    async def _record_event(
        self,
        name: str,
        event_type: str,
        pid: int | None,
        details: str | None,
    ) -> None:
        try:
            await self._database.execute(
                """INSERT INTO process_events
                   (process_name, event_type, pid, occurred_at, details)
                   VALUES (?, ?, ?, ?, ?)""",
                (name, event_type, pid, self._now(), details),
            )
        except Exception:
            # Event history is diagnostic; a database logging failure must not
            # undo a process action or terminate the monitoring loop.
            logger.exception(
                "Could not persist process event %s for %s", event_type, name
            )

    def _get_item(self, name: str) -> _ManagedProcess:
        try:
            return self._items[name]
        except KeyError as exc:
            raise ValueError(f"Unknown managed process: {name}") from exc

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat()

    @staticmethod
    def _snapshot(item: _ManagedProcess) -> ProcessSnapshot:
        process = item.process
        return ProcessSnapshot(
            name=item.definition.name,
            state=item.state,
            pid=process.pid if process is not None and process.returncode is None else None,
            started_at=item.started_at,
            last_crash_at=item.last_crash_at,
            restart_count=len(item.restart_times),
            last_error=item.last_error,
        )
