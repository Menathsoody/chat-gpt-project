"""SQLite-backed command queue shared by Admin Bot and the supervisor."""

from datetime import UTC, datetime
from uuid import uuid4

from tg_system.core.database import Database
from tg_system.supervisor.registry import ProcessDefinition


_ALLOWED_ACTIONS = {"start", "stop", "restart"}


class SupervisorCommandQueue:
    """Persist validated commands; never store executable command strings."""

    def __init__(
        self,
        database: Database,
        registry: dict[str, ProcessDefinition],
    ) -> None:
        self._database = database
        self._allowed_processes = frozenset(registry)

    async def enqueue(self, process_name: str, action: str) -> str:
        if process_name not in self._allowed_processes:
            raise ValueError(f"Unknown managed process: {process_name}")
        if action not in _ALLOWED_ACTIONS:
            raise ValueError(f"Unsupported process action: {action}")

        command_id = uuid4().hex
        await self._database.execute(
            """INSERT INTO supervisor_commands
               (id, process_name, action, status, requested_at)
               VALUES (?, ?, ?, 'pending', ?)""",
            (command_id, process_name, action, self._now()),
        )
        return command_id

    async def claim_next(self) -> dict[str, str] | None:
        """Atomically claim the oldest pending command."""
        async with self._database.transaction() as connection:
            cursor = await connection.execute(
                """SELECT id, process_name, action
                   FROM supervisor_commands
                   WHERE status = 'pending'
                   ORDER BY requested_at, id
                   LIMIT 1"""
            )
            row = await cursor.fetchone()
            await cursor.close()
            if row is None:
                return None

            cursor = await connection.execute(
                """UPDATE supervisor_commands
                   SET status = 'processing'
                   WHERE id = ? AND status = 'pending'""",
                (row["id"],),
            )
            claimed = cursor.rowcount == 1
            await cursor.close()
            if not claimed:
                return None
            return {
                "id": str(row["id"]),
                "process_name": str(row["process_name"]),
                "action": str(row["action"]),
            }

    async def recover_inflight(self) -> int:
        """Return commands interrupted by a supervisor crash to the pending queue."""
        return await self._database.execute(
            """UPDATE supervisor_commands
               SET status = 'pending', processed_at = NULL,
                   error = 'Recovered after supervisor restart'
               WHERE status = 'processing'"""
        )

    async def finish(
        self,
        command_id: str,
        *,
        error: str | None = None,
    ) -> None:
        status = "failed" if error else "done"
        await self._database.execute(
            """UPDATE supervisor_commands
               SET status = ?, processed_at = ?, error = ?
               WHERE id = ? AND status = 'processing'""",
            (status, self._now(), error[:1000] if error else None, command_id),
        )

    @staticmethod
    def _now() -> str:
        return datetime.now(UTC).isoformat()
