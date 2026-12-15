"""用临时 SQLite 和模拟 Telegram 验证定时备份与手动下载。"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import threading
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from gshop import backup


def _read_rows(path):
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        return conn.execute("SELECT value FROM sample").fetchall()


@pytest.fixture
def writer(db):
    # 持续打开写连接，保证新提交的行仍在 WAL 里。
    with closing(sqlite3.connect(db.path)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("CREATE TABLE sample(value INTEGER)")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("INSERT INTO sample VALUES(1)")
        conn.commit()
        assert Path(f"{db.path}-wal").stat().st_size > 0
        yield conn


def test_local_backups_preserve_wal_and_rotate(writer, monkeypatch):
    from gshop import jobs

    folder = Path(jobs.BACKUP_DIR)
    folder.mkdir(exist_ok=True)
    other = folder / "shop_other.db"
    other.write_bytes(b"unrelated")
    monkeypatch.setattr(jobs, "BACKUP_KEEP", 2)
    monkeypatch.setattr(backup, "datetime", Mock(now=Mock(return_value=datetime(2026, 1, 1))))
    first, second = Path(jobs.do_backup()), Path(jobs.do_backup())
    writer.execute("INSERT INTO sample VALUES(2)")
    writer.commit()
    last = Path(jobs.do_backup())
    assert len({first, second, last}) == 3
    assert set(folder.iterdir()) == {second, last, other}
    assert _read_rows(second) == [(1,)]
    assert _read_rows(last) == [(1,), (2,)]


def test_failed_integrity_check_does_not_publish_or_prune(writer, monkeypatch):
    from gshop import jobs

    previous = Path(jobs.do_backup())
    monkeypatch.setattr(jobs, "BACKUP_KEEP", 1)
    connect = sqlite3.connect

    class FailedCheck(sqlite3.Connection):
        def execute(self, sql, *args, **kwargs):
            if sql == "PRAGMA integrity_check":
                return super().execute("SELECT 'simulated failure'")
            return super().execute(sql, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: connect(*a, **kw, factory=FailedCheck))
    with pytest.raises(RuntimeError, match="simulated failure"):
        jobs.do_backup()
    assert list(previous.parent.iterdir()) == [previous]


def test_missing_source_is_not_created(tmp_path):
    missing = tmp_path / "missing.db"
    folder = tmp_path / "backups"
    with pytest.raises(sqlite3.OperationalError):
        backup.backup(missing, folder, 7)
    assert not missing.exists()
    assert not list(folder.iterdir())


@pytest.mark.parametrize("upload_fails", [False, True])
def test_manual_upload_streams_verified_copy(db, writer, tmp_path, monkeypatch, upload_fails):
    from gshop import cb_supply, jobs

    sent = []
    received = tmp_path / "received.db"

    async def send(document, caption):
        stream = document.input_file_content
        assert document.filename.endswith(".db")
        assert Path(stream.name) != db.path
        received.write_bytes(stream.read())
        sent.append(stream)
        if upload_fails:
            raise OSError("simulated upload failure")

    query = SimpleNamespace(message=SimpleNamespace(reply_document=send))
    audit = Mock()
    error = AsyncMock()
    monkeypatch.setattr(cb_supply, "audit", audit)
    monkeypatch.setattr(cb_supply, "send_or_edit", error)
    assert asyncio.run(cb_supply._dispatch_supply(query, None, 123, "a:backup", None))
    assert _read_rows(received) == [(1,)]
    assert sent[0].closed and not Path(sent[0].name).exists()
    assert not list(Path(jobs.BACKUP_DIR).glob("shop_*.db"))
    assert error.await_count == int(upload_fails)
    assert audit.call_count == int(not upload_fails)


def test_scheduled_and_manual_backups_share_worker_lock(db, writer, monkeypatch):
    from gshop import jobs

    original = backup._copy_verified
    monkeypatch.setattr(jobs, "_wait_for_stop", AsyncMock(side_effect=[False, True]))
    workers = []
    release = threading.Event()
    busy = threading.Lock()

    async def run():
        loop = asyncio.get_running_loop()
        started = asyncio.Event()

        def slow_copy(source, target):
            workers.append(threading.get_ident())
            assert busy.acquire(blocking=False)
            try:
                loop.call_soon_threadsafe(started.set)
                assert release.wait(timeout=5)
                original(source, target)
            finally:
                busy.release()

        async def manual():
            async with backup.download(db.path) as stream:
                assert stream.read(6) == b"SQLite"

        monkeypatch.setattr(backup, "_copy_verified", slow_copy)
        scheduled = asyncio.create_task(jobs.auto_backup())
        try:
            await asyncio.wait_for(started.wait(), timeout=3)
            concurrent = asyncio.create_task(manual())
            await asyncio.sleep(0)
            assert not scheduled.done()
            assert not list(Path(jobs.BACKUP_DIR).glob("shop_*.db"))
        finally:
            release.set()
        await asyncio.gather(scheduled, concurrent)

    asyncio.run(run())
    assert len(workers) == 2 and threading.get_ident() not in workers
    assert len(list(Path(jobs.BACKUP_DIR).glob("shop_*.db"))) == 1


def test_startup_catches_up_without_duplicating_daily_backup(db, writer, monkeypatch):
    from gshop import jobs
    from gshop.db.base import LOCAL_TZ

    boot = datetime(2026, 12, 31, 6, 30, tzinfo=LOCAL_TZ)
    monkeypatch.setattr(jobs, "datetime", Mock(now=Mock(return_value=boot)))
    monkeypatch.setattr(backup, "datetime", Mock(now=Mock(return_value=boot)))
    directory = Path(jobs.BACKUP_DIR)
    directory.mkdir()
    stale = directory / "shop_20261230_043000.db"
    stale.touch()
    old_slot = (boot - timedelta(days=1)).timestamp()
    os.utime(stale, (old_slot, old_slot))

    def run_one_round():
        wait = AsyncMock(side_effect=[False, True])
        monkeypatch.setattr(jobs, "_wait_for_stop", wait)
        asyncio.run(jobs.auto_backup())
        assert wait.await_args_list[0].args[1] == 0

    run_one_round()
    current, = (candidate for candidate in directory.iterdir() if candidate != stale)
    assert _read_rows(current) == [(1,)]
    os.utime(current, (boot.timestamp(), boot.timestamp()))
    run_one_round()
    assert set(directory.iterdir()) == {stale, current}


def test_failed_automatic_backup_retries(db, monkeypatch):
    from gshop import jobs

    monkeypatch.setattr(jobs, "_seconds_until", lambda *args: 30000.0)
    wait = AsyncMock(side_effect=[False, False, True])
    monkeypatch.setattr(jobs, "_wait_for_stop", wait)
    attempt = Mock(side_effect=[OSError("模拟写入失败"), "backup.db"])
    monkeypatch.setattr(jobs, "_backup_if_due", attempt)
    asyncio.run(jobs.auto_backup())
    assert attempt.call_count == 2
    assert [call.args[1] for call in wait.await_args_list] == [0, 300, 30000]
