"""Tests for the offline SQLite restore workflow."""

import os
import sqlite3
import stat

import pytest

from tg_system.core.bot_lock import BotInstanceLock
from tg_system.core.database import _MIGRATIONS
from tg_system.core.restore_backup import restore_database
from tg_system.supervisor.lock import SupervisorInstanceLock


def _create_valid_database(path, *, user_id: int) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute(
            """CREATE TABLE schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL
            )"""
        )
        for version, statements in _MIGRATIONS:
            for statement in statements:
                connection.execute(statement)
            connection.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (version, "2026-01-01T00:00:00Z"),
            )
        connection.execute(
            """INSERT INTO users (telegram_id, created_at, updated_at)
               VALUES (?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')""",
            (user_id,),
        )
        connection.commit()
    finally:
        connection.close()


def test_restore_replaces_database_and_keeps_safety_copy(tmp_path) -> None:
    backup = tmp_path / "backup.sqlite3"
    database = tmp_path / "live.sqlite3"
    _create_valid_database(backup, user_id=111)
    _create_valid_database(database, user_id=222)

    safety_copy = restore_database(backup, database)

    assert safety_copy is not None
    if os.name != "nt":
        assert stat.S_IMODE(safety_copy.stat().st_mode) == 0o600
    with sqlite3.connect(database) as restored:
        assert restored.execute("SELECT telegram_id FROM users").fetchone()[0] == 111
        assert restored.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    with sqlite3.connect(safety_copy) as previous:
        assert previous.execute("SELECT telegram_id FROM users").fetchone()[0] == 222


def test_restore_rejects_corrupt_or_unrelated_backup(tmp_path) -> None:
    backup = tmp_path / "invalid.sqlite3"
    database = tmp_path / "live.sqlite3"
    with sqlite3.connect(backup) as connection:
        connection.execute("CREATE TABLE unrelated (value TEXT)")

    with pytest.raises(RuntimeError, match="integrity_check|schema_migrations"):
        restore_database(backup, database)

    assert not database.exists()


def test_restore_rejects_unsupported_schema_version(tmp_path) -> None:
    backup = tmp_path / "future.sqlite3"
    database = tmp_path / "live.sqlite3"
    _create_valid_database(backup, user_id=111)
    with sqlite3.connect(backup) as connection:
        connection.execute("UPDATE schema_migrations SET version = 999 WHERE version = 7")

    with pytest.raises(RuntimeError, match="schema version"):
        restore_database(backup, database)

    assert not database.exists()


def test_restore_rejects_same_source_and_destination(tmp_path) -> None:
    database = tmp_path / "live.sqlite3"
    _create_valid_database(database, user_id=111)

    with pytest.raises(ValueError, match="different files"):
        restore_database(database, database)



def test_restore_rejects_incomplete_schema_even_when_version_claims_latest(tmp_path) -> None:
    backup = tmp_path / "incomplete.sqlite3"
    database = tmp_path / "live.sqlite3"
    with sqlite3.connect(backup) as connection:
        connection.execute(
            "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        connection.executemany(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
            [(version, "2026-01-01T00:00:00Z") for version in range(1, 10)],
        )
        connection.execute("CREATE TABLE users (telegram_id INTEGER PRIMARY KEY)")
        connection.execute("INSERT INTO users (telegram_id) VALUES (111)")

    _create_valid_database(database, user_id=222)

    with pytest.raises(RuntimeError, match="schema differs"):
        restore_database(backup, database)

    with sqlite3.connect(database) as current:
        assert current.execute("SELECT telegram_id FROM users").fetchone()[0] == 222


def test_restore_rejects_unexpected_trigger_and_preserves_live_database(tmp_path) -> None:
    backup = tmp_path / "backup-with-trigger.sqlite3"
    database = tmp_path / "live.sqlite3"
    _create_valid_database(backup, user_id=111)
    with sqlite3.connect(backup) as connection:
        connection.execute(
            """CREATE TRIGGER unexpected_users_trigger
               AFTER INSERT ON users BEGIN
                   UPDATE users SET updated_at = 'tampered' WHERE telegram_id = NEW.telegram_id;
               END"""
        )
    _create_valid_database(database, user_id=222)

    with pytest.raises(RuntimeError, match="unexpected objects"):
        restore_database(backup, database)

    with sqlite3.connect(database) as current:
        assert current.execute("SELECT telegram_id FROM users").fetchone()[0] == 222


def test_restore_refuses_while_a_supported_bot_holds_its_lock(tmp_path) -> None:
    backup = tmp_path / "backup.sqlite3"
    database = tmp_path / "live.sqlite3"
    _create_valid_database(backup, user_id=111)
    _create_valid_database(database, user_id=222)
    lock = BotInstanceLock(database, "anonymous")
    assert lock.try_acquire()
    try:
        with pytest.raises(RuntimeError, match="bot 'anonymous' is running"):
            restore_database(backup, database)
    finally:
        lock.release()

    with sqlite3.connect(database) as current:
        assert current.execute("SELECT telegram_id FROM users").fetchone()[0] == 222


def test_restore_refuses_while_supervisor_holds_its_lock(tmp_path) -> None:
    backup = tmp_path / "backup.sqlite3"
    database = tmp_path / "live.sqlite3"
    _create_valid_database(backup, user_id=111)
    _create_valid_database(database, user_id=222)
    lock = SupervisorInstanceLock(database)
    lock.acquire()
    try:
        with pytest.raises(RuntimeError, match="Supervisor is running"):
            restore_database(backup, database)
    finally:
        lock.release()

    with sqlite3.connect(database) as current:
        assert current.execute("SELECT telegram_id FROM users").fetchone()[0] == 222



def test_restore_rejects_backup_with_foreign_key_violations(tmp_path) -> None:
    backup = tmp_path / "orphaned-records.sqlite3"
    database = tmp_path / "live.sqlite3"
    _create_valid_database(backup, user_id=111)
    with sqlite3.connect(backup) as connection:
        connection.execute(
            """INSERT INTO whitelist_entries
               (telegram_id, bot_name, created_at)
               VALUES (999999, 'captcha', '2026-01-02T00:00:00Z')"""
        )

    _create_valid_database(database, user_id=222)

    with pytest.raises(RuntimeError, match="foreign_key_check"):
        restore_database(backup, database)

    with sqlite3.connect(database) as current:
        assert current.execute("SELECT telegram_id FROM users").fetchone()[0] == 222



def test_restore_refuses_while_admin_bot_holds_its_lock(tmp_path) -> None:
    backup = tmp_path / "backup.sqlite3"
    database = tmp_path / "live.sqlite3"
    _create_valid_database(backup, user_id=111)
    _create_valid_database(database, user_id=222)
    lock = BotInstanceLock(database, "admin")
    assert lock.try_acquire()
    try:
        with pytest.raises(RuntimeError, match="bot 'admin' is running"):
            restore_database(backup, database)
    finally:
        lock.release()

    with sqlite3.connect(database) as current:
        assert current.execute("SELECT telegram_id FROM users").fetchone()[0] == 222


def test_restore_rejects_symlinked_database_destination(tmp_path) -> None:
    backup = tmp_path / "backup.sqlite3"
    database = tmp_path / "live.sqlite3"
    symlink = tmp_path / "database-link.sqlite3"
    _create_valid_database(backup, user_id=111)
    _create_valid_database(database, user_id=222)
    try:
        symlink.symlink_to(database)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation is not permitted on this platform")

    with pytest.raises(ValueError, match="must not be a symlink"):
        restore_database(backup, symlink)

    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT telegram_id FROM users").fetchone()[0] == 222
