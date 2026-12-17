"""Async SQLite access and versioned schema migrations."""
import asyncio
import logging
import os
import sqlite3
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite

logger = logging.getLogger(__name__)

_MIGRATIONS: tuple[tuple[int, tuple[str, ...]], ...] = (
    (1, (
        """CREATE TABLE users (
            telegram_id INTEGER PRIMARY KEY CHECK (telegram_id > 0),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )""",
        """CREATE TABLE whitelist_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_id INTEGER NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
            bot_name TEXT NOT NULL CHECK (bot_name IN ('anonymous', 'captcha')),
            created_at TEXT NOT NULL,
            UNIQUE (telegram_id, bot_name)
        )""",
        """CREATE INDEX idx_whitelist_bot_name
            ON whitelist_entries (bot_name, telegram_id)""",
        """CREATE TABLE user_blocks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_id INTEGER NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
            bot_name TEXT CHECK (
                bot_name IS NULL OR
                bot_name IN ('admin', 'blackjack', 'companion', 'anonymous', 'captcha')
            ),
            reason TEXT,
            created_at TEXT NOT NULL,
            expires_at TEXT,
            CHECK (expires_at IS NULL OR expires_at > created_at)
        )""",
        """CREATE INDEX idx_user_blocks_lookup
            ON user_blocks (telegram_id, bot_name, expires_at)""",
        """CREATE TABLE bot_activity (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_id INTEGER NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
            bot_name TEXT NOT NULL CHECK (
                bot_name IN ('admin', 'blackjack', 'companion', 'anonymous', 'captcha')
            ),
            started_at TEXT NOT NULL,
            ended_at TEXT,
            CHECK (ended_at IS NULL OR ended_at >= started_at)
        )""",
        """CREATE INDEX idx_bot_activity_user_started
            ON bot_activity (telegram_id, started_at)""",
        """CREATE TABLE process_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            process_name TEXT NOT NULL,
            event_type TEXT NOT NULL CHECK (
                event_type IN ('started', 'stopped', 'crashed', 'restarted')
            ),
            pid INTEGER,
            occurred_at TEXT NOT NULL,
            details TEXT
        )""",
        """CREATE INDEX idx_process_events_name_time
            ON process_events (process_name, occurred_at)""",
    )),
    (2, (
        """CREATE TABLE supervisor_commands (
            id TEXT PRIMARY KEY,
            process_name TEXT NOT NULL CHECK (
                process_name IN ('blackjack', 'companion', 'anonymous', 'captcha')
            ),
            action TEXT NOT NULL CHECK (action IN ('start', 'stop', 'restart')),
            status TEXT NOT NULL DEFAULT 'pending' CHECK (
                status IN ('pending', 'processing', 'done', 'failed')
            ),
            requested_at TEXT NOT NULL,
            processed_at TEXT,
            error TEXT
        )""",
        """CREATE INDEX idx_supervisor_commands_pending
            ON supervisor_commands (status, requested_at)""",
    )),
    (3, (
        """CREATE TABLE captcha_scores (
            telegram_id INTEGER PRIMARY KEY REFERENCES users(telegram_id) ON DELETE CASCADE,
            points INTEGER NOT NULL DEFAULT 0 CHECK (points >= 0),
            updated_at TEXT NOT NULL
        )""",
    )),
    (4, (
        """CREATE TABLE captcha_state (
            telegram_id INTEGER PRIMARY KEY REFERENCES users(telegram_id) ON DELETE CASCADE,
            next_task_at TEXT NOT NULL,
            task_status TEXT NOT NULL DEFAULT 'waiting'
                CHECK (task_status IN ('waiting', 'active')),
            challenge_number INTEGER,
            task_expires_at TEXT,
            task_message_id INTEGER,
            updated_at TEXT NOT NULL,
            CHECK (
                (task_status = 'waiting' AND challenge_number IS NULL AND task_expires_at IS NULL
                    AND task_message_id IS NULL)
                OR
                (task_status = 'active' AND challenge_number BETWEEN 0 AND 99
                    AND task_expires_at IS NOT NULL)
            )
        )""",
        """CREATE INDEX idx_captcha_state_due
            ON captcha_state (task_status, next_task_at)""",
    )),
    (5, (
        """CREATE TABLE anonymous_participants (
            telegram_id INTEGER PRIMARY KEY REFERENCES users(telegram_id) ON DELETE CASCADE,
            started_at TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
        )""",
        """CREATE TABLE anonymous_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            author_telegram_id INTEGER NOT NULL REFERENCES users(telegram_id),
            text TEXT NOT NULL CHECK (length(text) BETWEEN 1 AND 4096),
            created_at TEXT NOT NULL,
            reply_to_message_id INTEGER REFERENCES anonymous_messages(id)
        )""",
        """CREATE INDEX idx_anonymous_messages_author_time
            ON anonymous_messages (author_telegram_id, created_at)""",
        """CREATE TABLE anonymous_deliveries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            message_id INTEGER NOT NULL REFERENCES anonymous_messages(id) ON DELETE CASCADE,
            recipient_telegram_id INTEGER NOT NULL REFERENCES users(telegram_id),
            telegram_message_id INTEGER NOT NULL,
            delivered_at TEXT NOT NULL,
            UNIQUE (recipient_telegram_id, telegram_message_id),
            UNIQUE (message_id, recipient_telegram_id)
        )""",
        """CREATE INDEX idx_anonymous_deliveries_lookup
            ON anonymous_deliveries (recipient_telegram_id, telegram_message_id)""",
        """CREATE TABLE anonymous_rate_limits (
            telegram_id INTEGER PRIMARY KEY REFERENCES users(telegram_id) ON DELETE CASCADE,
            last_message_at TEXT NOT NULL
        )""",
    )),
    (6, (
        """CREATE TABLE companion_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_id INTEGER NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
            role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
            content TEXT NOT NULL CHECK (length(content) BETWEEN 1 AND 16000),
            created_at TEXT NOT NULL
        )""",
        """CREATE INDEX idx_companion_messages_user_id
            ON companion_messages (telegram_id, id)""",
    )),
    (7, (
        """ALTER TABLE bot_activity ADD COLUMN last_seen_at TEXT""",
        """UPDATE bot_activity SET last_seen_at = COALESCE(ended_at, started_at)""",
        """CREATE INDEX idx_bot_activity_open
            ON bot_activity (bot_name, telegram_id, ended_at)""",
    )),
    (8, (
        """CREATE TABLE spam_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_id INTEGER NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
            bot_name TEXT NOT NULL CHECK (bot_name IN ('companion', 'anonymous')),
            received_at TEXT NOT NULL
        )""",
        """CREATE INDEX idx_spam_events_user_time
            ON spam_events (telegram_id, received_at)""",
        """CREATE INDEX idx_spam_events_received_at
            ON spam_events (received_at)""",
    )),
    (9, (
        """CREATE TABLE supervisor_child_processes (
            process_name TEXT NOT NULL CHECK (
                process_name IN ('companion', 'anonymous', 'captcha')
            ),
            pid INTEGER NOT NULL CHECK (pid > 0),
            create_time REAL NOT NULL CHECK (create_time > 0),
            updated_at TEXT NOT NULL,
            PRIMARY KEY (process_name, pid)
        )""",
        """CREATE INDEX idx_supervisor_child_processes_pid
            ON supervisor_child_processes (pid)""",
    )),
    (10, (
        """CREATE TABLE anonymous_delivery_outbox (
            message_id INTEGER NOT NULL REFERENCES anonymous_messages(id) ON DELETE CASCADE,
            recipient_telegram_id INTEGER NOT NULL REFERENCES users(telegram_id),
            reply_to_telegram_message_id INTEGER,
            status TEXT NOT NULL DEFAULT 'pending' CHECK (
                status IN ('pending', 'sending', 'sent', 'uncertain', 'failed')
            ),
            attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
            telegram_message_id INTEGER,
            last_error TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (message_id, recipient_telegram_id)
        )""",
        """CREATE INDEX idx_anonymous_delivery_outbox_status
            ON anonymous_delivery_outbox (status, created_at)""",
    )),
    (11, (
        """ALTER TABLE captcha_state ADD COLUMN task_delivered_at TEXT""",
        """UPDATE captcha_state
           SET task_delivered_at = updated_at,
               task_expires_at = strftime(
                   '%Y-%m-%dT%H:%M:%f+00:00',
                   julianday(updated_at) + (30.0 / 1440.0)
               )
           WHERE task_status = 'active' AND task_message_id IS NOT NULL""",
    )),
    (12, (
        """ALTER TABLE captcha_state ADD COLUMN delivery_state TEXT NOT NULL
            DEFAULT 'pending'
            CHECK (delivery_state IN ('pending', 'sending', 'delivered', 'uncertain'))""",
        """UPDATE captcha_state SET delivery_state = CASE
            WHEN task_status = 'active' AND task_delivered_at IS NOT NULL
                THEN 'delivered'
            WHEN task_status = 'active'
                THEN 'uncertain'
            ELSE 'pending'
        END""",
    )),
    (13, (
        """CREATE TABLE blackjack_sessions (
            telegram_id INTEGER PRIMARY KEY REFERENCES users(telegram_id) ON DELETE CASCADE,
            state_json TEXT NOT NULL CHECK (length(state_json) BETWEEN 2 AND 200000),
            updated_at TEXT NOT NULL
        )""",
        """ALTER TABLE spam_events RENAME TO spam_events_v12""",
        """CREATE TABLE spam_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_id INTEGER NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
            bot_name TEXT NOT NULL CHECK (bot_name IN ('companion', 'anonymous', 'blackjack')),
            received_at TEXT NOT NULL
        )""",
        """INSERT INTO spam_events (id, telegram_id, bot_name, received_at)
           SELECT id, telegram_id, bot_name, received_at FROM spam_events_v12""",
        """DROP TABLE spam_events_v12""",
        """CREATE INDEX idx_spam_events_user_time ON spam_events (telegram_id, received_at)""",
        """CREATE INDEX idx_spam_events_received_at ON spam_events (received_at)""",
        """ALTER TABLE supervisor_child_processes RENAME TO supervisor_child_processes_v12""",
        """CREATE TABLE supervisor_child_processes (
            process_name TEXT NOT NULL CHECK (
                process_name IN ('companion', 'anonymous', 'captcha', 'blackjack')
            ),
            pid INTEGER NOT NULL CHECK (pid > 0),
            create_time REAL NOT NULL CHECK (create_time > 0),
            updated_at TEXT NOT NULL,
            PRIMARY KEY (process_name, pid)
        )""",
        """INSERT INTO supervisor_child_processes (process_name, pid, create_time, updated_at)
           SELECT process_name, pid, create_time, updated_at FROM supervisor_child_processes_v12""",
        """DROP TABLE supervisor_child_processes_v12""",
        """CREATE INDEX idx_supervisor_child_processes_pid ON supervisor_child_processes (pid)""",
    )),
    (14, (
        """CREATE TABLE companion_processed_updates (
            update_id INTEGER PRIMARY KEY CHECK (update_id >= 0),
            telegram_id INTEGER NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
            created_at TEXT NOT NULL
        )""",
        """CREATE INDEX idx_companion_processed_updates_created_at
            ON companion_processed_updates (created_at)""",
    )),
    (15, (
        """ALTER TABLE companion_processed_updates ADD COLUMN status TEXT NOT NULL
            DEFAULT 'completed'
            CHECK (status IN ('processing', 'completed'))""",
        """CREATE INDEX idx_companion_processed_updates_status_created_at
            ON companion_processed_updates (status, created_at)""",
    )),
)

 
class Database:
    """One SQLite connection per process, coordinated with other processes by SQLite.

    The asyncio lock protects this process's shared connection. WAL and
    busy_timeout provide cross-process coordination.
    """

    def __init__(self, path: Path, busy_timeout_ms: int = 5000) -> None:
        self._path = path
        self._busy_timeout_ms = busy_timeout_ms
        self._connection: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    @property
    def is_open(self) -> bool:
        return self._connection is not None

    @property
    def path(self) -> Path:
        """Return the configured database file path."""
        return self._path

    async def open(self) -> None:
        """Open the database and apply safe connection settings."""
        if self._connection is not None:
            return

        self._path.parent.mkdir(parents=True, exist_ok=True)
        if self._path.is_symlink():
            raise RuntimeError("SQLite database path must not be a symlink")
        if self._path.exists() and not self._path.is_file():
            raise RuntimeError("SQLite database path must be a regular file")
        if os.name != "nt":
            flags = os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
            try:
                descriptor = os.open(self._path, flags, 0o600)
            except FileExistsError as exc:
                if self._path.is_symlink() or not self._path.is_file():
                    raise RuntimeError(
                        "SQLite database path must be a regular, non-symlink file"
                    ) from exc
                os.chmod(self._path, 0o600)
            else:
                os.close(descriptor)

        connection = await aiosqlite.connect(
            self._path,
            timeout=self._busy_timeout_ms / 1000,
        )
        connection.row_factory = aiosqlite.Row

        try:
            await connection.execute("PRAGMA foreign_keys = ON")
            await connection.execute(f"PRAGMA busy_timeout = {self._busy_timeout_ms}")
            await self._enable_wal_with_retry(connection)
            if os.name != "nt":
                for suffix in ("-wal", "-shm"):
                    sidecar = Path(f"{self._path}{suffix}")
                    if sidecar.exists():
                        os.chmod(sidecar, 0o600)
            await connection.execute("PRAGMA synchronous = NORMAL")
            await connection.commit()
            self._connection = connection
            await self.apply_migrations()
        except BaseException:
            try:
                await connection.close()
            except Exception:
                logger.exception("Could not close SQLite connection after open failure")
            else:
                self._connection = None
            raise

        logger.info("Database connection opened: %s", self._path.name)

    async def _enable_wal_with_retry(self, connection: aiosqlite.Connection) -> None:
        """Retry WAL activation when multiple processes open a new DB simultaneously."""
        for attempt in range(6):
            try:
                await connection.execute("PRAGMA journal_mode = WAL")
                return
            except aiosqlite.OperationalError as exc:
                if "locked" not in str(exc).lower() or attempt == 5:
                    raise
                await asyncio.sleep(min(0.05 * (2**attempt), 1.0))

    async def backup_to(self, destination: Path) -> Path:
        """Create and verify a consistent SQLite online backup."""
        destination = destination.expanduser()
        if destination.is_symlink():
            raise ValueError("Backup destination must not be a symlink")
        destination = destination.resolve()
        active_database_paths = {
            self._path.expanduser().resolve(),
            Path(f"{self._path.expanduser().resolve()}-wal"),
            Path(f"{self._path.expanduser().resolve()}-shm"),
        }
        if destination in active_database_paths:
            raise ValueError(
                "Backup destination must not be the active database file or its sidecars"
            )
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{destination.name}.",
            suffix=".tmp",
            dir=destination.parent,
        )
        os.close(descriptor)
        temporary = Path(temporary_name)

        try:
            async with self._lock:
                connection = self._require_connection()
                target = sqlite3.connect(temporary, check_same_thread=False)
                try:
                    await connection.backup(target)
                    target.commit()
                finally:
                    target.close()

            def verify() -> None:
                check = sqlite3.connect(f"{temporary.resolve().as_uri()}?mode=ro", uri=True)
                try:
                    result = check.execute("PRAGMA integrity_check").fetchone()
                    if result is None or result[0] != "ok":
                        raise RuntimeError("SQLite backup integrity check failed")
                    foreign_key_error = check.execute(
                        "PRAGMA foreign_key_check"
                    ).fetchone()
                    if foreign_key_error is not None:
                        raise RuntimeError(
                            "SQLite backup foreign_key_check failed: "
                            f"{tuple(foreign_key_error)!r}"
                        )
                finally:
                    check.close()

            await asyncio.to_thread(verify)
            temporary.replace(destination)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        return destination

    async def close(self) -> None:
        """Close the connection after application tasks have stopped."""
        async with self._lock:
            connection = self._connection
            if connection is None:
                return
            await connection.close()
            self._connection = None
        logger.info("Database connection closed")

    async def apply_migrations(self) -> None:
        """Apply unapplied migrations with a cross-process write lock."""
        async with self._lock:
            connection = self._require_connection()
            await connection.execute(
                """CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY,
                    applied_at TEXT NOT NULL
                )"""
            )
            await connection.commit()

            cursor = await connection.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            )
            applied_versions = [int(row["version"]) for row in await cursor.fetchall()]
            await cursor.close()
            supported_versions = [version for version, _ in _MIGRATIONS]
            if applied_versions != supported_versions[:len(applied_versions)]:
                raise RuntimeError(
                    "SQLite database has an unsupported or non-contiguous migration "
                    f"history: {applied_versions!r}; supported sequence is "
                    f"{supported_versions!r}"
                )

            for version, statements in _MIGRATIONS:
                try:
                    # BEGIN IMMEDIATE serializes migration runners in other processes.
                    await connection.execute("BEGIN IMMEDIATE")
                    cursor = await connection.execute(
                        "SELECT 1 FROM schema_migrations WHERE version = ?",
                        (version,),
                    )
                    already_applied = await cursor.fetchone() is not None
                    await cursor.close()

                    if already_applied:
                        await connection.commit()
                        continue

                    for statement in statements:
                        await connection.execute(statement)
                    await connection.execute(
                        """INSERT INTO schema_migrations (version, applied_at)
                        VALUES (?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))""",
                        (version,),
                    )
                    await connection.commit()
                    logger.info("Applied database migration %s", version)
                except BaseException:
                    try:
                        await connection.rollback()
                    except Exception:
                        logger.exception(
                            "Could not roll back failed database migration %s", version
                        )
                    raise

    async def execute(
        self,
        query: str,
        parameters: tuple[object, ...] = (),
    ) -> int:
        """Execute one statement and commit it; return affected row count."""
        async with self._lock:
            connection = self._require_connection()
            cursor = None
            try:
                cursor = await connection.execute(query, parameters)
                row_count = cursor.rowcount
                await connection.commit()
                return row_count
            except BaseException:
                try:
                    await connection.rollback()
                except Exception:
                    logger.exception("Could not roll back failed SQLite statement")
                raise
            finally:
                if cursor is not None:
                    await cursor.close()

    async def fetch_one(
        self,
        query: str,
        parameters: tuple[object, ...] = (),
    ) -> aiosqlite.Row | None:
        """Fetch one row without exposing the connection."""
        async with self._lock:
            connection = self._require_connection()
            cursor = await connection.execute(query, parameters)
            try:
                return await cursor.fetchone()
            finally:
                await cursor.close()

    async def fetch_all(
        self,
        query: str,
        parameters: tuple[object, ...] = (),
    ) -> list[aiosqlite.Row]:
        """Fetch all rows for a query."""
        async with self._lock:
            connection = self._require_connection()
            cursor = await connection.execute(query, parameters)
            try:
                return await cursor.fetchall()
            finally:
                await cursor.close()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """Run statements atomically; use the yielded connection only in this block."""
        async with self._lock:
            connection = self._require_connection()
            try:
                cursor = await connection.execute("BEGIN IMMEDIATE")
                await cursor.close()
            except BaseException:
                # aiosqlite may still execute a queued BEGIN after its awaiting
                # task is cancelled. Queue ROLLBACK behind it to reset the shared
                # connection before another coroutine can use it.
                try:
                    rollback_task = asyncio.create_task(connection.rollback())
                    await asyncio.shield(rollback_task)
                except sqlite3.OperationalError as rollback_error:
                    if "no transaction is active" not in str(rollback_error).lower():
                        logger.exception(
                            "Could not roll back failed SQLite transaction start"
                        )
                except Exception:
                    logger.exception(
                        "Could not roll back failed SQLite transaction start"
                    )
                raise
            try:
                yield connection
            except BaseException:
                try:
                    await connection.rollback()
                except Exception:
                    logger.exception("Could not roll back failed SQLite transaction")
                raise
            else:
                try:
                    await connection.commit()
                except BaseException:
                    try:
                        await connection.rollback()
                    except Exception:
                        logger.exception(
                            "Could not roll back SQLite transaction after commit failure"
                        )
                    raise

    def _require_connection(self) -> aiosqlite.Connection:
        if self._connection is None:
            raise RuntimeError("Database is not open; call await database.open() first")
        return self._connection
