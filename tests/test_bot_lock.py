"""Tests for per-bot cross-platform singleton locks."""

import asyncio
import errno
import os

import pytest

from tg_system.core.bot_lock import BotAlreadyRunningError, BotInstanceLock


def test_same_bot_and_database_cannot_be_started_twice(tmp_path):
    database = tmp_path / "shared.sqlite3"
    first = BotInstanceLock(database, "captcha")
    second = BotInstanceLock(database, "captcha")

    assert first.try_acquire()
    try:
        with pytest.raises(BotAlreadyRunningError, match="captcha"):
            asyncio.run(second.acquire())
    finally:
        first.release()

    assert second.try_acquire()
    second.release()


def test_different_bots_can_run_against_the_same_database(tmp_path):
    database = tmp_path / "shared.sqlite3"
    companion = BotInstanceLock(database, "companion")
    captcha = BotInstanceLock(database, "captcha")

    assert companion.try_acquire()
    assert captcha.try_acquire()

    captcha.release()
    companion.release()


def test_same_bot_can_use_a_different_database(tmp_path):
    first = BotInstanceLock(tmp_path / "one.sqlite3", "anonymous")
    second = BotInstanceLock(tmp_path / "two.sqlite3", "anonymous")

    assert first.try_acquire()
    assert second.try_acquire()

    second.release()
    first.release()


@pytest.mark.asyncio
async def test_managed_child_waits_until_manual_instance_releases_lock(tmp_path):
    database = tmp_path / "shared.sqlite3"
    manual = BotInstanceLock(database, "companion")
    managed = BotInstanceLock(database, "companion")
    assert manual.try_acquire()

    waiting = asyncio.create_task(managed.acquire(wait=True, poll_interval=0.01))
    await asyncio.sleep(0)
    assert not waiting.done()

    manual.release()
    await asyncio.wait_for(waiting, timeout=1)
    managed.release()


@pytest.mark.asyncio
async def test_cancelling_lock_wait_does_not_leave_a_lock_behind(tmp_path):
    database = tmp_path / "shared.sqlite3"
    first = BotInstanceLock(database, "captcha")
    waiting = BotInstanceLock(database, "captcha")
    assert first.try_acquire()

    task = asyncio.create_task(waiting.acquire(wait=True, poll_interval=0.01))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    first.release()
    assert waiting.try_acquire()
    waiting.release()


def test_bot_name_is_validated(tmp_path):
    with pytest.raises(ValueError, match="unsupported"):
        BotInstanceLock(tmp_path / "db.sqlite3", "../captcha")


@pytest.mark.skipif(os.name == "nt", reason="POSIX flock error classification")
def test_unexpected_lock_io_error_is_not_reported_as_contention(tmp_path, monkeypatch):
    import fcntl

    lock = BotInstanceLock(tmp_path / "data.sqlite3", "captcha")

    def fail_flock(*_args):
        raise OSError(errno.EIO, "simulated lock I/O failure")

    monkeypatch.setattr(fcntl, "flock", fail_flock)
    with pytest.raises(OSError, match="simulated lock I/O failure"):
        lock.try_acquire()


def test_lock_records_owner_pid_and_start_time(tmp_path):
    lock = BotInstanceLock(tmp_path / "shared.sqlite3", "anonymous")
    assert lock.try_acquire()
    try:
        metadata = lock.read_owner_metadata()
        assert metadata is not None
        pid, started_at = metadata
        assert pid == os.getpid()
        assert started_at > 0
    finally:
        lock.release()


def test_lock_metadata_is_unavailable_without_a_valid_owner_record(tmp_path):
    lock = BotInstanceLock(tmp_path / "shared.sqlite3", "captcha")
    lock.owner_path.parent.mkdir(parents=True, exist_ok=True)
    lock.owner_path.write_text("invalid", encoding="ascii")
    assert lock.read_owner_metadata() is None


def test_lock_metadata_rejects_non_finite_timestamp(tmp_path):
    lock = BotInstanceLock(tmp_path / "shared.sqlite3", "captcha")
    lock.owner_path.parent.mkdir(parents=True, exist_ok=True)
    lock.owner_path.write_text("123 inf", encoding="ascii")
    assert lock.read_owner_metadata() is None
