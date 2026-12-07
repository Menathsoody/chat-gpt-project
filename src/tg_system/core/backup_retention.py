"""Safe retention policy for automatically generated SQLite backups."""

import logging
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from stat import S_ISREG

logger = logging.getLogger(__name__)
_BACKUP_NAME = re.compile(r"^tg_system_\d{8}T\d{12}Z\.sqlite3$")


def prune_backups(
    directory: Path,
    *,
    retention_days: int = 30,
    max_count: int = 30,
    now: datetime | None = None,
) -> int:
    """Remove expired/excess automatic backups; never touch safety copies or symlinks."""
    if retention_days < 1 or max_count < 1:
        raise ValueError("Backup retention limits must be positive")
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        raise ValueError("Backup cleanup clock must be timezone-aware")

    cutoff = current.timestamp() - timedelta(days=retention_days).total_seconds()
    try:
        entries = list(directory.iterdir())
    except FileNotFoundError:
        return 0

    candidates: list[tuple[int, Path]] = []
    for path in entries:
        if not _BACKUP_NAME.fullmatch(path.name):
            continue
        try:
            metadata = path.lstat()
        except OSError:
            logger.warning("Could not inspect backup candidate %s", path.name, exc_info=True)
            continue
        if S_ISREG(metadata.st_mode):
            candidates.append((metadata.st_mtime_ns, path))

    candidates.sort(key=lambda item: (item[0], item[1].name), reverse=True)
    removed = 0
    for index, (modified_ns, path) in enumerate(candidates):
        expired = modified_ns / 1_000_000_000 < cutoff
        excessive = index >= max_count
        if index == 0 or not (expired or excessive):
            continue
        try:
            path.unlink()
        except OSError:
            logger.warning("Could not remove expired backup %s", path.name, exc_info=True)
        else:
            removed += 1
    return removed
