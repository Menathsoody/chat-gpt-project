"""Offline, verified SQLite database restoration utility.

Stop every application process that can access the database before running this module.
"""

import argparse
import asyncio
import logging
import os
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from aiogram import Bot

from tg_system.core.bot_lock import BotInstanceLock
from tg_system.core.config import get_settings
from tg_system.core.database import _MIGRATIONS
from tg_system.supervisor.lock import (
    SupervisorAlreadyRunningError,
    SupervisorInstanceLock,
)

logger = logging.getLogger(__name__)
_LATEST_SCHEMA_VERSION = _MIGRATIONS[-1][0]


def _connect_readonly(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)


def _normalized_schema_sql(sql: str) -> str:
    """Normalize insignificant whitespace when comparing SQLite schema objects."""
    return " ".join(sql.split()).casefold()


def _expected_schema_objects() -> dict[tuple[str, str], str]:
    """Build the exact schema expected from the migrations shipped with this version."""
    with closing(sqlite3.connect(":memory:")) as expected:
        expected.execute(
            """CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL
            )"""
        )
        for version, statements in _MIGRATIONS:
            for statement in statements:
                expected.execute(statement)
            expected.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, 'expected')",
                (version,),
            )
        rows = expected.execute(
            """SELECT type, name, sql FROM sqlite_master
               WHERE type IN ('table', 'index', 'view', 'trigger') AND name NOT LIKE 'sqlite_%'"""
        ).fetchall()
    return {
        (str(kind), str(name)): _normalized_schema_sql(str(sql))
        for kind, name, sql in rows
        if sql is not None
    }


def _verify_database(connection: sqlite3.Connection, *, label: str) -> None:
    result = connection.execute("PRAGMA integrity_check").fetchone()
    if result is None or result[0] != "ok":
        raise RuntimeError(f"{label} failed SQLite integrity_check")

    foreign_key_error = connection.execute("PRAGMA foreign_key_check").fetchone()
    if foreign_key_error is not None:
        raise RuntimeError(
            f"{label} failed SQLite foreign_key_check: {tuple(foreign_key_error)!r}"
        )

    table = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
    ).fetchone()
    if table is None:
        raise RuntimeError(f"{label} is not a tg-system database: schema_migrations is missing")

    versions = [
        int(row[0])
        for row in connection.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        ).fetchall()
    ]
    expected_versions = [version for version, _ in _MIGRATIONS]
    if versions != expected_versions:
        raise RuntimeError(
            f"{label} schema version/migration history {versions!r} is not supported; "
            f"expected {expected_versions!r}"
        )

    actual_objects = {
        (str(kind), str(name)): _normalized_schema_sql(str(sql))
        for kind, name, sql in connection.execute(
            """SELECT type, name, sql FROM sqlite_master
               WHERE type IN ('table', 'index', 'view', 'trigger') AND name NOT LIKE 'sqlite_%'"""
        ).fetchall()
        if sql is not None
    }
    expected_objects = _expected_schema_objects()
    if actual_objects != expected_objects:
        unexpected = sorted(set(actual_objects) - set(expected_objects))
        missing_or_changed = sorted(
            key for key, expected_sql in expected_objects.items()
            if actual_objects.get(key) != expected_sql
        )
        details = []
        if unexpected:
            details.append(f"unexpected objects: {unexpected!r}")
        if missing_or_changed:
            details.append(f"missing or changed objects: {missing_or_changed!r}")
        raise RuntimeError(
            f"{label} schema differs from the supported schema ({'; '.join(details)})"
        )


@contextmanager
def _exclusive_process_locks(database_path: Path) -> Iterator[None]:
    """Prevent the Supervisor and all application bots from starting during restore."""
    with ExitStack() as held:
        supervisor_lock = SupervisorInstanceLock(database_path)
        try:
            supervisor_lock.acquire()
        except SupervisorAlreadyRunningError as exc:
            raise RuntimeError(
                "Cannot restore while Supervisor is running; stop all services first"
            ) from exc
        held.callback(supervisor_lock.release)

        for bot_name in ("admin", "companion", "anonymous", "captcha", "blackjack"):
            bot_lock = BotInstanceLock(database_path, bot_name)
            if not bot_lock.try_acquire():
                raise RuntimeError(
                    f"Cannot restore while bot {bot_name!r} is running; "
                    "stop all services first"
                )
            held.callback(bot_lock.release)
        yield


def _copy_database(source: sqlite3.Connection, destination: Path) -> None:
    if os.name != "nt":
        try:
            descriptor = os.open(
                destination,
                os.O_CREAT | os.O_EXCL | os.O_RDWR,
                0o600,
            )
        except FileExistsError:
            os.chmod(destination, 0o600)
        else:
            os.close(descriptor)
    target = sqlite3.connect(destination)
    try:
        source.backup(target)
        target.commit()
    finally:
        target.close()


def restore_database(backup_path: Path, database_path: Path) -> Path | None:
    """Restore a verified backup and return the pre-restore safety copy path.

    The caller must stop all processes using database_path. A live SQLite
    connection in another process cannot be safely redirected by replacing a file.
    """
    backup_path = backup_path.expanduser().resolve(strict=True)
    database_path = database_path.expanduser()
    if database_path.is_symlink():
        raise ValueError("Database destination must not be a symlink")
    database_path = database_path.resolve()
    if not backup_path.is_file():
        raise ValueError("Backup path must point to a regular file")
    if backup_path == database_path:
        raise ValueError("Backup and destination database must be different files")

    database_path.parent.mkdir(parents=True, exist_ok=True)
    with _exclusive_process_locks(database_path):
        fd, temporary_name = tempfile.mkstemp(
            prefix=f".{database_path.name}.restore-",
            suffix=".tmp",
            dir=database_path.parent,
        )
        os.close(fd)
        temporary = Path(temporary_name)
        safety_copy: Path | None = None

        try:
            with closing(_connect_readonly(backup_path)) as source:
                _verify_database(source, label="Backup")
                _copy_database(source, temporary)
    
            with closing(sqlite3.connect(temporary)) as restored:
                _verify_database(restored, label="Restored temporary database")
    
            if database_path.exists():
                with closing(sqlite3.connect(database_path, timeout=5.0)) as current:
                    checkpoint = current.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                    if checkpoint is not None and checkpoint[0] != 0:
                        raise RuntimeError(
                            "Could not checkpoint the current database; "
                            "another process may still be using it"
                        )
                    _verify_database(current, label="Current database")
    
                    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
                    safety_copy = database_path.with_name(
                        f"{database_path.name}.pre-restore-{stamp}"
                    )
                    _copy_database(current, safety_copy)
    
                for suffix in ("-wal", "-shm"):
                    Path(f"{database_path}{suffix}").unlink(missing_ok=True)
    
            os.replace(temporary, database_path)
            logger.warning(
                "Database restored from %s; pre-restore copy: %s",
                backup_path.name,
                safety_copy.name if safety_copy else "not created (destination did not exist)",
            )
            return safety_copy
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        finally:
            temporary.unlink(missing_ok=True)


async def _notify_owner(settings, text: str) -> None:
    """Send a best-effort restore result after all database locks are released."""
    if not settings.admin_bot_token or settings.owner_telegram_id is None:
        logger.warning(
            "Restore result was not sent to Telegram: Admin Bot token or owner ID is missing"
        )
        return
    bot = Bot(token=settings.admin_bot_token)
    try:
        await bot.send_message(settings.owner_telegram_id, text[:3500])
    except Exception:
        logger.exception("Could not send database restore result to the owner")
    finally:
        await bot.session.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Restore a verified tg-system SQLite backup while all services are stopped."
    )
    parser.add_argument("--backup", required=True, type=Path, help="Path to the backup SQLite file")
    parser.add_argument(
        "--confirm",
        required=True,
        choices=("RESTORE",),
        help="Explicit confirmation required to replace the configured database",
    )
    args = parser.parse_args()

    settings = get_settings()
    try:
        safety_copy = restore_database(args.backup, settings.database_path)
    except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
        error = f"Восстановление базы данных не выполнено: {exc}"
        print(error)
        try:
            asyncio.run(_notify_owner(settings, error))
        except Exception:
            logger.exception("Restore failure notification could not be completed")
        parser.exit(1, f"Restore failed: {exc}\n")

    result = f"База данных успешно восстановлена из резервной копии: {args.backup.name}."
    if safety_copy is not None:
        result += f" Предыдущая база сохранена: {safety_copy.name}."
    print(result)
    try:
        asyncio.run(_notify_owner(settings, result))
    except Exception:
        logger.exception("Restore success notification could not be completed")


if __name__ == "__main__":
    main()
