"""恢复命令使用临时数据库，覆盖快照验证、发布和恢复后读取。"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from gshop import restore
from gshop.db.mixins.core import SCHEMA_VERSION
from gshop.models import Database


def test_verify_and_restore_includes_committed_wal(db, tmp_path, capsys):
    destination = tmp_path / "recovered" / "shop.db"
    with closing(sqlite3.connect(db.path)) as source:
        source.execute("PRAGMA wal_autocheckpoint=0")
        source.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        source.execute("INSERT INTO users(user_id, points) VALUES (12, 75)")
        source.commit()
        assert Path(f"{db.path}-wal").stat().st_size > 0
        source.execute("INSERT INTO users(user_id, points) VALUES (13, 80)")
        assert restore.main(["verify", str(db.path)]) == 0
        assert restore.main(["restore", str(db.path), str(destination)]) == 0
        assert str(destination) in capsys.readouterr().out
        assert set(destination.parent.iterdir()) == {destination}

    assert restore.verify(destination) == SCHEMA_VERSION
    recovered = Database(destination)
    try:
        assert recovered.get_user(12).points == 75
        assert recovered.get_user(13) is None
        recovered.set_setting("product_categories", ["恢复验证"])
        assert recovered.get_setting("product_categories") == ["恢复验证"]
    finally:
        recovered.close_all()


def test_verify_preversion_backup_without_migrating(db, tmp_path):
    snapshot = tmp_path / "legacy.db"
    with closing(sqlite3.connect(db.path)) as source, closing(sqlite3.connect(snapshot)) as dest:
        source.backup(dest)
        dest.execute("DROP TABLE schema_version")
        dest.commit()
    assert restore.verify(snapshot) == 0
    with closing(sqlite3.connect(snapshot)) as conn:
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'schema_version'").fetchone() is None


def test_reject_future_schema_and_clean_staging(db, tmp_path, capsys):
    with db.atomic() as conn:
        conn.execute("INSERT INTO schema_version(version) VALUES (?)", (SCHEMA_VERSION + 1,))
    destination = tmp_path / "new" / "shop.db"
    assert restore.main(["restore", str(db.path), str(destination)]) == 1
    assert "超过当前程序支持的" in capsys.readouterr().err
    assert not list(destination.parent.iterdir())
    assert restore.main(["verify", str(db.path)]) == 1


@pytest.mark.parametrize("suffix", ["", "-journal", "-wal", "-shm"])
def test_restore_refuses_existing_data(db, tmp_path, suffix):
    destination = tmp_path / "shop.db"
    reserved = Path(f"{destination}{suffix}")
    reserved.write_bytes(b"existing content")
    with pytest.raises(FileExistsError):
        restore.restore(db.path, destination)
    assert reserved.read_bytes() == b"existing content"
    assert not list(tmp_path.glob(".restore-*"))


def test_atomic_publish_does_not_overwrite_concurrent_destination(db, tmp_path, monkeypatch):
    destination = tmp_path / "shop.db"
    link = restore.os.link

    def competing_writer(source, target):
        target.write_bytes(b"competing content")
        link(source, target)

    monkeypatch.setattr(restore.os, "link", competing_writer)
    with pytest.raises(FileExistsError):
        restore.restore(db.path, destination)
    assert destination.read_bytes() == b"competing content"
    assert not list(tmp_path.glob(".restore-*"))


@pytest.mark.parametrize("source_kind", ["missing", "damaged", "unrelated"])
def test_bad_snapshot_cannot_publish_destination(tmp_path, source_kind):
    source = tmp_path / "source.db"
    if source_kind == "damaged":
        source.write_bytes(b"damaged database")
    if source_kind == "unrelated":
        with closing(sqlite3.connect(source)) as conn:
            conn.execute("CREATE TABLE sample(value INTEGER)")
    destination = tmp_path / "recovered" / "shop.db"
    with pytest.raises((sqlite3.Error, ValueError)):
        restore.restore(source, destination)
    assert not list(destination.parent.iterdir())
    assert source.exists() == (source_kind != "missing")
