"""Tests for safe automatic backup retention."""

import os
from datetime import UTC, datetime, timedelta

from tg_system.core.backup_retention import prune_backups


def _backup(directory, name, modified_at):
    path = directory / name
    path.write_bytes(b"test")
    timestamp = modified_at.timestamp()
    os.utime(path, (timestamp, timestamp))
    return path


def test_retention_removes_expired_and_excess_backups_but_keeps_newest(tmp_path):
    now = datetime(2026, 12, 7, tzinfo=UTC)
    newest = _backup(tmp_path, "tg_system_20261207T000000000000Z.sqlite3", now)
    middle = _backup(
        tmp_path, "tg_system_20261206T000000000000Z.sqlite3", now - timedelta(days=1)
    )
    old = _backup(
        tmp_path, "tg_system_20261101T000000000000Z.sqlite3", now - timedelta(days=36)
    )

    removed = prune_backups(tmp_path, retention_days=30, max_count=2, now=now)

    assert removed == 1
    assert newest.exists()
    assert middle.exists()
    assert not old.exists()


def test_retention_never_deletes_restore_safety_copies_or_unrelated_files(tmp_path):
    now = datetime(2026, 12, 7, tzinfo=UTC)
    safety = tmp_path / "tg_system.sqlite3.pre-restore-20260101.sqlite3"
    unrelated = tmp_path / "notes.txt"
    safety.write_bytes(b"safe")
    unrelated.write_text("keep", encoding="utf-8")

    assert prune_backups(tmp_path, retention_days=1, max_count=1, now=now) == 0
    assert safety.exists()
    assert unrelated.exists()
