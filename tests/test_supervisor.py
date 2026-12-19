"""Tests for process registry and supervisor safety contracts."""

import asyncio
import errno
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from tg_system.core.config import Settings
from tg_system.supervisor import __main__ as supervisor_main
from tg_system.supervisor.lock import (
    SupervisorAlreadyRunningError,
    SupervisorInstanceLock,
)
from tg_system.supervisor.manager import ProcessManager, _terminate_tracked_descendants
from tg_system.supervisor.registry import ProcessDefinition, default_registry


def test_default_registry_contains_all_supported_bots() -> None:
    registry = default_registry()

    assert set(registry) == {"companion", "anonymous", "captcha", "blackjack"}
    assert registry["companion"].module == "tg_system.ai_companion"
    assert all(definition.module.startswith("tg_system.") for definition in registry.values())


def test_registry_rejects_mismatched_names(database) -> None:
    with pytest.raises(ValueError, match="Registry keys"):
        ProcessManager(
            database,
            {"wrong": ProcessDefinition("captcha", "tg_system.captcha_bot")},
        )


def test_registry_rejects_invalid_timing(database) -> None:
    with pytest.raises(ValueError, match="timing"):
        ProcessManager(
            database,
            default_registry(),
            stop_timeout=0,
        )


def test_child_environment_exposes_only_selected_bot_settings(database, monkeypatch):
    values = {
        "TG_SYSTEM_DATABASE_PATH": "/data/db.sqlite3",
        "TG_SYSTEM_SQLITE_BUSY_TIMEOUT_MS": "5000",
        "TG_SYSTEM_LOG_LEVEL": "INFO",
        "TG_SYSTEM_TELEGRAM_PROXY": "http://127.0.0.1:10809",
        "TG_SYSTEM_COMPANION_BOT_TOKEN": "companion-secret",
        "TG_SYSTEM_COMPANION_API_KEY": "model-secret",
        "TG_SYSTEM_ANONYMOUS_BOT_TOKEN": "anonymous-secret",
        "TG_SYSTEM_CAPTCHA_BOT_TOKEN": "captcha-secret",
        "TG_SYSTEM_BLACKJACK_BOT_TOKEN": "blackjack-secret",
        "TG_SYSTEM_ADMIN_BOT_TOKEN": "admin-secret",
        "TG_SYSTEM_OWNER_TELEGRAM_ID": "12345",
        "TG_SYSTEM_SUPERVISOR_STOP_TIMEOUT_SECONDS": "10",
        "OPENAI_API_KEY": "unrelated-secret",
        "AWS_SECRET_ACCESS_KEY": "cloud-secret",
        "PATH": os.environ.get("PATH", ""),
        "PYTHONUNBUFFERED": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "CUDA_VISIBLE_DEVICES": "0",
        "NVIDIA_VISIBLE_DEVICES": "all",
        "HTTP_PROXY": "http://proxy.example:8080",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)

    environment = ProcessManager._child_environment(default_registry()["companion"])

    assert environment["TG_SYSTEM_DATABASE_PATH"] == "/data/db.sqlite3"
    assert environment["TG_SYSTEM_TELEGRAM_PROXY"] == "http://127.0.0.1:10809"
    assert environment["TG_SYSTEM_COMPANION_BOT_TOKEN"] == "companion-secret"
    assert environment["TG_SYSTEM_COMPANION_API_KEY"] == "model-secret"
    assert environment["TG_SYSTEM_DISABLE_DOTENV"] == "1"
    assert int(environment["TG_SYSTEM_SUPERVISOR_PID"]) > 0
    assert float(environment["TG_SYSTEM_SUPERVISOR_CREATE_TIME"]) > 0
    assert "TG_SYSTEM_ANONYMOUS_BOT_TOKEN" not in environment
    assert "TG_SYSTEM_CAPTCHA_BOT_TOKEN" not in environment
    assert "TG_SYSTEM_BLACKJACK_BOT_TOKEN" not in environment
    assert "TG_SYSTEM_ADMIN_BOT_TOKEN" not in environment
    assert "TG_SYSTEM_OWNER_TELEGRAM_ID" not in environment
    assert "TG_SYSTEM_SUPERVISOR_STOP_TIMEOUT_SECONDS" not in environment
    assert "OPENAI_API_KEY" not in environment
    assert "AWS_SECRET_ACCESS_KEY" not in environment
    assert environment["PATH"] == values["PATH"]
    assert environment["PYTHONUNBUFFERED"] == "1"
    assert environment["PYTHONDONTWRITEBYTECODE"] == "1"
    assert environment["CUDA_VISIBLE_DEVICES"] == "0"
    assert environment["NVIDIA_VISIBLE_DEVICES"] == "all"
    assert environment["HTTP_PROXY"] == "http://proxy.example:8080"


@pytest.mark.asyncio
async def test_unknown_process_is_rejected(database) -> None:
    manager = ProcessManager(database, default_registry(), project_root=Path.cwd())

    with pytest.raises(ValueError, match="Unknown managed process"):
        await manager.start("not-registered")

    await manager.close()


@pytest.mark.asyncio
async def test_close_stops_all_children_when_event_logging_fails(database, monkeypatch):
    async def fail_execute(*args, **kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(database, "execute", fail_execute)
    manager = ProcessManager(database, default_registry(), project_root=Path.cwd())
    monkeypatch.setattr(manager, "_capture_descendants", lambda _item: asyncio.sleep(0))

    class FakeProcess:
        def __init__(self, pid):
            self.pid = pid
            self.returncode = None
            self.terminated = False

        def terminate(self):
            self.terminated = True
            self.returncode = 0

        async def wait(self):
            return self.returncode

    processes = []
    for index, item in enumerate(manager._items.values(), start=1):
        process = FakeProcess(index)
        item.process = process
        item.state = "running"
        processes.append(process)

    await asyncio.wait_for(manager.close(), timeout=1)

    assert all(process.terminated for process in processes)
    assert all(item.process is None for item in manager._items.values())



@pytest.mark.asyncio
async def test_start_survives_process_event_logging_failure(database, monkeypatch):
    async def fail_execute(*args, **kwargs):
        raise RuntimeError("database unavailable")

    class FakeProcess:
        pid = 4321
        returncode = None

        def terminate(self):
            self.returncode = 0

        async def wait(self):
            return self.returncode

    process = FakeProcess()

    async def fake_create_subprocess_exec(*args, **kwargs):
        return process

    monkeypatch.setattr(database, "execute", fail_execute)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)
    manager = ProcessManager(database, default_registry(), project_root=Path.cwd())
    monkeypatch.setattr(manager, "_capture_descendants", lambda _item: asyncio.sleep(0))

    started = await manager.start("captcha")
    assert started.state == "running"
    assert started.pid == 4321

    stopped = await manager.stop("captcha")
    assert stopped.state == "stopped"


@pytest.mark.asyncio
async def test_monitor_restarts_child_when_crash_event_cannot_be_saved(
    database, monkeypatch
):
    async def fail_execute(*args, **kwargs):
        raise RuntimeError("database unavailable")

    class ExitedProcess:
        pid = 1234
        returncode = 1

    manager = ProcessManager(
        database, default_registry(), project_root=Path.cwd(), restart_delay=0
    )
    manager._items["captcha"].process = ExitedProcess()
    manager._items["captcha"].state = "running"
    spawned = False

    async def fake_spawn(item, *, is_restart):
        nonlocal spawned
        spawned = is_restart
        item.state = "running"
        item.process = None

    monkeypatch.setattr(database, "execute", fail_execute)
    monkeypatch.setattr(manager, "_spawn", fake_spawn)

    await manager.monitor_once()

    assert spawned
    assert manager._items["captcha"].state == "running"


@pytest.mark.asyncio
async def test_admin_stop_is_not_blocked_by_restart_backoff(database, monkeypatch):
    manager = ProcessManager(
        database,
        default_registry(),
        project_root=Path.cwd(),
        restart_delay=0.3,
    )

    class ExitedProcess:
        pid = 1234
        returncode = 1

    manager._items["companion"].process = ExitedProcess()
    manager._items["companion"].state = "running"
    spawned = False

    async def fake_spawn(item, *, is_restart):
        nonlocal spawned
        spawned = True

    monkeypatch.setattr(manager, "_spawn", fake_spawn)
    monitor = asyncio.create_task(manager.monitor_once())

    for _ in range(100):
        if manager._items["companion"].state == "restarting":
            break
        await asyncio.sleep(0.001)
    else:
        pytest.fail("Supervisor did not enter restart backoff")

    await asyncio.wait_for(manager.stop("companion"), timeout=0.1)
    await asyncio.wait_for(monitor, timeout=1)

    assert manager._items["companion"].state == "stopped"
    assert not spawned
    await manager.close()



def test_supervisor_instance_lock_rejects_second_owner_and_releases(tmp_path):
    database_path = tmp_path / "data.sqlite3"
    first = SupervisorInstanceLock(database_path)
    second = SupervisorInstanceLock(database_path)

    first.acquire()
    try:
        with pytest.raises(SupervisorAlreadyRunningError, match="already owns"):
            second.acquire()
    finally:
        first.release()

    second.acquire()
    second.release()



@pytest.mark.asyncio
async def test_stop_requested_during_restart_runs_after_restart(database, monkeypatch):
    manager = ProcessManager(
        database, default_registry(), project_root=Path.cwd(), stop_timeout=1
    )
    monkeypatch.setattr(manager, "_capture_descendants", lambda _item: asyncio.sleep(0))
    wait_entered = asyncio.Event()
    release_wait = asyncio.Event()

    class BlockingProcess:
        pid = 1001
        returncode = None

        def terminate(self):
            pass

        async def wait(self):
            wait_entered.set()
            await release_wait.wait()
            self.returncode = 0
            return 0

        def kill(self):
            self.returncode = -9

    class ReplacementProcess:
        pid = 1002
        returncode = None
        terminated = False

        def terminate(self):
            self.terminated = True
            self.returncode = 0

        async def wait(self):
            return self.returncode

    original = BlockingProcess()
    replacement = ReplacementProcess()
    item = manager._items["captcha"]
    item.process = original
    item.state = "running"

    async def fake_spawn(target, *, is_restart):
        target.process = replacement
        target.state = "running"

    monkeypatch.setattr(manager, "_spawn", fake_spawn)

    restarting = asyncio.create_task(manager.restart("captcha"))
    await asyncio.wait_for(wait_entered.wait(), timeout=1)
    stopping = asyncio.create_task(manager.stop("captcha"))
    await asyncio.sleep(0)
    release_wait.set()

    await asyncio.wait_for(restarting, timeout=1)
    result = await asyncio.wait_for(stopping, timeout=1)

    assert replacement.terminated
    assert result.state == "stopped"
    assert item.process is None
    await manager.close()



@pytest.mark.asyncio
async def test_cancelled_stop_kills_child_and_clears_manager_state(database, monkeypatch):
    manager = ProcessManager(
        database, default_registry(), project_root=Path.cwd(), stop_timeout=10
    )
    monkeypatch.setattr(manager, "_capture_descendants", lambda _item: asyncio.sleep(0))
    entered_wait = asyncio.Event()
    never_finish = asyncio.Event()

    class FakeProcess:
        pid = 9876
        returncode = None
        killed = False

        def terminate(self):
            pass

        def kill(self):
            self.killed = True
            self.returncode = -9

        async def wait(self):
            if self.returncode is not None:
                return self.returncode
            entered_wait.set()
            await never_finish.wait()
            return self.returncode

    process = FakeProcess()
    item = manager._items["captcha"]
    item.process = process
    item.state = "running"

    stopping = asyncio.create_task(manager.stop("captcha"))
    await asyncio.wait_for(entered_wait.wait(), timeout=1)
    stopping.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(stopping, timeout=1)

    assert process.killed
    assert item.process is None
    assert item.expected_stop is False
    assert item.state == "stopped"
    await manager.close()



def test_tracked_descendant_cleanup_checks_process_creation_time(monkeypatch) -> None:
    class FakeProcess:
        def __init__(self, pid: int, created: float) -> None:
            self.pid = pid
            self.created = created
            self.terminated = False
            self.killed = False

        def create_time(self) -> float:
            return self.created

        def terminate(self) -> None:
            self.terminated = True

        def kill(self) -> None:
            self.killed = True

    matching = FakeProcess(111, 100.0)
    reused_pid = FakeProcess(222, 200.0)
    processes = {111: matching, 222: reused_pid}
    wait_calls = 0

    monkeypatch.setattr(
        "tg_system.supervisor.manager.psutil.Process",
        lambda pid: processes[pid],
    )

    def wait_procs(active, timeout):
        nonlocal wait_calls
        wait_calls += 1
        if wait_calls == 1:
            return [], active
        return active, []

    monkeypatch.setattr(
        "tg_system.supervisor.manager.psutil.wait_procs", wait_procs
    )

    _terminate_tracked_descendants({111: 100.0, 222: 50.0})

    assert matching.terminated
    assert matching.killed
    assert not reused_pid.terminated
    assert not reused_pid.killed


@pytest.mark.asyncio
async def test_capture_descendants_records_pid_and_creation_time(database, monkeypatch):
    manager = ProcessManager(database, default_registry(), project_root=Path.cwd())
    child = type("Child", (), {"pid": 555, "create_time": lambda self: 123.5})()
    parent = type("Parent", (), {"children": lambda self, recursive: [child]})()

    class RunningProcess:
        pid = 444
        returncode = None

    manager._items["companion"].process = RunningProcess()
    monkeypatch.setattr(
        "tg_system.supervisor.manager.psutil.Process", lambda _pid: parent
    )

    await manager._capture_descendants(manager._items["companion"])

    assert manager._items["companion"].descendants == {555: 123.5}
    row = await database.fetch_one(
        """SELECT pid, create_time FROM supervisor_child_processes
           WHERE process_name = 'companion' AND pid = 555"""
    )
    assert row is not None
    assert row["create_time"] == 123.5
    assert manager._items["companion"].persisted_descendants == {555: 123.5}


@pytest.mark.asyncio
async def test_capture_descendants_retries_persistence_after_database_failure(
    database, monkeypatch
):
    manager = ProcessManager(database, default_registry(), project_root=Path.cwd())
    child = type("Child", (), {"pid": 557, "create_time": lambda self: 123.75})()
    parent = type("Parent", (), {"children": lambda self, recursive: [child]})()

    class RunningProcess:
        pid = 445
        returncode = None

    manager._items["companion"].process = RunningProcess()
    monkeypatch.setattr(
        "tg_system.supervisor.manager.psutil.Process", lambda _pid: parent
    )
    original_execute = database.execute
    calls = 0

    async def flaky_execute(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("temporary database failure")
        return await original_execute(*args, **kwargs)

    monkeypatch.setattr(database, "execute", flaky_execute)

    await manager._capture_descendants(manager._items["companion"])
    assert manager._items["companion"].descendants == {557: 123.75}
    assert manager._items["companion"].persisted_descendants == {}

    await manager._capture_descendants(manager._items["companion"])

    row = await database.fetch_one(
        """SELECT create_time FROM supervisor_child_processes
           WHERE process_name = 'companion' AND pid = 557"""
    )
    assert row is not None
    assert row["create_time"] == 123.75
    assert manager._items["companion"].persisted_descendants == {557: 123.75}


@pytest.mark.asyncio
async def test_recover_orphans_terminates_persisted_processes_before_startup(
    database, monkeypatch
):
    manager = ProcessManager(database, default_registry(), project_root=Path.cwd())
    await database.execute(
        """INSERT INTO supervisor_child_processes
           (process_name, pid, create_time, updated_at)
           VALUES (?, ?, ?, ?)""",
        ("companion", 555, 123.5, "2026-12-07T12:00:00+00:00"),
    )
    observed = {}

    def terminate(descendants):
        observed.update(descendants)
        return True

    monkeypatch.setattr(
        "tg_system.supervisor.manager._terminate_tracked_descendants", terminate
    )

    await manager.recover_orphans()

    assert observed == {555: 123.5}
    rows = await database.fetch_all("SELECT * FROM supervisor_child_processes")
    assert rows == []


@pytest.mark.asyncio
async def test_recover_orphans_fails_closed_when_process_cleanup_is_unverified(
    database, monkeypatch
):
    manager = ProcessManager(database, default_registry(), project_root=Path.cwd())
    await database.execute(
        """INSERT INTO supervisor_child_processes
           (process_name, pid, create_time, updated_at)
           VALUES (?, ?, ?, ?)""",
        ("companion", 556, 124.5, "2026-12-07T12:00:00+00:00"),
    )
    monkeypatch.setattr(
        "tg_system.supervisor.manager._terminate_tracked_descendants",
        lambda _descendants: False,
    )

    with pytest.raises(RuntimeError, match="Could not safely recover"):
        await manager.recover_orphans()

    row = await database.fetch_one(
        """SELECT pid FROM supervisor_child_processes
           WHERE process_name = 'companion'"""
    )
    assert row is not None
    assert row["pid"] == 556


@pytest.mark.asyncio
async def test_manual_start_cleans_tracked_descendants_before_spawning(
    database, monkeypatch
):
    manager = ProcessManager(database, default_registry(), project_root=Path.cwd())
    item = manager._items["captcha"]

    class ExitedProcess:
        pid = 100
        returncode = 1

    class RunningProcess:
        pid = 200
        returncode = None

    item.process = ExitedProcess()
    item.descendants = {300: 12.5}
    calls = []

    async def cleanup(target):
        calls.append(dict(target.descendants))
        target.descendants.clear()
        return True

    async def spawn(target, *, is_restart):
        assert not is_restart
        target.process = RunningProcess()
        target.state = "running"

    monkeypatch.setattr(manager, "_terminate_descendants", cleanup)
    monkeypatch.setattr(manager, "_spawn", spawn)

    result = await manager.start("captcha")

    assert calls == [{300: 12.5}]
    assert item.descendants == {}
    assert result.pid == 200


@pytest.mark.asyncio
async def test_status_keeps_exited_process_handle_for_monitor_cleanup(database):
    manager = ProcessManager(database, default_registry(), project_root=Path.cwd())

    class ExitedProcess:
        pid = 100
        returncode = 1

    process = ExitedProcess()
    item = manager._items["captcha"]
    item.process = process
    item.state = "running"

    snapshot = await manager.status("captcha")

    assert snapshot.state == "stopped"
    assert snapshot.pid is None
    assert item.process is process
    await manager.close()



@pytest.mark.asyncio
async def test_monitor_cleans_descendants_before_handling_crashed_bot(database, monkeypatch):
    manager = ProcessManager(database, default_registry(), project_root=Path.cwd())
    manager._restart_limit = 0

    class ExitedProcess:
        pid = 8080
        returncode = 1

    item = manager._items["captcha"]
    item.process = ExitedProcess()
    item.state = "running"
    item.descendants = {9090: 123.0}
    cleaned = []

    async def cleanup(target):
        cleaned.append(dict(target.descendants))
        target.descendants.clear()
        return True

    monkeypatch.setattr(manager, "_terminate_descendants", cleanup)

    await manager.monitor_once()

    assert cleaned == [{9090: 123.0}]
    assert item.descendants == {}
    assert item.state == "failed"
    assert item.process is None



@pytest.mark.asyncio
async def test_monitor_does_not_restart_when_descendant_cleanup_fails(
    database, monkeypatch
):
    manager = ProcessManager(database, default_registry(), project_root=Path.cwd())
    item = manager._items["captcha"]

    class ExitedProcess:
        pid = 8181
        returncode = 1

    item.process = ExitedProcess()
    item.state = "running"
    item.descendants = {9191: 456.0}
    spawned = False

    async def cleanup(_target):
        return False

    async def spawn(_target, *, is_restart):
        nonlocal spawned
        spawned = is_restart

    monkeypatch.setattr(manager, "_terminate_descendants", cleanup)
    monkeypatch.setattr(manager, "_spawn", spawn)

    await manager.monitor_once()

    assert not spawned
    assert item.state == "failed"
    assert item.descendants == {9191: 456.0}



def test_tracked_descendant_cleanup_terminates_real_child_process() -> None:
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        created_at = psutil.Process(child.pid).create_time()
        assert _terminate_tracked_descendants({child.pid: created_at})
        assert child.wait(timeout=5) is not None
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)



def test_duplicate_supervisor_start_is_reported_without_traceback(caplog, monkeypatch):
    async def fail_start():
        raise SupervisorAlreadyRunningError("another supervisor owns the database")

    monkeypatch.setattr(supervisor_main, "_run", fail_start)

    supervisor_main.main()

    assert "another supervisor owns the database" in caplog.text



@pytest.mark.skipif(os.name == "nt", reason="POSIX flock error injection")
def test_supervisor_lock_does_not_mask_operating_system_errors(
    tmp_path, monkeypatch
):
    import fcntl

    lock = SupervisorInstanceLock(tmp_path / "database.sqlite3")

    def fail_with_io_error(*_args):
        raise OSError(errno.EIO, "simulated filesystem error")

    monkeypatch.setattr(fcntl, "flock", fail_with_io_error)

    with pytest.raises(OSError) as error:
        lock.acquire()

    assert error.value.errno == errno.EIO
    assert lock._file is None



@pytest.mark.asyncio
async def test_failed_process_action_marks_queued_command_failed(database, monkeypatch):
    manager = ProcessManager(database, default_registry(), project_root=Path.cwd())
    item = manager._items["captcha"]
    item.descendants = {12345: 100.0}

    async def cleanup(_target):
        return False

    monkeypatch.setattr(manager, "_terminate_descendants", cleanup)
    command_id = await manager._commands.enqueue("captcha", "start")

    await manager._process_one_command()

    row = await database.fetch_one(
        "SELECT status, error FROM supervisor_commands WHERE id = ?",
        (command_id,),
    )
    assert row["status"] == "failed"
    assert "Could not terminate previous child processes" in row["error"]
    await manager.close()



@pytest.mark.asyncio
async def test_processing_command_is_retried_after_finish_write_failure(
    database, monkeypatch
):
    manager = ProcessManager(database, default_registry(), project_root=Path.cwd())
    command_id = await manager._commands.enqueue("captcha", "start")
    action_calls = 0
    finish_calls = 0
    original_finish = manager._commands.finish

    async def fake_start(_process_name):
        nonlocal action_calls
        action_calls += 1
        return SimpleNamespace(state="running", last_error=None)

    async def flaky_finish(target_id, *, error=None):
        nonlocal finish_calls
        finish_calls += 1
        if finish_calls == 1:
            raise RuntimeError("temporary database write failure")
        await original_finish(target_id, error=error)

    monkeypatch.setattr(manager, "start", fake_start)
    monkeypatch.setattr(manager._commands, "finish", flaky_finish)

    await manager.monitor_once()
    first = await database.fetch_one(
        "SELECT status FROM supervisor_commands WHERE id = ?", (command_id,)
    )
    assert first["status"] == "processing"

    await manager.monitor_once()
    second = await database.fetch_one(
        "SELECT status, error FROM supervisor_commands WHERE id = ?", (command_id,)
    )

    assert second["status"] == "done"
    assert second["error"] is None
    assert action_calls == 2
    await manager.close()



@pytest.mark.asyncio
async def test_stop_reports_terminate_permission_error_and_keeps_process(
    database, monkeypatch
):
    manager = ProcessManager(database, default_registry(), project_root=Path.cwd())

    class Process:
        pid = 123456
        returncode = None

        def terminate(self):
            if self.returncode is None and not getattr(self, "allow_terminate", False):
                raise PermissionError("termination denied")

        async def wait(self):
            self.returncode = 0
            return 0

    process = Process()

    async def spawn(*_args, **_kwargs):
        return process

    async def cleanup(_item):
        return True

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(manager, "_terminate_descendants", cleanup)

    assert (await manager.start("captcha")).state == "running"
    failed = await manager.stop("captcha")

    assert failed.state == "failed"
    assert failed.pid == process.pid
    assert "termination denied" in failed.last_error
    assert manager._items["captcha"].process is process
    assert manager._items["captcha"].expected_stop

    process.allow_terminate = True
    stopped = await manager.stop("captcha")
    assert stopped.state == "stopped"
    assert stopped.pid is None
    assert manager._items["captcha"].process is None
    await manager.close()


def test_child_environment_includes_selected_settings_loaded_from_dotenv(
    database, monkeypatch
):
    for key in (
        "TG_SYSTEM_DATABASE_PATH",
        "TG_SYSTEM_SQLITE_BUSY_TIMEOUT_MS",
        "TG_SYSTEM_LOG_LEVEL",
        "TG_SYSTEM_TELEGRAM_PROXY",
        "TG_SYSTEM_ANONYMOUS_BOT_TOKEN",
        "TG_SYSTEM_COMPANION_BOT_TOKEN",
        "TG_SYSTEM_COMPANION_API_KEY",
        "TG_SYSTEM_ADMIN_BOT_TOKEN",
    ):
        monkeypatch.delenv(key, raising=False)

    settings = Settings(
        _env_file=None,
        database_path=Path("/dotenv/data.sqlite3"),
        sqlite_busy_timeout_ms=7000,
        log_level="DEBUG",
        telegram_proxy="http://127.0.0.1:10809",
        anonymous_bot_token="anonymous-from-dotenv",
        companion_bot_token="companion-from-dotenv",
        companion_api_key="companion-model-key",
        admin_bot_token="admin-secret-not-for-workers",
    )
    manager = ProcessManager(database, default_registry(), settings=settings)

    anonymous = manager._child_environment(
        default_registry()["anonymous"], manager._settings_environment
    )
    companion = manager._child_environment(
        default_registry()["companion"], manager._settings_environment
    )

    assert Path(anonymous["TG_SYSTEM_DATABASE_PATH"]) == Path("/dotenv/data.sqlite3")
    assert anonymous["TG_SYSTEM_SQLITE_BUSY_TIMEOUT_MS"] == "7000"
    assert anonymous["TG_SYSTEM_LOG_LEVEL"] == "DEBUG"
    assert anonymous["TG_SYSTEM_TELEGRAM_PROXY"] == "http://127.0.0.1:10809"
    assert anonymous["TG_SYSTEM_ANONYMOUS_BOT_TOKEN"] == "anonymous-from-dotenv"
    assert "TG_SYSTEM_COMPANION_BOT_TOKEN" not in anonymous
    assert "TG_SYSTEM_COMPANION_API_KEY" not in anonymous
    assert "TG_SYSTEM_ADMIN_BOT_TOKEN" not in anonymous
    assert companion["TG_SYSTEM_COMPANION_BOT_TOKEN"] == "companion-from-dotenv"
    assert companion["TG_SYSTEM_COMPANION_API_KEY"] == "companion-model-key"
    assert "TG_SYSTEM_ANONYMOUS_BOT_TOKEN" not in companion
    assert "TG_SYSTEM_ADMIN_BOT_TOKEN" not in companion
    assert anonymous["TG_SYSTEM_DISABLE_DOTENV"] == "1"
